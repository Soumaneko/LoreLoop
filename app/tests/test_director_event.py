import json

import pytest
from pydantic import ValidationError

from app.domain.current_state import WorldClock
from app.domain.director import DirectorResourceRef
from app.domain.director_event import (
    DirectorActorRef,
    DirectorEventActorRole,
    DirectorEventFact,
    WorldImpact,
)
from app.domain.director_event.composition import DirectorEventComposition
from app.domain.director_event.views import composer_event_view, generation_event_view
from app.tests.factories.director import make_event, make_event_composition
from app.tests.factories.stores import open_director_event_store
from app.tests.factories.stores import open_world_setting_store


def _event(stage: str | None = None):
    return make_event(
        actors=[DirectorActorRef(name="港务署")],
        source_setting_ids=["setting_1"],
        source_setting_fact_ids=["hidden_1"],
        stage=stage,
    )


def test_event_contract_uses_staged_lifecycle_and_stakes():
    event = _event()

    assert [actor.name for actor in event.actors] == ["港务署"]
    assert all(actor.ref is None for actor in event.actors)
    assert event.stage == "staged"
    assert event.subject == "陷空山脚猎户"
    assert event.stakes_and_resolution.resolution_criteria
    assert event.final_world_impact is None


@pytest.mark.parametrize("factory", [_event, make_event_composition])
@pytest.mark.parametrize("location", [None, "", "   "])
def test_event_location_is_required_and_nonblank(factory, location):
    event = factory()
    data = event.model_dump(exclude={"location"})
    if location is not None:
        data["location"] = location
    with pytest.raises(ValidationError, match="location"):
        type(event).model_validate(data)


def test_composition_fields_are_generated_in_documented_order():
    assert list(DirectorEventComposition.model_fields) == [
        "subject",
        "conflict_core",
        "location",
        "active_obstacles",
        "pre_entry_facts",
        "stakes_and_resolution",
        "title",
        "duration_phases",
    ]


def test_pre_entry_facts_become_initial_current_situation_with_pins():
    composition = make_event_composition(
        pre_entry_facts=["猎户已在山道设卡。", "山脚客栈接到了求救。"],
    )

    event = composition.to_event(
        turn_index=3,
        current_clock=WorldClock(),
        actors=[],
        source_setting_ids=[],
        source_setting_fact_ids=[],
        pinned_fact_indices=[1],
    )

    assert [fact.fact for fact in event.current_situation] == [
        "猎户已在山道设卡。",
        "山脚客栈接到了求救。",
    ]
    assert [fact.pinned for fact in event.current_situation] == [False, True]
    assert all(fact.active for fact in event.current_situation)


def test_event_store_binds_existing_resources_without_owning_their_lifecycle():
    store = open_director_event_store()
    event = _event()
    store.save(event)
    fact = DirectorEventFact(fact="账房已经抵达码头。")
    store.save(event.model_copy(update={"current_situation": [fact]}))

    updated = store.bind_actor(
        event.event_id,
        actor_name="林澈",
        actor_ref=DirectorResourceRef(kind="npc", resource_id="npc_1"),
        turn_index=4,
    )

    assert [actor.name for actor in updated.actors] == ["港务署", "林澈"]
    assert updated.actors[-1] == DirectorActorRef(
        name="林澈",
        ref=DirectorResourceRef(kind="npc", resource_id="npc_1"),
    )
    assert store.get_by_id(event.event_id) == updated
    assert updated.current_situation == [fact]
    store.close()


def test_multiple_unresolved_events_can_be_stored_before_domain_gating():
    store = open_director_event_store()
    first = make_event(turn_index=1)
    second = make_event(turn_index=2)
    store.save(first)
    store.save(second)

    assert first.stage == second.stage == "staged"
    assert len(store.list_active()) == 2
    assert {event.event_id for event in store.list_staged()} == {
        first.event_id,
        second.event_id,
    }
    store.close()


def test_stage_transitions_from_staged_to_active_to_resolved():
    store = open_director_event_store()
    event = _event()
    store.save(event)

    assert store.set_stage(event.event_id, "active", turn_index=5)
    active = store.get_by_id(event.event_id)
    assert active is not None and active.stage == "active"
    assert active.is_active()

    assert store.resolve_event(
        event.event_id,
        turn_index=6,
        resolved_reason="事件核心冲突收束。",
    )
    resolved = store.get_by_id(event.event_id)
    assert resolved is not None and resolved.stage == "resolved"
    assert resolved.resolved_turn == 6
    assert not resolved.is_active()
    store.close()


def test_final_world_impact_is_stored_but_not_applied_to_setting():
    store = open_director_event_store()
    event = _event()
    store.save(event)
    impact = WorldImpact(description="猎户带走了码头封存的一批物资。")
    store.resolve_event(
        event.event_id,
        turn_index=6,
        resolved_reason="猎户离开码头。",
        final_world_impact=impact,
    )

    resolved = store.get_by_id(event.event_id)
    assert resolved is not None and resolved.final_world_impact == impact
    setting_store = open_world_setting_store()
    assert setting_store.count() == 0
    setting_store.close()
    store.close()


def test_event_deadline_is_derived_from_required_current_clock():
    event = make_event_composition(duration_phases=7).to_event(
        turn_index=3,
        current_clock=WorldClock(day=4, phase="黄昏"),
        actors=[],
        source_setting_ids=[],
        source_setting_fact_ids=[],
    )

    assert event.deadline_clock == WorldClock(day=5, phase="黄昏")


def test_actor_role_rejects_blank_role_in_event():
    with pytest.raises(ValidationError):
        DirectorEventActorRole(
            actor_key="actor_1",
            role_in_event="   ",
        )


@pytest.mark.parametrize("obstacle_count", [1, 6])
def test_composition_requires_two_to_five_active_obstacles(obstacle_count):
    payload = make_event_composition().model_dump()
    payload["active_obstacles"] = [f"障碍 {index}" for index in range(obstacle_count)]

    with pytest.raises(ValidationError):
        DirectorEventComposition.model_validate(payload)


@pytest.mark.parametrize(
    "field,value",
    [
        ("resolution_criteria", "封" * 81),
        ("player_rewards", "赏" * 121),
        ("failure_or_ignore_impact", "毁" * 121),
    ],
)
def test_stakes_and_resolution_enforces_compact_bounds(field, value):
    payload = make_event_composition().model_dump()
    payload["stakes_and_resolution"][field] = value[:-1]
    DirectorEventComposition.model_validate(payload)
    payload["stakes_and_resolution"][field] = value
    if field == "failure_or_ignore_impact":
        from app.domain.director_event.schemas import StakesAndResolution
        StakesAndResolution.model_validate(payload["stakes_and_resolution"])

    with pytest.raises(ValidationError):
        DirectorEventComposition.model_validate(payload)


def test_event_design_conception_separates_prompt_target_from_hard_limit(monkeypatch):
    from app.core.llm import MockLLM
    from app.domain.director_event.design import (
        CONCEPTION_HARD_LIMIT,
        CONCEPTION_PROMPT_TARGET,
        DirectorEventDesign,
        DirectorEventDesigner,
    )

    captured = {}
    conception_over_target = "构" * (CONCEPTION_PROMPT_TARGET + 15)
    response = {
        "current_story_direction": "主角停留在旅店准备赴约。",
        "conception": conception_over_target,
        "subject": "北口打手",
        "actor_roles": [{"actor_key": "actor_1", "role_in_event": "现场拦阻"}],
        "additional_npcs": [],
        "conflict_core": "对方公开拦阻逼迫主角表态。",
    }
    mock = MockLLM()
    mock.set_responses([json.dumps(response, ensure_ascii=False)])
    gateway = mock.build_gateway()
    original_run = gateway.run

    def record(**kwargs):
        captured["output_schema"] = json.loads(kwargs["input_data"]["output_schema_json"])
        return original_run(**kwargs)

    monkeypatch.setattr(gateway, "run", record)

    result = DirectorEventDesigner(gateway).design(
        input_data={
            "event_mode": "contextual",
            "core_memory_json": "{}",
            "current_state_json": "{}",
            "recent_summaries_json": "[]",
            "settings_json": "[]",
            "required_actors_json": json.dumps([{"actor_key": "actor_1"}]),
            "events_json": "[]",
            "director_guidance": "北口发生公开拦阻。",
        }
    )
    assert result.conception == conception_over_target
    assert captured["output_schema"]["properties"]["conception"]["maxLength"] == CONCEPTION_PROMPT_TARGET

    DirectorEventDesign.model_validate({**response, "conception": "构" * CONCEPTION_HARD_LIMIT})
    with pytest.raises(ValidationError):
        DirectorEventDesign.model_validate({**response, "conception": "构" * (CONCEPTION_HARD_LIMIT + 1)})


def test_generation_view_separates_staged_location_from_active_resolution():
    event = _event()
    staged = generation_event_view(event)
    assert staged["stage"] == "staged"
    assert staged["location"] == event.location
    assert "active_obstacles" not in staged
    assert "resolution_criteria" not in staged
    assert "stakes_and_resolution" not in staged

    active = generation_event_view(event.model_copy(update={"stage": "active"}))
    assert active["stage"] == "active"
    assert active["active_obstacles"] == event.active_obstacles
    assert active["resolution_criteria"] == event.stakes_and_resolution.resolution_criteria
    assert "location" not in active
    assert "failure_or_ignore_impact" not in json.dumps(active, ensure_ascii=False)


def test_composer_view_separates_background_and_includes_location():
    event = _event()
    staged = composer_event_view(event)
    assert staged["current_situation"] == [fact.fact for fact in event.current_situation]
    assert staged["dm_background"] == {
        "conflict_core": event.conflict_core,
        "active_obstacles": event.active_obstacles,
        "player_rewards": event.stakes_and_resolution.player_rewards,
    }
    assert {"conflict_core", "active_obstacles", "player_rewards"}.isdisjoint(staged)
    assert "resolution_criteria" not in staged
    assert "failure_or_ignore_impact" not in staged
    assert "deadline_clock" not in staged
