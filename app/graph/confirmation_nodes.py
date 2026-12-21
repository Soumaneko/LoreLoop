from __future__ import annotations

from typing import Any

from app.core.cancellation import raise_if_cancelled
from app.core.diagnostics import diagnostics_from_state as _diagnostics
from app.core.llm.errors import (
    LLMOutputParseError,
    LLMOutputValidationError,
)
from app.domain.action_preview.agent import ActionPreviewAgent
from app.domain.confirmed_history import build_turn_documents
from app.domain.continuity import ContinuityProjector
from app.domain.current_state import StateChangeSet, StateUpdater
from app.domain.director_npc.planner import NPCPlanner
from app.domain.director.schemas import DirectorSkillExecution, DirectorSkillExecutionBatch
from app.domain.director.skills import DIRECTOR_MODEL_FAILURES
from app.domain.director_event.reward_creator import EventRewardCreator
from app.domain.director_event.reviewer import (
    DirectorEventExpiryReviewer,
)
from app.domain.director_event.workflows import (
    activate_used_events,
    resolve_expired_staged_events,
    expire_active_events_workflow,
)
from app.core.text import normalize_compact_key
from app.domain.npc_profile.identity_resolver import archive_alias_surfaces
from app.domain.npc_profile.workflows import (
    apply_confirmed_npc_turn,
)
from app.domain.scene_summary.summarizer import SceneSummarizer
from app.domain.world_setting.creator import WorldSettingCreator
from app.domain.world_setting.replenishment import replenishment_inputs
from app.domain.world_setting.schemas import setting_matches_text
from app.runtime.director_mutation import (
    DirectorPendingMutationPlan, DirectorPlanRejected, apply_director_mutations,
)
from app.runtime.serialization import model_data

from .confirmation_cache import ConfirmationCache
from .confirmation_state import ConfirmationState
from app.domain.director.confirmation import DirectorConfirmationExecutor


def _gateway_for(state: ConfirmationState):
    pipeline_input = state["pipeline_input"]
    return state["runtime_services"].gateway(
        turn_index=pipeline_input.turn_index,
        session_type="confirmation",
    )


def continuity_project_node(state: ConfirmationState) -> ConfirmationState:
    pipeline_input = state["pipeline_input"]
    cache = ConfirmationCache(state["cache"])
    documents = build_turn_documents(
        scene_id=state["updated_state"].scene.scene_id,
        turn_index=pipeline_input.turn_index,
        user_input=pipeline_input.user_input,
        scene_text=state["effective_scene_text"],
    )
    active_items = state["active_continuity_items"]
    active_count = len(active_items)
    computed = False
    projector: ContinuityProjector | None = None

    def compute_projection():
        nonlocal computed, projector
        computed = True
        projector = ContinuityProjector(_gateway_for(state))
        return projector.project(
            current_documents=documents,
            active_items=active_items,
            player_name=state["updated_state"].player.name,
            trace_id=state["trace_id"],
        )

    projection = cache.compute_if_missing(
        "continuity_projection",
        compute_projection,
    )
    diagnostics = _diagnostics(state)
    if computed and projector is not None:
        for warning in getattr(projector, "last_warnings", []):
            diagnostics.warning(
                source="continuity",
                code=warning.code,
                message=warning.message,
                trace_id=state["trace_id"],
                task="continuity_project",
                turn_index=getattr(pipeline_input, "turn_index", None),
            )
    return {
        "continuity_projection": projection,
        "events": [{
            "step": "continuity_projected",
            "data": {
                "active_count": active_count,
                "warning_codes": [warning.code for warning in getattr(projector, "last_warnings", [])],
                "continuity_projection": model_data(projection),
            },
        }],
    }


def state_update_node(state: ConfirmationState) -> ConfirmationState:
    pipeline_input = state["pipeline_input"]
    trace_id = state["trace_id"]
    cache = ConfirmationCache(state["cache"])
    computed = False

    def compute_update():
        nonlocal computed
        computed = True
        gateway = _gateway_for(state)
        updater = StateUpdater(gateway)
        npc_aliases = {
            profile.name: [
                *profile.aliases,
                *profile.recall_aliases,
            ]
            for profile in state["existing_npc_profiles"]
            if profile.name
            and (profile.aliases or profile.recall_aliases)
        }
        profiles_by_name = {
            normalize_compact_key(profile.name): profile for profile in state["existing_npc_profiles"]
        }
        for usage in state.get("npc_usages", []):
            profile = profiles_by_name.get(normalize_compact_key(usage.name))
            if profile is not None:
                npc_aliases[profile.name] = list(dict.fromkeys([
                    *npc_aliases.get(profile.name, []), *archive_alias_surfaces(usage.surfaces),
                ]))
        paragraph_texts = {
            document.document_id: document.text
            for document in build_turn_documents(
                scene_id=state["state_before_update"].scene.scene_id,
                turn_index=pipeline_input.turn_index,
                user_input=pipeline_input.user_input,
                scene_text=state["effective_scene_text"],
            )
            if document.source_type == "scene_paragraph"
        }
        updated_state = updater.update(
            state["state_before_update"],
            core_memory=state["core_memory"],
            npc_aliases=npc_aliases,
            paragraph_texts=paragraph_texts,
            trace_id=trace_id,
        )
        state_change_set = getattr(
            updater,
            "last_change_set",
            StateChangeSet(decision="State update produced no change set."),
        )
        state_update_warnings = list(getattr(updater, "last_warnings", []))
        return updated_state, state_change_set, state_update_warnings

    updated_state, state_change_set, state_update_warnings = cache.atomic(
        "updated_state",
        "state_change_set",
        "state_update_warnings",
        factory=compute_update,
    )
    diagnostics = _diagnostics(state)
    if computed:
        for warning in state_update_warnings:
            warning_data = model_data(warning)
            diagnostics.warning(
                source="state_update",
                code=warning.code,
                message=warning.message,
                trace_id=trace_id,
                task="state_update",
                turn_index=getattr(pipeline_input, "turn_index", None),
                details=warning_data,
            )
    return {
        "updated_state": updated_state,
        "state_change_set": state_change_set,
        "state_update_warnings": state_update_warnings,
        "events": [{
            "step": "state_update_done",
            "data": {
                "state_after": model_data(updated_state),
                "state_changes": model_data(state_change_set),
                "warnings": model_data(state_update_warnings),
            },
        }],
    }


def scene_summarize_node(state: ConfirmationState) -> ConfirmationState:
    pipeline_input = state["pipeline_input"]
    cache = ConfirmationCache(state["cache"])
    computed = False
    summarizer: SceneSummarizer | None = None

    def compute_turn_summary():
        nonlocal computed, summarizer
        computed = True
        summarizer = SceneSummarizer(_gateway_for(state))
        return summarizer.summarize_turn(
            scene_text=state["confirmation_scene_text"],
            current_state=state["updated_state"],
            core_memory=state["core_memory"],
            scene_id=state["updated_state"].scene.scene_id,
            turn_index=pipeline_input.turn_index,
            trace_id=state["trace_id"],
        )

    turn_summary = cache.compute_if_missing("turn_summary", compute_turn_summary)
    diagnostics = _diagnostics(state)
    if computed and summarizer is not None:
        for warning in getattr(summarizer, "last_warnings", []):
            diagnostics.warning(
                source="scene_summary",
                code=warning.code,
                message=warning.message,
                trace_id=state["trace_id"],
                task="scene_summarize",
                turn_index=getattr(pipeline_input, "turn_index", None),
            )
    return {
        "turn_summary": turn_summary,
        "events": [{
            "step": "scene_summarized",
            "data": {"turn_summary": model_data(turn_summary), "warning_codes": [warning.code for warning in getattr(summarizer, "last_warnings", [])]},
        }],
    }


def action_preview_node(state: ConfirmationState) -> ConfirmationState:
    pipeline_input = state["pipeline_input"]
    trace_id = state["trace_id"]
    cache = ConfirmationCache(state["cache"])
    computed = False
    agent: ActionPreviewAgent | None = None

    def compute_action_preview():
        nonlocal computed, agent
        scene_was_edited = (
            state["effective_scene_text"]
            != pipeline_input.scene_result.scene_text
        )
        computed = True
        agent = ActionPreviewAgent(_gateway_for(state))
        return agent.generate(
            current_state=state["updated_state"],
            core_memory=state["core_memory"],
            recent_summaries=state.get("recent_summaries", []),
            next_action_directions=(
                []
                if scene_was_edited
                else pipeline_input.scene_result.next_action_directions
            ),
            scene_text=state["effective_scene_text"],
            trace_id=trace_id,
        )

    action_preview = cache.compute_if_missing("action_preview", compute_action_preview)
    diagnostics = _diagnostics(state)
    if computed and agent is not None:
        for warning in getattr(agent, "last_warnings", []):
            diagnostics.warning(
                source="action_preview",
                code=warning.code,
                message=warning.message,
                trace_id=trace_id,
                task="action_preview",
                turn_index=getattr(pipeline_input, "turn_index", None),
            )
    return {
        "action_preview": action_preview,
        "events": [{
            "step": "action_preview_done",
            "data": {
                "warning_codes": [warning.code for warning in getattr(agent, "last_warnings", [])],
                "action_preview": model_data(action_preview),
            },
        }],
    }


def director_agent_confirm_node(state: ConfirmationState) -> ConfirmationState:
    pipeline_input = state["pipeline_input"]
    if not state.get("write_db", True):
        cache = ConfirmationCache(state["cache"])
        return {
            "director_decision": cache.result("director_decision"),
            "director_executions": cache.result("director_executions"),
        }

    cache = ConfirmationCache(state["cache"])
    computed = False
    executor: DirectorConfirmationExecutor | None = None

    def compute_decision():
        nonlocal computed, executor
        computed = True
        executor = DirectorConfirmationExecutor(
            gateway=_gateway_for(state),
            stores=state["runtime_services"].stores,
            core_memory=state["core_memory"],
            current_state=state["updated_state"],
            user_input=pipeline_input.user_input,
            selection_summaries=state.get("selection_summaries", []),
            turn_index=pipeline_input.turn_index,
            trace_id=state["trace_id"],
            scene_text=state["effective_scene_text"],
        )
        return executor.run()

    decision, executions = cache.atomic(
        "director_decision",
        "director_executions",
        factory=compute_decision,
    )
    diagnostics = _diagnostics(state)
    if computed and executor is not None:
        for warning in getattr(executor, "last_warnings", []):
            diagnostics.warning(
                source="director",
                code=warning.code,
                message=warning.message,
                trace_id=state["trace_id"],
                task="director_agent_confirm",
                turn_index=getattr(pipeline_input, "turn_index", None),
            )
    return {
        "director_decision": decision,
        "director_executions": executions,
        "events": [{
            "step": "director_agent_confirmed",
            "data": {
                "director_decision": model_data(decision),
                "warning_codes": [warning.code for warning in getattr(executor, "last_warnings", [])],
                "director_executions": model_data(executions),
            },
        }],
    }


def npc_profile_update_node(state: ConfirmationState) -> ConfirmationState:
    cache = ConfirmationCache(state["cache"])
    if not state.get("write_db", True):
        return {"updated_npc_profile_ids": []}
    pipeline_input = state["pipeline_input"]
    trace_id = state["trace_id"]
    computed = False

    def compute_npc_update():
        nonlocal computed
        computed = True
        with state["runtime_services"].stores.npc_profile as npc_store:
            return apply_confirmed_npc_turn(
                npc_store=npc_store,
                gateway=_gateway_for(state),
                npc_usages=state.get("npc_usages", []),
                current_state=state["updated_state"],
                user_input=pipeline_input.user_input,
                scene_text=state["effective_scene_text"],
                turn_index=pipeline_input.turn_index,
                scene_id=state["updated_state"].scene.scene_id,
                trace_id=trace_id,
            )

    node_result = cache.compute_if_missing("npc_turn_result", compute_npc_update)
    warnings = node_result.process_result.warnings
    warning_summary = [
        {
            "npc_name": warning.npc_name,
            "field": warning.field_name,
            "code": warning.code,
            "evidence_ids": list(warning.evidence_ids),
        }
        for warning in warnings
    ]
    diagnostics = _diagnostics(state)
    update_events = []
    if computed:
        for warning in warnings:
            diagnostics.warning(
                source="npc_batch_update",
                code=warning.code,
                message=warning.message,
                trace_id=trace_id,
                task="npc_batch_update",
                turn_index=getattr(pipeline_input, "turn_index", None),
                details={
                    "npc_name": warning.npc_name,
                    "field": warning.field_name,
                    "evidence_ids": list(warning.evidence_ids),
                },
            )
        update_events = [{
            "step": "npc_profile_updated",
            "data": {
                "updated_npc_profile_ids": node_result.updated_npc_profile_ids,
                "warnings": warning_summary,
            },
        }]
    return {
        "updated_npc_profile_ids": node_result.updated_npc_profile_ids,
        "npc_warnings": warning_summary,
        "events": update_events,
    }


def setting_appearance_update_node(state: ConfirmationState) -> ConfirmationState:
    """Count once how many world settings appear in the confirmed scene text.

    Mirrors npc_profile_update_node: writes directly to the store, keeps its
    result in the write-scoped confirmation cache so re-entry never double
    counts, and rolls back with the confirmation as a whole on failure.
    """
    if not state.get("write_db", True):
        return {"recorded_setting_ids": []}
    cache = ConfirmationCache(state["cache"])
    if cache.produced("recorded_setting_ids"):
        return {"recorded_setting_ids": cache.result("recorded_setting_ids")}
    folded_text = state["effective_scene_text"].casefold()
    recorded_ids: list[str] = []
    if folded_text:
        with state["runtime_services"].stores.world_setting as setting_store:
            for setting in setting_store.list_all():
                if setting_matches_text(setting, folded_text):
                    if setting_store.record_mention(setting.setting_id):
                        recorded_ids.append(setting.setting_id)
    return {
        "recorded_setting_ids": recorded_ids,
        "events": [{
            "step": "setting_appearances_recorded",
            "data": {"count": len(recorded_ids)},
        }],
    }


def director_event_activation_node(state: ConfirmationState) -> ConfirmationState:
    if not state.get("write_db", True):
        return {}
    pipeline_input = state["pipeline_input"]
    used = pipeline_input.scene_result.director_usages_for_text(state["effective_scene_text"])
    stage = getattr(state["pending"], "director_stage", None)
    if not used or stage is None:
        return {}
    with state["runtime_services"].stores.director_event as store:
        activated = activate_used_events(
            materials=stage.materials, used_resource_ids=used,
            turn_index=pipeline_input.turn_index, store=store,
        )
    return {"events": [{"step": "director_events_activated", "data": {"event_ids": activated}}]}


def director_staged_expiry_node(state: ConfirmationState) -> ConfirmationState:
    if not state.get("write_db", True):
        return {}
    with state["runtime_services"].stores.director_event as store:
        resolved = resolve_expired_staged_events(
            current_clock=state["updated_state"].world_clock,
            turn_index=state["pipeline_input"].turn_index, store=store,
        )
    return {"events": [{"step": "director_staged_events_expired", "data": {"event_ids": resolved}}]}


def director_event_expiry_node(state: ConfirmationState) -> ConfirmationState:
    pipeline_input = state["pipeline_input"]
    if not state.get("write_db", True):
        return {
            "director_event_reviews": ConfirmationCache(
                state["cache"]
            ).result("director_event_reviews")
            or [],
        }

    cache = ConfirmationCache(state["cache"])
    if cache.produced("director_event_reviews"):
        return {"director_event_reviews": cache.result("director_event_reviews")}

    turn_index = pipeline_input.turn_index
    reviews = []
    review_warnings: list[tuple[str, str]] = []
    with state["runtime_services"].stores.director_event as event_store:
        active_events = [
            event
            for event in event_store.list_active()
            if event.created_turn < turn_index
        ]
        due_events = [
            event for event in active_events
            if event.stage == "active"
            and state["updated_state"].world_clock.has_reached(event.deadline_clock)
        ]
        if due_events:
            try:
                active_results = expire_active_events_workflow(
                    due_events=due_events,
                    user_input=pipeline_input.user_input,
                    scene_text=state["effective_scene_text"],
                    current_state=state["updated_state"],
                    core_memory=state["core_memory"],
                    scene_summaries=state.get("selection_summaries", []),
                    turn_index=turn_index,
                    store=event_store,
                    reviewer=DirectorEventExpiryReviewer(_gateway_for(state)),
                    trace_id=state["trace_id"],
                )
            except (
                LLMOutputParseError,
                LLMOutputValidationError,
            ) as exc:
                review_warnings.append((
                    "director_event_review_fallback",
                    f"Event expiry review failed; skipped: {exc}",
                ))
            else:
                reviews.extend(
                    result.model_dump(mode="json")
                    for result in active_results
                )

    diagnostics = _diagnostics(state)
    for code, message in review_warnings:
        diagnostics.warning(
            source="director_event",
            code=code,
            message=message,
            trace_id=state["trace_id"],
            task="director_event_review",
            turn_index=getattr(pipeline_input, "turn_index", None),
        )
    return {
        "director_event_reviews": reviews,
        "events": [{
            "step": "director_event_reviewed",
            "data": {
                "warning_codes": [code for code, _ in review_warnings],
                "director_event_reviews": reviews,
            },
        }],
    }


def director_event_reward_node(state: ConfirmationState) -> ConfirmationState:
    """Create aftermath reward offers only for Events actively resolved this turn."""
    if not state.get("write_db", True) or state.get("node_errors"):
        return {}
    cache = ConfirmationCache(state["cache"])
    if cache.produced("event_reward_offer_ids"):
        return {}

    batch = state.get("director_executions")
    resolved_event_ids = [
        execution.output["event_id"]
        for execution in (batch.executions if batch else [])
        if (
            execution.skill == "maintain_event"
            and isinstance(execution.output, dict)
            and execution.output.get("stage_before") == "active"
            and execution.output.get("stage_after") == "resolved"
            and execution.output.get("event_id")
        )
    ]
    if not resolved_event_ids:
        cache.set_result("event_reward_offer_ids", [])
        return {}

    stores = state["runtime_services"].stores
    turn = state["pipeline_input"].turn_index
    creator = EventRewardCreator(_gateway_for(state))
    created_ids: list[str] = []
    events_out: list[dict[str, Any]] = []

    for event_id in dict.fromkeys(resolved_event_ids):
        if stores.event_reward_offer.get_by_event_id(event_id) is not None:
            continue
        event = stores.director_event.get_by_id(event_id)
        if event is None or event.stage != "resolved":
            continue
        try:
            raise_if_cancelled()
            offer = creator.create(
                core_memory=state["core_memory"],
                current_state=state["updated_state"],
                event=event,
                scene_text=state["effective_scene_text"],
                recent_summaries=state.get("selection_summaries", []),
                turn_index=turn,
                trace_id=state["trace_id"],
            )
            raise_if_cancelled()
            stores.event_reward_offer.save(offer)
            created_ids.append(offer.offer_id)
            events_out.append({
                "step": "director_event_reward_created",
                "data": {"offer_id": offer.offer_id, "event_id": event.event_id},
            })
        except DIRECTOR_MODEL_FAILURES as exc:
            _diagnostics(state).warning(
                source="director",
                code="director_event_reward_failed",
                message=f"event reward generation failed for {event_id}: {exc}",
                trace_id=state["trace_id"],
                task="director_event_reward",
                turn_index=turn,
            )
            events_out.append({
                "step": "director_event_reward_failed",
                "data": {"event_id": event_id},
            })

    cache.set_result("event_reward_offer_ids", created_ids)
    return {"events": events_out} if events_out else {}


def director_npc_plan_node(state: ConfirmationState) -> ConfirmationState:
    if not state.get("write_db", True) or state.get("node_errors"):
        return {}
    cache = ConfirmationCache(state["cache"])
    if cache.produced("planned_npc_id"):
        return {}
    stores = state["runtime_services"].stores
    turn = state["pipeline_input"].turn_index
    events = stores.director_event.list_all()
    if any(e.stage != "resolved" for e in events) or not any(e.resolved_turn == turn for e in events):
        return {}

    def warn(code, message):
        _diagnostics(state).warning(
            source="director", code=code, message=message, trace_id=state["trace_id"],
            task="director_npc_plan", turn_index=turn,
        )

    try:
        raise_if_cancelled()
        draft, warnings = NPCPlanner(_gateway_for(state)).prepare(
            core_memory=state["core_memory"], current_state=state["updated_state"],
            summaries=state.get("selection_summaries", []), events=events,
            settings=stores.world_setting.list_all(), profiles=stores.npc_profile.list_all(),
            drafts=stores.director_npc.list_prepared(), turn_index=turn, trace_id=state["trace_id"],
        )
        raise_if_cancelled()
        apply_director_mutations(DirectorPendingMutationPlan(npc_drafts=[draft]), stores)
    except (*DIRECTOR_MODEL_FAILURES, DirectorPlanRejected) as exc:
        warn("director_npc_plan_failed", str(exc))
        cache.set_result("planned_npc_id", None)
        return {"events": [{"step": "director_npc_plan_failed", "data": {}}]}
    for warning in warnings:
        warn(warning.code, warning.message)
    cache.set_result("planned_npc_id", draft.draft_id)
    output = {"npc_id": draft.draft_id, "name": draft.name}
    previous = state.get("director_executions") or DirectorSkillExecutionBatch()
    batch = DirectorSkillExecutionBatch(executions=[
        *previous.executions,
        DirectorSkillExecution(request_id="npc_plan", skill="create_npc", output=output),
    ])
    cache.set_result("director_executions", batch)
    return {
        "director_executions": batch,
        "events": [{"step": "director_npc_planned", "data": output}],
    }


def setting_replenishment_node(state: ConfirmationState) -> ConfirmationState:
    """Recheck inventory after the Director and expiry writes in this transaction."""
    if not state.get("write_db", True) or state.get("node_errors"):
        return {}
    cache = ConfirmationCache(state["cache"])
    if cache.produced("replenished_setting_id"):
        return {}

    pipeline = state["pipeline_input"]
    stores = state["runtime_services"].stores
    settings = stores.world_setting.list_all()
    rules = getattr(state["pending"], "rules", None)
    inputs = replenishment_inputs(
        settings=settings, events=stores.director_event.list_all(), turn_index=pipeline.turn_index,
        strategy=getattr(rules, "setting_replenishment", "threshold"),
        current_state=state["updated_state"], summaries=state.get("selection_summaries", []),
        user_input=pipeline.user_input,
    )
    if inputs is None:
        cache.set_result("replenished_setting_id", None)
        return {}

    def warn(code, message):
        _diagnostics(state).warning(
            source="world_setting", code=code, message=message, trace_id=state["trace_id"],
            task="director_setting_replenish", turn_index=pipeline.turn_index,
        )

    try:
        raise_if_cancelled()
        creator = WorldSettingCreator(_gateway_for(state))
        setting = creator.replenish(
            core_memory=state["core_memory"], existing_settings=settings,
            turn_index=pipeline.turn_index, trace_id=state["trace_id"], **inputs,
        )
        if setting_matches_text(setting, state["effective_scene_text"].casefold()):
            setting.hit_count = 1
        raise_if_cancelled()
        apply_director_mutations(DirectorPendingMutationPlan(settings=[setting]), stores)
    except (*DIRECTOR_MODEL_FAILURES, DirectorPlanRejected) as exc:
        warn("setting_replenishment_failed", str(exc))
        cache.set_result("replenished_setting_id", None)
        return {"events": [{"step": "setting_replenishment_failed", "data": {}}]}
    for message in creator.last_warnings:
        warn("setting_replenishment_truncated", message)
    cache.set_result("replenished_setting_id", setting.setting_id)
    return {"events": [{"step": "setting_replenished", "data": {
        "setting_id": setting.setting_id, "kind": setting.kind,
    }}]}
