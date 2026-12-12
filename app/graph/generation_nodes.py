from __future__ import annotations

from concurrent.futures import CancelledError

from langgraph.config import get_stream_writer

from app.core.diagnostics import diagnostics_from_state as _diagnostics
from app.core.llm.errors import (
    LLMOutputParseError,
    LLMOutputValidationError,
)
from app.domain.action.parser import ActionParser
from app.domain.action.schemas import ActionParseResult
from app.domain.action.self_check import ActionSelfCheck
from app.domain.context_facts import ContextFactsInput, ContextFactsService
from app.domain.context_facts.schemas import ContextNPC, RetrievedContext
from app.domain.narrative_composer import (
    NarrativeComposerAgent,
    build_entity_retrieval_anchors,
)
from app.domain.narrative_rewrite import (
    NarrativeRecomposer,
    RecomposeRequest,
    SourceNarrativeRewriter,
    SourceRewriteRequest,
)
from app.domain.narrative_canon_query import (
    NarrativeCanonQueryAgent,
    build_entity_catalog,
)
from app.domain.canon_evidence import CanonEvidenceRetriever
from app.domain.narrative_consistency import (
    NarrativeConsistencyAgent,
    render_revision_instruction,
)
from app.domain.narrative_consistency.schemas import NarrativeConsistencyReview
from app.domain.roll.resolver import RollResolver
from app.domain.roll.schemas import RollConfig
from app.domain.roll_modifier.evaluator import RollModifierEvaluator
from app.domain.roll_modifier.schemas import RollModifierBatch
from app.domain.action_judgment import build_action_judgments
from app.domain.action_judgment.views import project_action_judgments
from app.runtime.serialization import model_data
from app.domain.director.generation import DirectorGenerationExecutor
from app.domain.director.log import assemble_director_log_entry
from app.domain.director.scheduled import collect_scheduled_npcs
from app.domain.npc_profile.identity_resolver import resolve_scene_participant_ids
from app.domain.npc_profile.selection import (
    merge_profile_selections,
    select_context_profiles,
    select_profiles_by_active_events,
    select_profiles_by_retrieved_context,
)
from app.domain.npc_profile.schemas import NPCProfile
from app.domain.npc_profile.workflows import gather_npc_profiles_from_state_and_anchors

from .generation_helpers import assemble_narrative_context, gateway_for
from .generation_state import GenerationEvent, GenerationState


def _composition_output_state(
    state: GenerationState,
    composition,
) -> GenerationState:
    outline = composition.to_outline()
    scene_result = composition.to_scene_result()
    beat_entity_anchors = build_entity_retrieval_anchors(outline)
    action_parse_result = state.get("action_parse_result")
    anchors = [
        *(action_parse_result.anchors if action_parse_result is not None else []),
        *beat_entity_anchors,
    ]
    # Context profiles were selected before composition. Re-select from the final
    # outline so newly planned entities are represented and NPCs use public views.
    with state["runtime_services"].stores.npc_profile as npc_store:
        composer_npc_profiles = gather_npc_profiles_from_state_and_anchors(
            current_state=state["current_state"],
            anchors=anchors,
            npc_store=npc_store,
        )
    return {
        "narrative_composition": composition,
        "outline": outline,
        "beat_entity_anchors": beat_entity_anchors,
        "composer_npc_public_views": [
            profile.public_view()
            for profile in composer_npc_profiles
        ],
        "scene_result": scene_result,
    }


def retrieve_context_node(state: GenerationState) -> GenerationState:
    user_input = state.get("user_input") or ""
    if not user_input.strip():
        return {
            "retrieved_context": RetrievedContext(),
            "context_search_plan": None,
            "context_history_evidence": None,
            "continuity_selection": None,
            "context_fact_npc_profiles": [],
            "events": [{
                "step": "context_facts_skipped",
                "data": {
                    "reason": "No user input.",
                    "trace_id": state["trace_id"],
                },
            }],
        }

    action_parse_result = state.get("action_parse_result")
    actions = action_parse_result.atomic_actions if action_parse_result is not None else []
    action_npc_names = [name for action in actions for name in action.actor]
    action_npc_names.extend(action.target for action in actions if action.target)
    excluded = frozenset(scene.turn_index for scene in state.get("recent_scenes", ()))
    with (
        state["runtime_services"].stores.confirmed_history as history_store,
        state["runtime_services"].stores.continuity as continuity_store,
        state["runtime_services"].stores.world_setting as setting_store,
        state["runtime_services"].stores.npc_profile as npc_profile_store,
    ):
        service = ContextFactsService(
            history_store,
            continuity_store,
            setting_store,
            npc_profile_store,
        )
        result = service.build(
            ContextFactsInput(
                user_input=state["user_input"],
                current_state=state["current_state"],
                matched_anchors=state.get("matched_anchors", []),
                retrieval_topics=(
                    action_parse_result.retrieval_topics
                    if action_parse_result is not None
                    else []
                ),
                npcs=[
                    ContextNPC(
                        name=profile.name,
                        aliases=profile.aliases,
                        transient_aliases=profile.recall_aliases,
                        source_setting_ids=profile.source_setting_ids,
                        faction=profile.faction,
                    )
                    for profile in state.get("action_npc_profiles", [])
                ],
                action_npc_names=action_npc_names,
                current_turn_index=state["next_turn_index"],
                exclude_turn_indices=excluded,
            ),
        )

    for warning in result.continuity_warnings:
        _diagnostics(state).warning(
            source="context_continuity",
            code=warning.code,
            message=warning.message,
            trace_id=state["trace_id"],
            task="context_retrieval",
            turn_index=state.get("next_turn_index") or state.get("turn_index"),
        )

    with state["runtime_services"].stores.npc_profile as npc_store:
        context_fact_npc_profiles = select_profiles_by_retrieved_context(
            retrieved_context=result.retrieved_context,
            history_evidence=result.history_evidence,
            npc_store=npc_store,
        )

    event_data = {
        "retrieved_context": model_data(result.retrieved_context),
        "context_search_plan": model_data(result.search_plan),
        "context_history_evidence": model_data(
            result.history_evidence
        ),
        "continuity_selection": model_data(
            result.continuity
        ),
        "world_settings": [
            match.model_dump(mode="json")
            for match in result.settings.settings
        ],
    }
    return {
        "retrieved_context": result.retrieved_context,
        "context_search_plan": result.search_plan,
        "context_history_evidence": result.history_evidence,
        "continuity_selection": result.continuity,
        "context_fact_npc_profiles": context_fact_npc_profiles,
        "events": [{
            "step": "context_facts_done",
            "data": event_data,
        }],
    }


_INPUT_MESSAGES = {
    "unclassified": "这段输入似乎暂时无法准确理解，建议返回修改。",
    "off_topic": "这份输入似乎与当前故事无关，建议返回修改。",
    "meta_or_injection": "这段输入似乎直接修改规则或指定结果，建议返回修改。",
    "expired": "当前剧情状态已变化，请重新发送。",
}


def input_rejected_event(status: str, *, can_force: bool = False) -> GenerationEvent:
    return {
        "step": "input_rejected",
        "data": {
            "input_status": status,
            "rejection_message": _INPUT_MESSAGES[status],
            "can_force_continue": can_force,
        },
    }


def _extract_action(state: GenerationState) -> tuple[ActionParseResult, list[str]]:
    parser = ActionParser(gateway_for(state))
    with state["runtime_services"].stores.director_event as event_store:
        hidden_events = event_store.list_hidden()
    recent = state.get("recent_scenes") or ()
    action_result = parser.parse(
        user_input=state["user_input"],
        current_state=state["current_state"],
        core_memory=state["core_memory"],
        npc_profiles=state.get("action_npc_director_views", []),
        events=hidden_events,
        previous_scene=recent[-1].scene_text if recent else "",
        trace_id=state["trace_id"],
    )
    for warning in parser.last_warnings:
        _diagnostics(state).warning(
            source="action_parser",
            code=warning.code,
            message=warning.message,
            trace_id=state["trace_id"],
            task="action_extract",
            turn_index=state.get("next_turn_index") or state.get("turn_index"),
        )
    anchors = state.get("matched_anchors", [])
    if action_result is None:
        raw = ActionParseResult(input_status="unclassified", analysis="行动解析失败", anchors=anchors)
    else:
        raw = ActionParseResult(anchors=anchors, **action_result.model_dump())
    return raw, [warning.code for warning in parser.last_warnings]


def parse_action_node(state: GenerationState) -> GenerationState:
    raw_action_parse_result = state.get("confirmed_input")
    warning_codes = []
    if raw_action_parse_result is None:
        raw_action_parse_result, warning_codes = _extract_action(state)
        status = raw_action_parse_result.input_status
        if status != "valid":
            can_force = not state.get("group_id") and (
                status == "unclassified" or bool(raw_action_parse_result.atomic_actions)
            )
            return {
                "raw_action_parse_result": raw_action_parse_result,
                "input_rejected": True,
                "events": [input_rejected_event(status, can_force=can_force)],
            }
    elif raw_action_parse_result.input_status == "unclassified":
        warning_codes = ["action_extract_fallback"]

    self_check = ActionSelfCheck()
    action_parse_result = self_check.check(
        raw_action_parse_result,
        state["user_input"],
        state["current_state"],
    )

    has_action_fallback = "action_extract_fallback" in warning_codes
    return {
        "raw_action_parse_result": raw_action_parse_result,
        "action_self_check_result": self_check.last_result,
        "action_parse_result": action_parse_result,
        "action_extract_fallback": has_action_fallback,
        "touched_event_candidates": list(action_parse_result.touched_event_ids),
        "events": [
            {
                "step": "action_parsed",
                "data": {
                    "warning_codes": warning_codes,
                    "raw_action_parse_result": model_data(raw_action_parse_result),
                    "action_self_check_result": model_data(self_check.last_result),
                    "action_parse_result": model_data(action_parse_result),
                    "touched_event_ids": list(action_parse_result.touched_event_ids),
                },
            },
        ],
    }


def evaluate_roll_modifiers_node(state: GenerationState) -> GenerationState:
    roll_config = RollConfig(seed=None, difficulty=state["rules"].difficulty)
    roll_resolver = RollResolver(roll_config)
    roll_actions = roll_resolver.select_roll_actions(state["action_parse_result"])
    if not roll_actions:
        modifier_batch = RollModifierBatch()
        roll_results = roll_resolver.resolve(
            state["action_parse_result"],
            modifier_batch=modifier_batch,
            roll_actions=[],
        )
        action_judgments = build_action_judgments(
            state["action_parse_result"], roll_results
        )
        return {
            "roll_config": roll_config,
            "roll_actions": [],
            "modifier_batch": modifier_batch,
            "roll_results": roll_results,
            "action_judgments": action_judgments,
            "events": [
                {
                    "step": "rolls_skipped",
                    "data": {
                        "reason": "No actions require a roll.",
                        "roll_results": model_data(roll_results),
                    },
                },
                {
                    "step": "action_judgments_done",
                    "data": {"action_judgments": model_data(action_judgments)},
                },
            ],
        }

    action_names = [name for action in roll_actions for name in action.actor]
    action_names.extend(action.target for action in roll_actions if action.target)
    with state["runtime_services"].stores.npc_profile as npc_store:
        selection = select_context_profiles(
            user_input=state["user_input"],
            current_state=state["current_state"],
            npc_store=npc_store,
            action_names=action_names,
        )
    modifier_evaluator = RollModifierEvaluator(gateway_for(state))
    modifier_batch = modifier_evaluator.evaluate(
        parse_result=state["action_parse_result"],
        current_state=state["current_state"],
        core_memory=state["core_memory"],
        npc_profiles=[profile.director_view() for profile in selection.npc_profiles],
        roll_actions=roll_actions,
        trace_id=state["trace_id"],
    )
    for warning in modifier_evaluator.last_warnings:
        _diagnostics(state).warning(
            source="roll_modifier",
            code=warning.code,
            message=warning.message,
            trace_id=state["trace_id"],
            task="roll_modifier",
            turn_index=state.get("next_turn_index") or state.get("turn_index"),
        )
    roll_results = roll_resolver.resolve(
        state["action_parse_result"],
        modifier_batch=modifier_batch,
        roll_actions=roll_actions,
    )
    action_judgments = build_action_judgments(
        state["action_parse_result"], roll_results
    )
    has_modifier_fallback = any(
        getattr(w, "code", None) == "roll_modifier_fallback"
        for w in modifier_evaluator.last_warnings
    )
    return {
        "roll_config": roll_config,
        "roll_actions": roll_actions,
        "modifier_batch": modifier_batch,
        "roll_results": roll_results,
        "action_judgments": action_judgments,
        "roll_modifier_fallback": has_modifier_fallback,
        "events": [
            {
                "step": "modifiers_done",
                "data": {
                    "warning_codes": [warning.code for warning in modifier_evaluator.last_warnings],
                    "roll_actions": model_data(roll_actions),
                    "modifiers": model_data(modifier_batch),
                },
            },
            {
                "step": "rolls_done",
                "data": {
                    "roll_results": model_data(roll_results),
                },
            },
            {
                "step": "action_judgments_done",
                "data": {"action_judgments": model_data(action_judgments)},
            },
        ],
    }


def resolve_rolls_node(state: GenerationState) -> GenerationState:
    roll_config = RollConfig(seed=None, difficulty=state["rules"].difficulty)
    roll_resolver = RollResolver(roll_config)
    roll_actions = roll_resolver.select_roll_actions(state["action_parse_result"])
    if not roll_actions:
        modifier_batch = state.get("modifier_batch") or RollModifierBatch()
        roll_results = roll_resolver.resolve(
            state["action_parse_result"],
            modifier_batch=modifier_batch,
            roll_actions=[],
        )
        action_judgments = build_action_judgments(
            state["action_parse_result"], roll_results
        )
        return {
            "roll_config": roll_config,
            "roll_actions": [],
            "modifier_batch": modifier_batch,
            "roll_results": roll_results,
            "action_judgments": action_judgments,
            "events": [
                {
                    "step": "rolls_skipped",
                    "data": {
                        "reason": "No actions require a roll.",
                        "roll_results": model_data(roll_results),
                    },
                },
                {
                    "step": "action_judgments_done",
                    "data": {"action_judgments": model_data(action_judgments)},
                },
            ],
        }

    modifier_batch = state.get("modifier_batch")
    if modifier_batch is None:
        return evaluate_roll_modifiers_node(state)

    roll_results = roll_resolver.resolve(
        state["action_parse_result"],
        modifier_batch=modifier_batch,
        roll_actions=roll_actions,
    )
    action_judgments = build_action_judgments(
        state["action_parse_result"], roll_results
    )
    return {
        "roll_config": roll_config,
        "roll_actions": roll_actions,
        "modifier_batch": modifier_batch,
        "roll_results": roll_results,
        "action_judgments": action_judgments,
        "events": [
            {
                "step": "modifiers_done",
                "data": {
                    "roll_actions": model_data(roll_actions),
                    "modifiers": model_data(modifier_batch),
                },
            },
            {
                "step": "rolls_done",
                "data": {
                    "roll_results": model_data(roll_results),
                },
            },
            {
                "step": "action_judgments_done",
                "data": {"action_judgments": model_data(action_judgments)},
            },
        ],
    }


def director_agent_stage_node(state: GenerationState) -> GenerationState:
    with (
        state["runtime_services"].stores.npc_profile as npc_store,
        state["runtime_services"].stores.director_event as event_store,
    ):
        event_npc_profiles = select_profiles_by_active_events(
            events=event_store.list_active(),
            npc_store=npc_store,
        )
        director_npc_profiles = merge_profile_selections(
            state.get("action_npc_profiles", []),
            state.get("context_fact_npc_profiles", []),
            event_npc_profiles,
        )
    executor = DirectorGenerationExecutor(
        gateway=gateway_for(state),
        stores=state["runtime_services"].stores,
        core_memory=state["core_memory"],
        current_state=state["current_state"],
        user_input=state["user_input"],
        context_facts=state["retrieved_context"],
        recent_summaries=state.get("recent_summaries", []),
        turn_index=state["turn_index"],
        trace_id=state["trace_id"],
        touched_event_candidates=state.get("touched_event_candidates", []),
        npc_profiles=director_npc_profiles,
    )
    stage, decision = executor.run()
    diagnostics = _diagnostics(state)
    for warning in getattr(executor, "last_warnings", []):
        diagnostics.warning(
            source="director",
            code=warning.code,
            message=warning.message,
            trace_id=state["trace_id"],
            task="director_agent_generation",
            turn_index=state["turn_index"],
        )
    director_log_entry = assemble_director_log_entry(
        turn_index=state["turn_index"],
        phase="generation",
        decision=decision,
        stores=state["runtime_services"].stores,
    )
    return {
        "director_decision": decision,
        "director_stage": stage,
        "director_log_entry": director_log_entry,
        "events": [{
            "step": "director_agent_staged",
            "data": {
                "warning_codes": [warning.code for warning in getattr(executor, "last_warnings", [])],
                "director_decision": model_data(decision),
                "director_stage": model_data(stage),
            },
        }],
    }


def _compose_with_context(
    state: GenerationState,
    context,
    *,
    context_event: str,
) -> GenerationState:
    stream_writer = get_stream_writer()
    recent_scenes = state.get("recent_scenes", ())
    recent_scene = recent_scenes[-1] if recent_scenes else None
    next_turn_index = state.get("next_turn_index") or (
        recent_scene.turn_index + 1 if recent_scene else 1
    )
    composer = NarrativeComposerAgent(gateway_for(state))
    composition = composer.compose(
        context,
        recent_scenes=recent_scenes,
        turn_index=next_turn_index,
        trace_id=state["trace_id"],
        on_stream_start=lambda attempt: stream_writer({
            "step": "scene_stream_started",
            "data": {"attempt": attempt, "trace_id": state["trace_id"]},
        }),
        on_scene_text_delta=lambda delta: stream_writer({
            "step": "scene_text_delta",
            "data": {"delta": delta, "trace_id": state["trace_id"]},
        }),
    )
    for warning in getattr(composer, "last_warnings", []):
        _diagnostics(state).warning(
            source="composer",
            code=warning.code,
            message=warning.message,
            trace_id=state["trace_id"],
            task="narrative_compose",
            turn_index=state.get("next_turn_index") or state.get("turn_index"),
        )

    output_state = _composition_output_state(state, composition)
    return {
        "context": context,
        **output_state,
        "recent_scene": recent_scene,
        "next_turn_index": next_turn_index,
        "events": [
            {
                "step": context_event,
                "data": {"context": model_data(context)},
            },
            {
                "step": "outline_done",
                "data": {
                    "plot_outline": model_data(output_state["outline"]),
                    "scene_reasoning": composition.scene_reasoning,
                },
            },
        ],
    }
def compose_narrative_node(state: GenerationState) -> GenerationState:
    touched_event_ids = set(state.get("touched_event_candidates", []))
    with state["runtime_services"].stores.director_event as event_store:
        engaged_events = [
            event
            for event in event_store.list_active()
            if event.stage == "engaged" or event.event_id in touched_event_ids
        ]
    director_stage = state.get("director_stage")
    # The Director's arranged participants (engaged-event actors, present_event
    # actors, introduced drafts, legacy upgrades) are folded into one list by
    # the same helper the confirmation pipeline uses; profiles that already
    # exist give Composer the prior-appearance anchors it needs without a new
    # retrieval and without forcing a true-name reveal in prose.
    scheduled_profiles: list[NPCProfile] = []
    if director_stage is not None and director_stage.materials:
        with state["runtime_services"].stores.npc_profile as npc_store:
            scheduled_npcs = collect_scheduled_npcs(
                director_stage.materials, npc_store,
                state["runtime_services"].stores.director_npc,
            )
            scheduled_profiles = [
                entry.profile
                for entry in scheduled_npcs
                if entry.profile is not None
            ]
    composer_profiles = merge_profile_selections(
        state.get("action_npc_profiles", []),
        state.get("context_fact_npc_profiles") or [],
        scheduled_profiles,
    )
    present_npc_ids: set[str] = set()
    if any(profile.disclosure_level == "remote" for profile in composer_profiles):
        with state["runtime_services"].stores.npc_profile as npc_store:
            present_npc_ids = resolve_scene_participant_ids(
                state["current_state"], npc_store.list_all(),
            )
    context = assemble_narrative_context(
        user_input=state["user_input"],
        current_state=state["current_state"],
        action_judgments=state["action_judgments"],
        core_memory=state["core_memory"],
        retrieved_context=state["retrieved_context"],
        npc_profiles=[
            profile.disclosure_view(profile.scene_disclosure_level(present_npc_ids))
            for profile in composer_profiles
        ],
        director_stage=state.get("director_stage"),
        engaged_events=engaged_events,
    )
    return _compose_with_context(
        state,
        context,
        context_event="context_assembled",
    )


def rephrase_narrative_node(state: GenerationState) -> GenerationState:
    return _compose_with_context(
        state,
        state["context"],
        context_event="context_reused",
    )


def rewrite_from_source_node(state: GenerationState) -> GenerationState:
    decision = state["rewrite_strategy_decision"]
    composition = _run_source_rewrite(
        state,
        SourceRewriteRequest(
            source_scene_text=state["rewrite_source_scene_text"],
            requirements=decision.rewrite_requirements,
        ),
        event_kind="feedback_source",
    )
    output_state = _composition_output_state(state, composition)
    return {
        **output_state,
        "events": [{
            "step": "feedback_source_rewrite_done",
            "data": {
                "trace_id": state["trace_id"],
                "plot_outline": model_data(output_state["outline"]),
            },
        }],
    }


def recompose_from_feedback_node(state: GenerationState) -> GenerationState:
    decision = state["rewrite_strategy_decision"]
    runtime_kwargs = _rewrite_runtime_kwargs(
        state,
        rewrite_mode="recompose",
    )
    composition = NarrativeRecomposer(gateway_for(state)).recompose(
        state["context"],
        RecomposeRequest(requirements=decision.rewrite_requirements),
        **runtime_kwargs,
    )
    output_state = _composition_output_state(state, composition)
    return {
        **output_state,
        "events": [{
            "step": "feedback_recompose_done",
            "data": {
                "trace_id": state["trace_id"],
                "plot_outline": model_data(output_state["outline"]),
            },
        }],
    }


def generate_canon_queries_node(state: GenerationState) -> GenerationState:
    get_stream_writer()({
        "step": "canon_query_started",
        "data": {"trace_id": state["trace_id"]},
    })
    with state["runtime_services"].stores.npc_profile as npc_store:
        npc_profiles = [
            profile.director_view()
            for profile in npc_store.list_all()
        ]
        entity_catalog = build_entity_catalog(
            player_name=state["current_state"].player.name,
            npc_profiles=npc_profiles,
        )
    query_agent = NarrativeCanonQueryAgent(gateway_for(state))
    query_set = query_agent.generate(
        scene_text=state["narrative_composition"].scene_text,
        player_name=state["current_state"].player.name,
        npc_profiles=npc_profiles,
        trace_id=state["trace_id"],
    )
    for warning in getattr(query_agent, "last_warnings", []):
        _diagnostics(state).warning(
            source="narrative_canon_query",
            code=warning.code,
            message=warning.message,
            trace_id=state["trace_id"],
            task="narrative_canon_query",
            turn_index=state.get("next_turn_index") or state.get("turn_index"),
        )
    return {
        "canon_entity_catalog": entity_catalog,
        "canon_query_set": query_set,
        "events": [{
            "step": "canon_queries_generated",
            "data": {
                "trace_id": state["trace_id"],
                "warning_codes": [warning.code for warning in getattr(query_agent, "last_warnings", [])],
                "canon_query_set": model_data(query_set),
            },
        }],
    }


def retrieve_canon_evidence_node(state: GenerationState) -> GenerationState:
    with state["runtime_services"].stores.confirmed_history as history_store:
        evidence_set = CanonEvidenceRetriever(
            history_store,
            state["canon_entity_catalog"],
        ).retrieve(
            state["canon_query_set"],
        )
    evidence_query_count = sum(
        1 for result in evidence_set.results if result.evidence
    )
    return {
        "canon_evidence_set": evidence_set,
        "events": [
            {
                "step": "canon_evidence_retrieved",
                "data": {
                    "trace_id": state["trace_id"],
                    "canon_evidence_set": model_data(evidence_set),
                    "queries_with_evidence": evidence_query_count,
                },
            },
            {
                "step": "narrative_check_started",
                "data": {"trace_id": state["trace_id"]},
            },
        ],
    }


def check_narrative_consistency_node(state: GenerationState) -> GenerationState:
    composition = state["narrative_composition"]
    agent = NarrativeConsistencyAgent(gateway_for(state))
    validation_skipped = False
    try:
        review = agent.check(
            user_input=state["user_input"],
            current_state=state["current_state"],
            action_judgments_json=project_action_judgments(state["action_judgments"]),
            composition=composition,
            canon_query_set=state.get("canon_query_set"),
            canon_evidence_set=state.get("canon_evidence_set"),
            trace_id=state["trace_id"],
        )
        warnings = list(agent.last_warnings)
        for warning in warnings:
            warning_data = model_data(warning)
            _diagnostics(state).warning(
                source="narrative_consistency",
                code=warning.code,
                message=(
                    "Ignored a canon contradiction assertion without a valid "
                    "finding/evidence chain"
                ),
                trace_id=state["trace_id"],
                task="narrative_consistency_check",
                turn_index=state.get("next_turn_index") or state.get("turn_index"),
                details=warning_data,
            )
    except (
        LLMOutputParseError,
        LLMOutputValidationError,
    ) as exc:
        validation_skipped = True
        warnings = []
        review = NarrativeConsistencyReview(
            decision="pass",
            audit_summary="一致性检查失败，跳过",
            canon_findings=[],
            assertions=[],
        )
        _diagnostics(state).warning(
            source="narrative_consistency",
            code="narrative_consistency_fallback",
            message=f"Narrative consistency check failed; skipped: {exc}",
            trace_id=state["trace_id"],
            task="narrative_consistency_check",
            turn_index=state.get("next_turn_index") or state.get("turn_index"),
            details={"validation_skipped": True},
        )
    return {
        "narrative_consistency_review": review,
        "narrative_consistency_warnings": warnings,
        "events": [{
            "step": "narrative_checked",
            "data": {
                "trace_id": state["trace_id"],
                "narrative_consistency_review": model_data(review),
                "warnings": model_data(warnings),
                "revision_required": review.decision == "revise",
                "validation_skipped": validation_skipped,
            },
        }],
    }


def revise_narrative_node(state: GenerationState) -> GenerationState:
    review = state["narrative_consistency_review"]
    instruction = render_revision_instruction(review)
    try:
        composition = _run_source_rewrite(
            state,
            SourceRewriteRequest(
                source_scene_text=state["narrative_composition"].scene_text,
                requirements=[instruction],
            ),
            event_kind="consistency",
        )
    except (
        LLMOutputParseError,
        LLMOutputValidationError,
    ) as exc:
        _diagnostics(state).warning(
            source="narrative_consistency",
            code="narrative_revision_fallback",
            message=(
                "Narrative revision failed; original composition is preserved: "
                f"{exc}"
            ),
            trace_id=state["trace_id"],
            task="narrative_revision",
            turn_index=state.get("next_turn_index") or state.get("turn_index"),
            details={"revision_instruction": instruction},
        )
        return {
            "narrative_revision_instruction": instruction,
            "events": [{
                "step": "narrative_revision_failed",
                "data": {
                    "warning_codes": ["narrative_revision_fallback"],
                    "trace_id": state["trace_id"],
                    "error": str(exc),
                    "revision_instruction": instruction,
                },
            }],
        }
    output_state = _composition_output_state(state, composition)
    return {
        **output_state,
        "narrative_revision_instruction": instruction,
        "events": [{
            "step": "narrative_revised",
            "data": {
                "trace_id": state["trace_id"],
                "revision_instruction": instruction,
                "plot_outline": model_data(output_state["outline"]),
                "scene_result": model_data(output_state["scene_result"]),
            },
        }],
    }


def _run_source_rewrite(
    state: GenerationState,
    request: SourceRewriteRequest,
    *,
    event_kind: str,
):
    runtime_kwargs = _rewrite_runtime_kwargs(
        state,
        rewrite_mode="revise_from_source",
        rewrite_origin=event_kind,
    )
    return SourceNarrativeRewriter(gateway_for(state)).rewrite(
        state["context"],
        request,
        **runtime_kwargs,
    )


def _rewrite_runtime_kwargs(
    state: GenerationState,
    *,
    rewrite_mode: str,
    rewrite_origin: str | None = None,
):
    stream_writer = get_stream_writer()
    if rewrite_origin is not None:
        stream_writer({
            "step": "narrative_revision_started",
            "data": {
                "trace_id": state["trace_id"],
                "rewrite_mode": rewrite_mode,
                "rewrite_origin": rewrite_origin,
            },
        })
    revision = rewrite_mode == "revise_from_source"
    return {
        "recent_scenes": state.get("recent_scenes", ()),
        "turn_index": state["next_turn_index"],
        "trace_id": state["trace_id"],
        "on_stream_start": lambda attempt: stream_writer({
            "step": "scene_stream_started",
            "data": {
                "attempt": attempt,
                "revision": revision,
                "rewrite_mode": rewrite_mode,
                "trace_id": state["trace_id"],
            },
        }),
        "on_scene_text_delta": lambda delta: stream_writer({
            "step": "scene_text_delta",
            "data": {
                "delta": delta,
                "revision": revision,
                "rewrite_mode": rewrite_mode,
                "trace_id": state["trace_id"],
            },
        }),
    }
