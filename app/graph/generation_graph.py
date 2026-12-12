from __future__ import annotations

from typing import Any
import uuid

from langgraph.graph import END, START, StateGraph
from functools import cache
from app.runtime.settings import CampaignRules, current_rules

from app.core.llm.token_usage import get_trace_token_usage
from app.core.llm.errors import (
    LLMOutputParseError,
    LLMOutputValidationError,
)
from app.domain.npc_profile.selection import select_context_profiles
from app.domain.roll.schemas import Difficulty
from app.domain.short_term_memory import ShortTermMemory
from app.domain.narrative_rewrite import RewriteStrategySelector
from app.domain.narrative_rewrite.schemas import RewriteStrategyDecision
from app.runtime.serialization import model_data
from app.runtime.services import RuntimeServices
from app.runtime.session import (
    GENERATION_PREFIX_VERSION,
    GenerationPrefixSnapshot,
    RejectedInput,
    get_campaign_runtime,
)

from .generation_helpers import (
    finalize_pending_turn,
    gateway_for,
    hydrate_generation_prefix,
    prepare_generation_state,
    recent_verbatim_scenes,
    reset_generation_suffix,
)
from .generation_events import GenerationEventPresenter
from .generation_state import GenerationEvent, GenerationState
from .fold import fold_state_keys
from .generation_nodes import (
    _diagnostics,
    check_narrative_consistency_node,
    compose_narrative_node,
    director_agent_stage_node,
    evaluate_roll_modifiers_node,
    retrieve_context_node,
    parse_action_node,
    input_rejected_event,
    rephrase_narrative_node,
    recompose_from_feedback_node,
    rewrite_from_source_node,
    resolve_rolls_node,
    generate_canon_queries_node,
    retrieve_canon_evidence_node,
    revise_narrative_node,
)


def _prefix_replay_events(state: GenerationState) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    if "action_parse_result" in state and state["action_parse_result"] is not None:
        events.append({
            "step": "action_parsed",
            "data": {
                "raw_action_parse_result": model_data(
                    state.get("raw_action_parse_result") or state["action_parse_result"]
                ),
                "action_self_check_result": model_data(state.get("action_self_check_result")),
                "action_parse_result": model_data(state["action_parse_result"]),
                "touched_event_ids": list(state["action_parse_result"].touched_event_ids),
            },
        })
    if "retrieved_context" in state and state["retrieved_context"] is not None:
        events.append({
            "step": "context_facts_done",
            "data": {
                "retrieved_context": model_data(state["retrieved_context"]),
                "context_search_plan": model_data(state.get("context_search_plan")),
                "context_history_evidence": model_data(state.get("context_history_evidence")),
                "continuity_selection": model_data(state.get("continuity_selection")),
            },
        })
    return events


def _route_after_action(state: GenerationState) -> str | list[str]:
    if state.get("input_rejected"):
        return END
    return ["retrieve_context", "evaluate_roll_modifiers"]


@cache
def build_generation_graph(
    *,
    canon_validation_is_enabled: bool,
):
    graph = StateGraph(GenerationState)
    graph.add_node("retrieve_context", retrieve_context_node)
    graph.add_node("parse_action", parse_action_node)
    graph.add_node("evaluate_roll_modifiers", evaluate_roll_modifiers_node)
    graph.add_node("compose_narrative", compose_narrative_node)

    graph.add_edge(START, "parse_action")
    graph.add_conditional_edges("parse_action", _route_after_action)
    graph.add_node("director_agent_stage", director_agent_stage_node)
    graph.add_edge("retrieve_context", "director_agent_stage")
    graph.add_edge(["director_agent_stage", "evaluate_roll_modifiers"], "compose_narrative")

    _add_canon_validation_tail(
        graph,
        source_nodes=("compose_narrative",),
        enabled=canon_validation_is_enabled,
    )

    return graph.compile()


@cache
def build_rephrase_graph(*, canon_validation_is_enabled: bool):
    graph = StateGraph(GenerationState)
    graph.add_node("rephrase_narrative", rephrase_narrative_node)

    graph.add_edge(START, "rephrase_narrative")
    _add_canon_validation_tail(
        graph,
        source_nodes=("rephrase_narrative",),
        enabled=canon_validation_is_enabled,
    )
    return graph.compile()


@cache
def build_reroll_graph(*, canon_validation_is_enabled: bool):
    graph = StateGraph(GenerationState)
    graph.add_node("resolve_rolls", resolve_rolls_node)
    graph.add_node("director_agent_stage", director_agent_stage_node)
    graph.add_node("compose_narrative", compose_narrative_node)

    graph.add_edge(START, "resolve_rolls")
    graph.add_edge(START, "director_agent_stage")
    graph.add_edge(["resolve_rolls", "director_agent_stage"], "compose_narrative")

    _add_canon_validation_tail(
        graph,
        source_nodes=("compose_narrative",),
        enabled=canon_validation_is_enabled,
    )
    return graph.compile()


def _route_after_consistency_check(state: GenerationState) -> str:
    review = state["narrative_consistency_review"]
    return "revise" if review.decision == "revise" else "pass"


def _route_feedback_rewrite(state: GenerationState) -> str:
    return state["rewrite_strategy_decision"].strategy


@cache
def build_feedback_rewrite_graph(*, canon_validation_is_enabled: bool):
    graph = StateGraph(GenerationState)
    graph.add_node("rewrite_from_source", rewrite_from_source_node)
    graph.add_node("recompose", recompose_from_feedback_node)
    graph.add_conditional_edges(
        START,
        _route_feedback_rewrite,
        {
            "revise_from_source": "rewrite_from_source",
            "recompose": "recompose",
            "no_rewrite": END,
        },
    )
    _add_canon_validation_tail(
        graph,
        source_nodes=("rewrite_from_source", "recompose"),
        enabled=canon_validation_is_enabled,
    )
    return graph.compile()


def _add_canon_validation_tail(
    graph: StateGraph,
    *,
    source_nodes: tuple[str, ...],
    enabled: bool,
) -> None:
    if not enabled:
        for source_node in source_nodes:
            graph.add_edge(source_node, END)
        return

    graph.add_node("generate_canon_queries", generate_canon_queries_node)
    graph.add_node("retrieve_canon_evidence", retrieve_canon_evidence_node)
    graph.add_node("check_narrative_consistency", check_narrative_consistency_node)
    graph.add_node("revise_narrative", revise_narrative_node)
    for source_node in source_nodes:
        graph.add_edge(source_node, "generate_canon_queries")
    graph.add_edge("generate_canon_queries", "retrieve_canon_evidence")
    graph.add_edge("retrieve_canon_evidence", "check_narrative_consistency")
    graph.add_conditional_edges(
        "check_narrative_consistency",
        _route_after_consistency_check,
        {"pass": END, "revise": "revise_narrative"},
    )
    graph.add_edge("revise_narrative", END)


def generate_turn_stream(
    user_input: str,
    difficulty: Difficulty | None = None,
    max_chars: int | None = None,
    *,
    rules: CampaignRules | None = None,
    confirm_rejected_input: bool = False,
):
    runtime = get_campaign_runtime()
    with runtime.confirmation_lock:
        if rules is None:
            rules = current_rules(difficulty=difficulty, max_chars=max_chars)
        rejected = runtime.rejected_input if confirm_rejected_input else None
        if confirm_rejected_input and (
            rejected is None or not rejected.matches(runtime.generation_cache_epoch, user_input, rules)
        ):
            yield input_rejected_event("expired")
            return
        runtime.rejected_input = None
        yield from _generate_turn_stream(user_input, rules, confirmed=rejected)


def reroll_turn_stream(turn_id: str):
    runtime = get_campaign_runtime()
    with runtime.confirmation_lock:
        pending, version_index = _retry_source(runtime, turn_id)
        trace_id = str(uuid.uuid4())
        yield {
            "step": "reroll_started",
            "data": {
                "turn_id": turn_id,
                "group_id": pending.group_id,
                "version_index": version_index,
                "trace_id": trace_id,
            },
        }
        yield from _generate_turn_stream(
            pending.user_input,
            pending.rules,
            group_id=pending.group_id,
            version_index=version_index,
            pending_prefix=pending.prefix_snapshot,
            trace_id=trace_id,
        )


def rephrase_turn_stream(turn_id: str):
    runtime = get_campaign_runtime()
    with runtime.confirmation_lock:
        pending, version_index = _retry_source(runtime, turn_id)
        trace_id = str(uuid.uuid4())
        state = _pending_context_state(
            runtime,
            pending,
            trace_id=trace_id,
            events=[{
                "step": "rephrase_started",
                "data": {
                    "turn_id": turn_id,
                    "group_id": pending.group_id,
                    "version_index": version_index,
                    "trace_id": trace_id,
                },
            }],
        )
        try:
            yield state["events"][0]
            _restore_rewrite_retrieval(state, pending)
            yield from _stream_generation_graph(
                state,
                build_rephrase_graph(
                    canon_validation_is_enabled=pending.rules.canon_validation_enabled,
                ),
                group_id=pending.group_id,
                version_index=version_index,
                emitted_event_count=1,
            )
        finally:
            state["runtime_services"].stores.close()


def feedback_rewrite_stream(
    turn_id: str,
    *,
    source_scene_text: str,
    user_feedback: str,
):
    source_scene_text = source_scene_text.strip()
    user_feedback = user_feedback.strip()
    if not source_scene_text:
        raise ValueError("source_scene_text is required")
    if not user_feedback:
        raise ValueError("user_feedback is required")
    if len(user_feedback) > 2000:
        raise ValueError("user_feedback must not exceed 2000 characters")

    runtime = get_campaign_runtime()
    with runtime.confirmation_lock:
        pending, version_index = _retry_source(runtime, turn_id)
        if len(source_scene_text) > pending.rules.max_chars:
            raise ValueError(
                "source_scene_text exceeds pending max_chars"
            )
        trace_id = str(uuid.uuid4())
        state = _pending_context_state(
            runtime,
            pending,
            trace_id=trace_id,
            events=[{
                "step": "feedback_rewrite_started",
                "data": {
                    "turn_id": turn_id,
                    "group_id": pending.group_id,
                    "version_index": version_index,
                    "trace_id": trace_id,
                },
            }],
        )
        try:
            yield state["events"][0]
            _restore_rewrite_retrieval(state, pending)
            state.update({
                "rewrite_feedback": user_feedback,
                "rewrite_source_scene_text": source_scene_text,
            })
            try:
                decision = RewriteStrategySelector(gateway_for(state)).select(
                    context=state["context"],
                    source_scene_text=source_scene_text,
                    user_feedback=user_feedback,
                    recent_scenes=state["recent_scenes"],
                    turn_index=pending.turn_index,
                    trace_id=trace_id,
                )
            except (
                LLMOutputParseError,
                LLMOutputValidationError,
            ) as exc:
                _diagnostics(state).warning(
                    source="rewrite_strategy",
                    code="rewrite_strategy_fallback",
                    message=(
                        "Rewrite strategy selection failed; conservatively "
                        f"keeping the original scene: {exc}"
                    ),
                    trace_id=trace_id,
                    task="narrative_rewrite_select",
                    turn_index=pending.turn_index,
                    details={"strategy_unavailable": True},
                )
                decision = RewriteStrategyDecision(
                    strategy="no_rewrite",
                    reason_code="strategy_unavailable",
                    reasoning="重试策略选择失败，保守不重写。",
                    rewrite_requirements=[],
                )
            state["rewrite_strategy_decision"] = decision
            state["events"].append({
                "step": "feedback_rewrite_strategy_selected",
                "data": {
                    "trace_id": trace_id,
                    "strategy": decision.strategy,
                    "reason_code": decision.reason_code,
                },
            })
            if decision.strategy == "no_rewrite":
                yield from state["events"][1:]
                return
            yield from _stream_generation_graph(
                state,
                build_feedback_rewrite_graph(
                    canon_validation_is_enabled=pending.rules.canon_validation_enabled,
                ),
                group_id=pending.group_id,
                version_index=version_index,
                emitted_event_count=1,
            )
        finally:
            state["runtime_services"].stores.close()


def _pending_context_state(
    runtime,
    pending,
    *,
    trace_id: str,
    events: list[GenerationEvent],
) -> GenerationState:
    short_term_memory = pending.short_term_memory or ShortTermMemory()
    indices = pending.prefix_snapshot.verbatim_turn_indices if pending.prefix_snapshot else None
    recent_scenes = (
        recent_verbatim_scenes(short_term_memory, turns=1)
        if indices is None
        else tuple(scene for scene in short_term_memory.recent_scenes if scene.turn_index in indices)
    )
    uow = runtime.uow()
    state: GenerationState = {
        "events": events,
        "runtime_services": RuntimeServices(
            stores=uow,
            gateway_factory=runtime.services.gateway_factory,
            diagnostics=runtime.services.diagnostics,
        ),
        "runtime": runtime,
        "user_input": pending.user_input,
        "rules": pending.rules,
        "trace_id": trace_id,
        "current_state": pending.state_before,
        "short_term_memory": short_term_memory,
        "turn_index": pending.turn_index,
        "next_turn_index": pending.turn_index,
        "context": pending.context,
        "action_judgments": pending.context.action_judgments,
        "player_resolution": pending.player_resolution,
        "director_stage": pending.director_stage,
        "director_log_entry": getattr(pending, "director_log_entry", None),
        "recent_scenes": recent_scenes,
        "recent_scene": recent_scenes[-1] if recent_scenes else None,
    }
    return state


def _restore_rewrite_retrieval(state: GenerationState, pending) -> None:
    snapshot = pending.prefix_snapshot
    if snapshot is not None:
        hydrate_generation_prefix(state, snapshot)
        state["action_extract_fallback"] = snapshot.has_fallback
    if pending.context.retrieved_context is not None:
        return

    if snapshot is None:
        with state["runtime_services"].stores.npc_profile as npc_store:
            profiles = select_context_profiles(
                user_input=pending.user_input,
                current_state=pending.state_before,
                npc_store=npc_store,
            )
        state.update(matched_anchors=profiles.anchors, action_npc_profiles=profiles.npc_profiles)
    retrieved = retrieve_context_node(state)
    state["context"] = pending.context.model_copy(
        update={"retrieved_context": retrieved["retrieved_context"]},
    )


def _retry_source(runtime, turn_id: str):
    pending = runtime.pending_turns.get(turn_id)
    if pending is None:
        raise ValueError("Pending turn not found. Generate a scene before retrying.")

    # Keep reading through the configured services so tests that inject a fake
    # current_state store continue to work. In production runtime.services.stores
    # is the session-level projection; the operation-level UoW is created by the
    # generation state preparation that follows.
    with runtime.services.stores.current_state as state_store:
        current_state = state_store.load_or_default()
    if current_state != pending.state_before:
        raise ValueError(
            "Pending turn is stale because CurrentState changed after generation. "
            "Generate a new turn from the current state."
        )

    version_index = max(
        variant.version_index
        for variant in runtime.pending_turns.variants(pending.group_id)
    ) + 1
    return pending, version_index


def _generate_turn_stream(
    user_input: str,
    rules: CampaignRules,
    *,
    group_id: str | None = None,
    version_index: int = 1,
    pending_prefix: GenerationPrefixSnapshot | None = None,
    confirmed: RejectedInput | None = None,
    trace_id: str | None = None,
):
    runtime = get_campaign_runtime()
    cached_snapshot = None if confirmed else runtime.generation_prefix_cache.get(
        runtime.generation_cache_epoch,
        user_input,
        rules,
    )
    state = prepare_generation_state(user_input, rules, trace_id=trace_id)
    try:
        if group_id:
            state["group_id"] = group_id
        if confirmed:
            state["confirmed_input"] = confirmed.extraction
            state["extraction_usage"] = confirmed.token_usage
        window = tuple(scene.turn_index for scene in state.get("recent_scenes", ()))
        snapshot = next((
            candidate for candidate in (pending_prefix, cached_snapshot)
            if candidate is not None
            and candidate.version == GENERATION_PREFIX_VERSION
            and not candidate.has_fallback
            and candidate.retrieved_context is not None
            and candidate.verbatim_turn_indices == window
        ), None)
        if snapshot is not None:
            hydrate_generation_prefix(state, snapshot)
            reset_generation_suffix(state)
            state.setdefault("events", []).extend(_prefix_replay_events(state))
            build_graph = build_reroll_graph
        else:
            build_graph = build_generation_graph
        yield from _stream_generation_graph(
            state,
            build_graph(canon_validation_is_enabled=rules.canon_validation_enabled),
            group_id=group_id,
            version_index=version_index,
        )
    finally:
        state["runtime_services"].stores.close()


def _stream_generation_graph(
    state: GenerationState,
    graph,
    *,
    group_id: str | None,
    version_index: int,
    emitted_event_count: int = 0,
):
    event_count = emitted_event_count
    try:
        for event in state.get("events", [])[emitted_event_count:]:
            event_count += 1
            yield event

        event_presenter = GenerationEventPresenter()

        def append_and_yield(event: GenerationEvent):
            nonlocal event_count
            state["events"] = [*state.get("events", []), event]
            event_count += 1
            yield event

        for stream_mode, update in graph.stream(
            state,
            stream_mode=["updates", "custom"],
        ):
            if stream_mode == "custom":
                yield update
                continue
            for node_name, node_update in update.items():
                fold_state_keys(state, node_update)
                for event in event_presenter.present(
                    node_name,
                    node_update.get("events", []),
                ):
                    if event["step"] == "input_rejected" and event["data"]["can_force_continue"]:
                        runtime = state["runtime"]
                        runtime.rejected_input = RejectedInput(
                            runtime.generation_cache_epoch, state["user_input"], state["rules"],
                            state["raw_action_parse_result"], get_trace_token_usage(state["trace_id"]),
                        )
                    yield from append_and_yield(event)

        for event in event_presenter.finish():
            yield from append_and_yield(event)

        if state.get("input_rejected"):
            return

        state = finalize_pending_turn(
            state,
            group_id=group_id,
            version_index=version_index,
        )
        for event in state.get("events", [])[event_count:]:
            event_count += 1
            yield event
    finally:
        state["runtime_services"].stores.close()
