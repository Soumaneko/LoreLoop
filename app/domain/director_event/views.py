import json

from .schemas import DirectorEvent


def updater_event_view(event: DirectorEvent) -> dict:
    view = event.semantic_view()
    return {key: view[key] for key in (
        "event_id", "title", "subject", "conflict_core", "active_obstacles",
        "current_situation", "actors",
    )}


def generation_event_view(event: DirectorEvent) -> dict:
    view = updater_event_view(event)
    view.update(stage=event.stage, deadline_clock=event.deadline_clock.model_dump(mode="json"))
    if event.stage == "staged":
        del view["active_obstacles"]
        view["entry_point"] = event.entry_point
    else:
        view["resolution_criteria"] = event.stakes_and_resolution.resolution_criteria
    return view


def composer_event_view(event: DirectorEvent) -> dict:
    view = updater_event_view(event)
    view["player_rewards"] = event.stakes_and_resolution.player_rewards
    view["actors"] = [actor.name for actor in event.actors]
    view["current_situation"] = [fact.fact for fact in event.current_situation if fact.active]
    if event.stage == "staged":
        view["entry_point"] = event.entry_point
    return view


def project_director_events(events: list[DirectorEvent]) -> str:
    return json.dumps(
        [composer_event_view(event) for event in events if event.stage == "active"],
        ensure_ascii=False, indent=2,
    )
