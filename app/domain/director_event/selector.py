import hashlib
import json

from app.domain.core_memory.schemas import CoreMemory
from app.domain.current_state.schemas import CurrentState
from app.domain.scene_summary.schemas import SceneSummary
from app.domain.world_setting.schemas import WorldSetting
from app.domain.views import (
    project_current_state,
    project_scene_summaries,
)

from .schemas import DirectorEvent, EventMode

EVENT_SETTING_WINDOW_SIZE = 4


def recent_resolved_events(events: list[DirectorEvent]) -> list[dict]:
    resolved = sorted(
        (event for event in events if event.stage == "resolved"),
        key=lambda event: event.resolved_turn or 0, reverse=True,
    )
    return [
        {"title": event.title, "subject": event.subject, "conflict_core": event.conflict_core,
         "resolved_reason": event.resolved_reason, "resolved_turn": event.resolved_turn}
        for event in resolved[:3]
    ]


def _used_fact_ids_by_setting(
    events: list[DirectorEvent],
) -> dict[str, set[str]]:
    used: dict[str, set[str]] = {}
    for event in events:
        for setting_id in event.source_setting_ids:
            used.setdefault(setting_id, set()).update(
                event.source_setting_fact_ids
            )
    return used


def hidden_fact_id(content: str) -> str:
    # Editing or reordering other facts must not change what was consumed.
    return "fact_" + hashlib.sha256(content.encode()).hexdigest()[:16]


def unused_hidden_facts(
    settings: list[WorldSetting], events: list[DirectorEvent],
) -> dict[str, dict[str, str]]:
    used = _used_fact_ids_by_setting(events)
    available = {}
    for setting in settings:
        facts = {hidden_fact_id(text): text for text in setting.hidden_facts}
        for fact_id in used.get(setting.setting_id, ()):
            facts.pop(fact_id, None)
        if facts:
            available[setting.setting_id] = facts
    return available


def event_eligible_setting_ids(
    settings: list[WorldSetting], events: list[DirectorEvent],
) -> set[str]:
    return set(unused_hidden_facts(settings, events))


def build_event_creation_inputs(
    *, recent_events: list[dict], current_state: CurrentState, core_memory: CoreMemory,
    recent_summaries: list[SceneSummary], setting: WorldSetting, event_mode: EventMode,
    required_actors: list[dict], guidance: str,
) -> dict:
    input_data = {
        "events_json": json.dumps(
            recent_events,
            ensure_ascii=False,
            indent=2,
        ),
        "current_state_json": project_current_state(current_state),
        "core_memory_json": core_memory.model_dump_json(indent=2),
        "recent_summaries_json": project_scene_summaries(recent_summaries or []),
        "settings_json": json.dumps(
            [setting.director_view()],
            ensure_ascii=False,
            indent=2,
        ),
        "required_actors_json": json.dumps(
            required_actors,
            ensure_ascii=False,
            indent=2,
        ),
        "director_guidance": guidance,
        "event_mode": event_mode,
    }
    return input_data
