from __future__ import annotations

import uuid
from typing import Any

from app.core.cancellation import commit_if_not_cancelled
from app.core.llm.token_usage import combine_token_usage, get_trace_token_usage
from app.domain.context_facts.schemas import RetrievedContext
from app.domain.core_memory.schemas import CoreMemory
from app.domain.current_state import CurrentState, make_default_state
from app.domain.director.schemas import DirectorStageResult
from app.domain.npc_profile.schemas import NPCProfileDirectorView
from app.domain.npc_profile.selection import select_context_profiles
from app.domain.narrative_composer.schemas import NarrativeComposerContext
from app.domain.short_term_memory import ShortTermMemory, ShortTermScene
from app.runtime.settings import CampaignRules
from app.domain.action_judgment import build_player_turn_resolution
from app.domain.action_judgment.schemas import ActionJudgment
from app.graph.generation_state import GenerationEvent, GenerationState
from app.runtime.serialization import model_data
from app.runtime.services import RuntimeServices
from app.runtime.session import (
    CampaignRuntime,
    GENERATION_PREFIX_VERSION,
    GenerationPrefixSnapshot,
    PendingTurn,
    get_campaign_runtime,
)

RECENT_VERBATIM_TURNS = 1


def recent_verbatim_scenes(
    memory: ShortTermMemory,
    turns: int | None = None,
) -> tuple[ShortTermScene, ...]:
    turns = RECENT_VERBATIM_TURNS if turns is None else turns
    if not 0 <= turns <= memory.max_items:
        raise ValueError("recent_verbatim_turns must be within the short-term memory limit")
    return tuple(memory.recent_scenes[-turns:]) if turns else ()


def extract_generation_prefix(state: GenerationState) -> GenerationPrefixSnapshot:
    action_parse_result = state.get("action_parse_result")
    raw_action_parse_result = state.get("raw_action_parse_result") or action_parse_result
    action_self_check_result = state.get("action_self_check_result")
    retrieved_context = state.get("retrieved_context")
    context_search_plan = state.get("context_search_plan")
    context_history_evidence = state.get("context_history_evidence")
    continuity_selection = state.get("continuity_selection")
    context_fact_npc_profiles = state.get("context_fact_npc_profiles") or []
    matched_anchors = state.get("matched_anchors") or []
    action_npc_profiles = state.get("action_npc_profiles") or []
    action_npc_director_views = state.get("action_npc_director_views") or []
    touched_event_candidates = state.get("touched_event_candidates") or []
    modifier_batch = state.get("modifier_batch")

    has_action_context_fallback = bool(
        state.get("action_extract_fallback")
        or action_parse_result is None
        or retrieved_context is None
    )

    has_modifier_fallback = bool(state.get("roll_modifier_fallback"))
    if has_modifier_fallback:
        # Modifier evaluation fell back; clear modifier_batch so reroll/retry can
        # re-evaluate modifiers while safely reusing healthy action and context facts.
        modifier_batch = None

    return GenerationPrefixSnapshot(
        action_parse_result=action_parse_result,
        raw_action_parse_result=raw_action_parse_result,
        action_self_check_result=action_self_check_result,
        retrieved_context=retrieved_context,
        context_search_plan=context_search_plan,
        context_history_evidence=context_history_evidence,
        continuity_selection=continuity_selection,
        context_fact_npc_profiles=context_fact_npc_profiles,
        matched_anchors=matched_anchors,
        action_npc_profiles=action_npc_profiles,
        action_npc_director_views=action_npc_director_views,
        touched_event_candidates=touched_event_candidates,
        modifier_batch=modifier_batch,
        has_fallback=has_action_context_fallback,
        version=state.get("generation_prefix_version", GENERATION_PREFIX_VERSION),
        verbatim_turn_indices=tuple(scene.turn_index for scene in state.get("recent_scenes", ())),
    )


def hydrate_generation_prefix(
    state: GenerationState,
    snapshot: GenerationPrefixSnapshot,
) -> None:
    state.update({
        "action_parse_result": snapshot.action_parse_result,
        "raw_action_parse_result": snapshot.raw_action_parse_result,
        "action_self_check_result": snapshot.action_self_check_result,
        "retrieved_context": snapshot.retrieved_context,
        "context_search_plan": snapshot.context_search_plan,
        "context_history_evidence": snapshot.context_history_evidence,
        "continuity_selection": snapshot.continuity_selection,
        "context_fact_npc_profiles": snapshot.context_fact_npc_profiles,
        "matched_anchors": snapshot.matched_anchors,
        "action_npc_profiles": snapshot.action_npc_profiles,
        "action_npc_director_views": snapshot.action_npc_director_views,
        "touched_event_candidates": snapshot.touched_event_candidates,
        "modifier_batch": snapshot.modifier_batch,
        "generation_prefix_version": snapshot.version,
    })


def reset_generation_suffix(state: GenerationState) -> None:
    for key in [
        "roll_results",
        "action_judgments",
        "player_resolution",
        "director_stage",
        "director_log_entry",
        "outline",
        "scene_result",
        "canon_queries",
        "canon_evidence",
        "consistency_review",
    ]:
        state.pop(key, None)


def assemble_narrative_context(
    *,
    user_input: str,
    current_state: CurrentState,
    action_judgments: list[ActionJudgment],
    core_memory: CoreMemory,
    retrieved_context: RetrievedContext,
    npc_profiles: list[NPCProfileDirectorView] | None = None,
    director_stage: DirectorStageResult | None = None,
    engaged_events: list | None = None,
) -> NarrativeComposerContext:
    return NarrativeComposerContext(
        user_input=user_input,
        current_state=current_state,
        action_judgments=action_judgments,
        core_memory=core_memory,
        retrieved_context=retrieved_context,
        npc_profiles=npc_profiles or [],
        director_stage=director_stage,
        engaged_events=engaged_events or [],
    )


def gateway_for(state: GenerationState):
    turn_index = state.get("turn_index") or state.get("next_turn_index")
    return state["runtime_services"].gateway(
        turn_index=turn_index,
        session_type="generation",
    )


def prepare_generation_state(
    user_input: str,
    rules: CampaignRules,
    *,
    runtime: CampaignRuntime | None = None,
    trace_id: str | None = None,
) -> GenerationState:
    runtime = runtime or get_campaign_runtime()
    trace_id = trace_id or str(uuid.uuid4())
    uow = runtime.uow()
    stores = uow
    try:
        core_memory = stores.core_memory.load_required()

        with stores.current_state as state_store:
            current_state = state_store.load() or make_default_state()

        with stores.short_term as short_store:
            short_term_memory = short_store.get_recent()

        turn_index = (
            short_term_memory.recent_scenes[-1].turn_index + 1
            if short_term_memory.recent_scenes
            else 1
        )

        with stores.scene_summary as summary_store:
            scene_summaries = summary_store.list_active()
            recent_summaries = summary_store.get_recent(5)

        state: GenerationState = {
            "events": [],
            "runtime_services": RuntimeServices(
                stores=uow,
                gateway_factory=runtime.services.gateway_factory,
                diagnostics=runtime.services.diagnostics,
            ),
            "runtime": runtime,
            "user_input": user_input,
            "rules": rules,
            "trace_id": trace_id,
            "core_memory": core_memory,
            "current_state": current_state,
            "short_term_memory": short_term_memory,
            "recent_scenes": recent_verbatim_scenes(short_term_memory),
            "turn_index": turn_index,
            "next_turn_index": turn_index,
            "scene_summaries": scene_summaries,
            "recent_summaries": recent_summaries,
        }

        with stores.npc_profile as npc_store:
            selection = select_context_profiles(
                user_input=user_input,
                current_state=current_state,
                npc_store=npc_store,
            )

        state.update({
            "matched_anchors": selection.anchors,
            "action_npc_profiles": selection.npc_profiles,
            "action_npc_director_views": [
                profile.director_view()
                for profile in selection.npc_profiles
            ],
        })
        state["events"] = [
            state_loaded_event(state),
            profiles_loaded_event(state),
        ]
        return state
    except BaseException:
        uow.close()
        raise


def finalize_pending_turn(
    state: GenerationState,
    *,
    group_id: str | None = None,
    version_index: int = 1,
) -> GenerationState:
    turn_id = str(uuid.uuid4())
    group_id = group_id or turn_id
    runtime = state.get("runtime") or get_campaign_runtime()
    player_resolution = state.get("player_resolution")
    if player_resolution is None:
        player_resolution = build_player_turn_resolution(
            state["action_parse_result"],
            state["roll_results"],
        )
    usage = get_trace_token_usage(state["trace_id"])
    if state.get("extraction_usage"):
        usage = combine_token_usage(state["extraction_usage"], usage)
    token_usage = {
        "generation": usage,
        "confirmation": None,
    }
    snapshot = extract_generation_prefix(state)
    pending = PendingTurn(
        turn_id=turn_id,
        group_id=group_id,
        version_index=version_index,
        user_input=state["user_input"],
        rules=state["rules"],
        state_before=state["current_state"],
        context=state["context"],
        outline=state["outline"],
        scene_result=state["scene_result"],
        director_stage=state.get("director_stage"),
        player_resolution=player_resolution,
        turn_index=state["next_turn_index"],
        short_term_memory=state["short_term_memory"],
        token_usage=token_usage,
        director_log_entry=state.get("director_log_entry"),
        prefix_snapshot=snapshot,
    )
    if (
        not snapshot.has_fallback
        and snapshot.version == GENERATION_PREFIX_VERSION
        and snapshot.action_parse_result.input_status == "valid"
    ):
        runtime.generation_prefix_cache.set(
            runtime.generation_cache_epoch,
            state["user_input"],
            state["rules"],
            snapshot,
        )
    commit_if_not_cancelled(lambda: runtime.pending_turns.add(pending))
    finalized = {
        **state,
        "turn_id": turn_id,
        "group_id": group_id,
        "version_index": version_index,
        "turn_index": state["next_turn_index"],
        "status": "awaiting_confirm",
        "pending_turn_status": "awaiting_confirm",
        "player_resolution": player_resolution,
        "token_usage": token_usage,
    }
    finalized["events"] = [
        *state.get("events", []),
        scene_written_event(finalized),
    ]
    return finalized


def state_loaded_event(state: dict[str, Any]) -> GenerationEvent:
    return {
        "step": "state_loaded",
        "data": {
            "trace_id": state["trace_id"],
            "state_before": model_data(state["current_state"]),
            "core_memory": model_data(state["core_memory"]),
            "short_term_memory": model_data(state["short_term_memory"]),
            "scene_summaries": model_data(state["scene_summaries"]),
            "recent_summaries": model_data(state["recent_summaries"]),
        },
    }


def profiles_loaded_event(state: dict[str, Any]) -> GenerationEvent:
    return {
        "step": "npc_profiles_loaded",
        "data": {
            "anchors": model_data(state.get("matched_anchors", [])),
            "npc_profiles": model_data(
                state.get("action_npc_director_views", [])
            ),
        },
    }


def scene_written_event(state: dict[str, Any]) -> GenerationEvent:
    return {
        "step": "scene_written",
        "data": {
            "turn_id": state["turn_id"],
            "group_id": state["group_id"],
            "version_index": state["version_index"],
            "trace_id": state["trace_id"],
            "turn_index": state["turn_index"],
            "token_usage": state.get("token_usage"),
            "composer_npc_profiles": model_data(
                state.get("composer_npc_public_views", [])
            ),
            "recent_scene": model_data(state.get("recent_scene")),
            "scene_result": model_data(state["scene_result"]),
            "context": model_data(state["context"]),
            "status": "awaiting_confirm",
        },
    }
