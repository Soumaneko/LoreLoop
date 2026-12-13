from pydantic import BaseModel, Field

from app.domain.core_memory.schemas import CoreMemory
from app.domain.director.schemas import DirectorStageMaterial
from app.domain.current_state.schemas import CurrentState, WorldClock
from app.domain.director_event.reviewer import (
    DirectorEventExpiryReviewer,
)
from app.domain.director_event.schemas import (
    DirectorEvent,
    WorldImpact,
    DirectorEventExpiryResult,
)
from app.domain.director_event.store import DirectorEventStore
from app.domain.scene_summary.schemas import SceneSummary


class DirectorEventWorkflowResult(BaseModel):
    event_id: str
    active_before: DirectorEvent
    active_after: DirectorEvent | None = None
    review_result: DirectorEventExpiryResult | None = None
    notes: list[str] = Field(default_factory=list)


def activate_used_events(
    *, materials: list[DirectorStageMaterial], used_resource_ids: list[str],
    turn_index: int, store: DirectorEventStore,
) -> list[str]:
    activated = []
    for material in materials:
        if material.kind != "event" or material.resource_id not in used_resource_ids:
            continue
        if material.payload.get("event_id") != material.resource_id:
            continue
        event = store.get_by_id(material.resource_id)
        if event and event.stage == "staged" and store.set_stage(
            event.event_id, "active", turn_index=turn_index,
        ):
            activated.append(event.event_id)
    return activated


def resolve_expired_staged_events(
    *, current_clock: WorldClock, turn_index: int, store: DirectorEventStore,
) -> list[str]:
    resolved = []
    for event in store.list_staged():
        if event.created_turn >= turn_index or not current_clock.has_reached(event.deadline_clock):
            continue
        if store.resolve_event(
            event.event_id, turn_index=turn_index,
            resolved_reason="事件在切入前到期，按无人干预结果结算。",
            final_world_impact=WorldImpact(description=event.stakes_and_resolution.failure_or_ignore_impact),
        ):
            resolved.append(event.event_id)
    return resolved


def expire_active_events_workflow(
    *,
    due_events: list[DirectorEvent],
    user_input: str,
    scene_facts: str,
    current_state: CurrentState,
    core_memory: CoreMemory,
    scene_summaries: list[SceneSummary],
    turn_index: int,
    store: DirectorEventStore,
    reviewer: DirectorEventExpiryReviewer,
    trace_id: str | None = None,
) -> list[DirectorEventWorkflowResult]:
    batch = reviewer.review_batch(
        events=due_events,
        user_input=user_input,
        scene_facts=scene_facts,
        current_state=current_state,
        core_memory=core_memory,
        scene_summaries=scene_summaries,
        trace_id=trace_id,
    )
    by_id = {event.event_id: event for event in due_events}

    results: list[DirectorEventWorkflowResult] = []
    for review in batch.reviews:
        active = by_id[review.event_id]
        if review.player_still_involved:
            reason = "事件到期时玩家仍在实际介入，退出导演后台管理：" + review.reason
            notes = ["resolved_due_event_with_active_player"]
        else:
            reason = "事件到期时玩家已停止介入，结算最终世界影响：" + review.reason
            notes = ["resolved_due_event_after_disengagement"]
        store.resolve_event(
            active.event_id, turn_index=turn_index,
            resolved_reason=reason, final_world_impact=review.final_world_impact,
        )

        active_after = store.get_by_id(active.event_id)
        results.append(
            DirectorEventWorkflowResult(
                event_id=active.event_id,
                active_before=active,
                active_after=active_after,
                review_result=review,
                notes=notes,
            )
        )
    return results
