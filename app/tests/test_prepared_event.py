import json
import sqlite3
from contextlib import closing

import pytest

from app.domain.core_memory import CoreMemory
from app.domain.current_state import WorldClock
from app.domain.director.confirmation import DirectorConfirmationExecutor
from app.domain.director_event.composition import DirectorEventComposition
from app.domain.director_event.prepared import PreparedEvent
from app.domain.director_event.prepared_store import PreparedEventStore
from app.domain.director.schemas import DirectorResourceRef
from app.domain.director_event.schemas import (
    MAX_ACTIVE_EVENT_FACTS,
    DirectorActorRef,
    EventHook,
    WorldImpact,
)
from app.domain.npc_profile.schemas import NPCProfile
from app.domain.world_setting import WorldSetting
from app.runtime.campaign_migration import (
    ensure_campaign_database,
    validate_campaign_database,
)
from app.runtime.paths import CampaignPaths
from app.runtime.uow import CampaignUnitOfWork
from app.graph import confirmation_graph
from app.tests.test_turn_confirmation import _prepare_persistence_test
from app.tests.factories.director import (
    ScriptedDirectorGateway,
    make_current_state,
    make_director_npc,
)


def make_composition(**changes) -> DirectorEventComposition:
    values = {
        "conception": "港口旧案背后的隐秘货路。",
        "subject": "旧盐仓",
        "current_situation": ["旧盐仓夜里仍有人出入。"],
        "intent": "转移走私货物",
        "plan": "趁夜转移货物并抹去账目。",
        "macro_intent": "走私网络试图继续控制港口夜路。",
        "hook_pool": [
            EventHook(
                hook_id="hook_wheels",
                kind="rumor",
                content="港口有人议论夜里的车轮声。",
                trigger_anchors=["港口", "旧盐仓"],
            )
        ],
        "world_impact": WorldImpact(description="港口夜间秩序恶化。"),
        "title": "夜盐仓",
        "duration_phases": 3,
    }
    values.update(changes)
    return DirectorEventComposition(**values)


def seed_setting(stores, *, public_facts=None, hidden_facts=None) -> WorldSetting:
    setting = WorldSetting(
        kind="location",
        name="旧盐仓",
        summary="靠海的老盐仓与夜间货路。",
        public_facts=["白天有盐工进出"] if public_facts is None else public_facts,
        hidden_facts=["夜间仍有货车停靠"] if hidden_facts is None else hidden_facts,
        created_turn=0,
    )
    with stores.world_setting as store:
        store.save(setting)
    return setting


def seed_template(
    stores,
    *,
    setting: WorldSetting | None = None,
    actors=None,
    source_setting_ids=None,
    source_setting_fact_ids=None,
    source_fact_texts=None,
    pinned_fact_indices=None,
    activation_hint="玩家调查夜间异动时启用。",
    **composition_changes,
) -> PreparedEvent:
    template = PreparedEvent(
        event=make_composition(**composition_changes),
        actors=list(actors or []),
        source_setting_ids=(
            list(source_setting_ids)
            if source_setting_ids is not None
            else ([setting.setting_id] if setting is not None else [])
        ),
        source_setting_fact_ids=list(source_setting_fact_ids or []),
        source_fact_texts=source_fact_texts or {},
        pinned_fact_indices=list(pinned_fact_indices or []),
        activation_hint=activation_hint,
    )
    with stores.prepared_event as store:
        store.save(template)
    return template


def run_executor(stores, gateway, *, turn_index=2, world_clock=None):
    current_state = make_current_state()
    if world_clock is not None:
        current_state.world_clock = world_clock
    executor = DirectorConfirmationExecutor(
        gateway=gateway,
        stores=stores,
        core_memory=CoreMemory(items=[]),
        current_state=current_state,
        user_input="去旧盐仓附近看看。",
        scene_facts={"scene_focus": "主角靠近旧盐仓。", "facts": []},
        recent_summaries=[],
        selection_summaries=[],
        turn_index=turn_index,
        trace_id="confirmation-director",
    )
    decision, executions = executor.run()
    return executor, decision, executions


def available_skill_names(gateway) -> set[str]:
    payload = json.loads(gateway.input_data[0]["available_skills_json"])
    return {skill["name"] for skill in payload}


def observation_resources(gateway) -> dict:
    observation = json.loads(gateway.input_data[0]["director_observation_json"])
    return observation["resources"]


def test_old_database_and_snapshot_without_prepared_table_are_optional(tmp_path):
    paths = CampaignPaths.from_data_dir(tmp_path / "save")
    assert ensure_campaign_database(paths) == "created"

    # Simulate a save/snapshot produced before the prepared Event table existed.
    with closing(sqlite3.connect(paths.campaign_db)) as conn, conn:
        conn.execute("DROP TABLE prepared_events")
        conn.execute("DELETE FROM schema_versions WHERE component='prepared_event'")

    validate_campaign_database(paths.campaign_db)
    assert ensure_campaign_database(paths) == "validated"
    with CampaignUnitOfWork(paths) as stores:
        assert stores.prepared_event.list_available() == []

    with closing(sqlite3.connect(paths.campaign_db)) as conn:
        assert conn.execute(
            "SELECT version FROM schema_versions WHERE component='prepared_event'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='prepared_events'"
        ).fetchone() is not None

    with closing(sqlite3.connect(paths.campaign_db)) as conn, conn:
        conn.execute(
            "UPDATE schema_versions SET version=999 WHERE component='prepared_event'"
        )
    with pytest.raises(RuntimeError, match="prepared_event"):
        validate_campaign_database(paths.campaign_db)

    with closing(sqlite3.connect(paths.campaign_db)) as conn, conn:
        conn.execute("DROP TABLE prepared_events")
        conn.execute("UPDATE schema_versions SET version=1 WHERE component='prepared_event'")
    with pytest.raises(RuntimeError, match="prepared_event table and schema version disagree"):
        validate_campaign_database(paths.campaign_db)


@pytest.mark.parametrize("damage", ["invalid_json", "wrong_id"])
def test_prepared_event_is_validated_when_read(tmp_path, damage):
    paths = CampaignPaths.from_data_dir(tmp_path / "save")
    with CampaignUnitOfWork(paths) as stores:
        template = seed_template(stores)
    template_id = template.template_id
    with closing(sqlite3.connect(paths.campaign_db)) as conn, conn:
        if damage == "invalid_json":
            conn.execute("UPDATE prepared_events SET template_json='{}'")
        else:
            template_id = "wrong-id"
            conn.execute("UPDATE prepared_events SET template_id=?", (template_id,))
    ensure_campaign_database(paths)
    with CampaignUnitOfWork(paths) as stores:
        with pytest.raises((ValueError, RuntimeError)):
            stores.prepared_event.get_by_id(template_id)


@pytest.mark.parametrize("turn_index", [0, 1])
def test_prepared_pool_only_registers_activate_from_turn_one(tmp_path, turn_index):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    setting = seed_setting(stores)
    template = seed_template(
        stores,
        setting=setting,
        source_setting_fact_ids=["fact_1"],
    )
    gateway = ScriptedDirectorGateway(
        decision={"reasoning": "本轮无需导演介入。", "requests": []},
    )

    _, decision, executions = run_executor(
        stores, gateway, turn_index=turn_index,
    )

    names = available_skill_names(gateway)
    assert executions.executions == []
    if turn_index >= 1:
        assert "activate_prepared_event" in names
        assert "create_event" not in names
        [candidate] = observation_resources(gateway)["prepared_events"]
        assert candidate["template_id"] == template.template_id
        assert candidate["title"] == "夜盐仓"
        assert candidate["activation_hint"] == "玩家调查夜间异动时启用。"
    else:
        assert "activate_prepared_event" not in names
        assert "create_event" in names


def test_confirmed_activation_restores_template_and_same_deadline_on_undo_redo(campaign_runtime, monkeypatch):
    runtime, pending = _prepare_persistence_test(monkeypatch)
    with runtime.uow(write=True) as stores:
        template = seed_template(stores)
    gateway = ScriptedDirectorGateway(decision={
        "reasoning": "本轮玩家靠近事件现场。",
        "requests": [{
            "request_id": "activate", "skill": "activate_prepared_event",
            "arguments": {"template_id": template.template_id},
            "guidance": "现在启用备用事件。",
        }],
    })
    monkeypatch.setattr(type(runtime.services), "gateway", lambda *args, **kwargs: gateway)
    computed_wave = confirmation_graph.stream_confirmation_graph

    def wave_with_director(graph, state):
        yield from computed_wave(graph, state)
        if graph is confirmation_graph.build_confirmation_director_graph():
            yield from confirmation_graph.merge_confirmation_node_update(
                state, confirmation_graph.director_agent_confirm_node(state),
            )

    monkeypatch.setattr(confirmation_graph, "stream_confirmation_graph", wave_with_director)
    list(confirmation_graph.confirm_stream(pending.turn_id))
    with runtime.uow() as stores:
        event, = stores.director_event.list_active()
        assert not stores.prepared_event.list_available()

    runtime.undo()
    with runtime.uow() as stores:
        assert not stores.director_event.list_active()
        assert stores.prepared_event.list_available()[0].template_id == template.template_id

    runtime.redo()
    with runtime.uow() as stores:
        restored, = stores.director_event.list_active()
        assert (restored.event_id, restored.deadline_clock) == (event.event_id, event.deadline_clock)
        assert not stores.prepared_event.list_available()


def test_activation_consumes_template_and_creates_hidden_event(tmp_path):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    source_fact = "白天有盐工进出"
    other_fact = "仓门每天黄昏上锁"
    setting = seed_setting(stores, public_facts=[source_fact, other_fact])
    draft = make_director_npc()
    with stores.director_npc as store:
        store.save(draft)
    promoted = NPCProfile(
        name=draft.name,
        role="新职务",
        source_director_npc_id=draft.draft_id,
    )
    with stores.npc_profile as store:
        store.upsert(promoted)
    template = seed_template(
        stores,
        setting=setting,
        actors=[
            DirectorActorRef(
                name=draft.name,
                ref=DirectorResourceRef(
                    kind="npc",
                    resource_id=draft.draft_id,
                ),
            )
        ],
        source_setting_fact_ids=["fact_1"],
        source_fact_texts={"fact_1": source_fact},
    )
    with stores.world_setting as store:
        store.update(setting.model_copy(update={"public_facts": [other_fact, source_fact]}))
    clock = WorldClock(day=2, phase="清晨")
    gateway = ScriptedDirectorGateway(decision={
        "reasoning": "备用事件的触发时机已经出现。",
        "requests": [{
            "request_id": "activate_1",
            "skill": "activate_prepared_event",
            "arguments": {"template_id": template.template_id},
            "guidance": "主角靠近旧盐仓时启用该备用事件。",
        }],
    })

    _, decision, executions = run_executor(
        stores, gateway, turn_index=2, world_clock=clock,
    )

    output = executions.executions[0].output
    assert output["template_id"] == template.template_id
    with stores.director_event as store:
        event = store.get_by_id(output["event_id"])
    assert event is not None
    assert event.stage == "hidden"
    assert event.deadline_clock == clock.advance_phase(3)
    assert event.title == "夜盐仓"
    assert event.source_setting_ids == [setting.setting_id]
    assert event.source_setting_fact_ids == ["fact_2"]
    [actor] = event.actors
    assert actor.ref is not None
    assert actor.ref.resource_id == promoted.npc_id
    assert actor.name == promoted.name

    with stores.prepared_event as store:
        saved = store.get_by_id(template.template_id)
        assert store.list_available() == []
    assert saved is not None
    assert saved.used_turn == 2
    assert saved.used_event_id == event.event_id
    assert saved.source_fact_texts == {"fact_2": source_fact}
    assert "create_event" not in available_skill_names(gateway)


@pytest.mark.parametrize("case", ["empty", "exhausted", "missing_setting", "replaced_fact"])
def test_pool_exhaustion_or_invalid_templates_fall_back_to_create_event(
    tmp_path, case,
):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    setting = seed_setting(stores)
    if case == "exhausted":
        template = seed_template(
            stores, setting=setting, source_setting_fact_ids=["fact_1"],
        )
        with stores.prepared_event as store:
            store.save(template.mark_used(
                turn_index=1, event_id="director_event_used",
            ))
    elif case == "missing_setting":
        seed_template(
            stores,
            source_setting_ids=["setting_missing"],
            source_setting_fact_ids=["fact_1"],
        )
    elif case == "replaced_fact":
        seed_template(
            stores, setting=setting, source_setting_fact_ids=["fact_1"],
            source_fact_texts={"fact_1": setting.public_facts[0]},
        )
        with stores.world_setting as store:
            store.update(setting.model_copy(update={"public_facts": ["盐工久未到访"]}))
    gateway = ScriptedDirectorGateway(
        decision={"reasoning": "本轮无需导演介入。", "requests": []},
    )

    executor, _, _ = run_executor(stores, gateway, turn_index=2)

    names = available_skill_names(gateway)
    assert "create_event" in names
    assert "activate_prepared_event" not in names
    if case in {"missing_setting", "replaced_fact"}:
        assert any(
            warning.code == "prepared_event_unavailable"
            for warning in executor.last_warnings
        )
        assert observation_resources(gateway)["prepared_events"] == []


def test_prepared_event_stays_dormant_and_does_not_consume_setting_facts(tmp_path):
    from app.domain.director_event.selector import event_eligible_setting_ids
    from app.domain.director_event.workflows import resolve_expired_hidden_events

    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    setting = seed_setting(
        stores,
        public_facts=["白天有盐工进出"],
        hidden_facts=[],
    )
    template = seed_template(
        stores,
        setting=setting,
        source_setting_fact_ids=["fact_1"],
    )

    assert event_eligible_setting_ids(
        [setting], stores.director_event.list_all(),
    ) == {setting.setting_id}
    active_event = template.to_event(turn_index=1, current_clock=WorldClock())
    assert event_eligible_setting_ids([setting], [active_event]) == set()
    assert resolve_expired_hidden_events(
        current_clock=WorldClock(day=9, phase="深夜"),
        turn_index=9,
        store=stores.director_event,
    ) == []
    with stores.prepared_event as store:
        assert [item.template_id for item in store.list_available()] == [
            template.template_id
        ]


def test_activation_event_and_template_state_commit_in_one_transaction(
    tmp_path, monkeypatch,
):
    from app.runtime.director_mutation import (
        DirectorPendingMutationPlan,
        apply_director_mutations,
    )

    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    setting = seed_setting(stores)
    template = seed_template(
        stores,
        setting=setting,
        source_setting_fact_ids=["fact_1"],
    )
    event = template.to_event(
        turn_index=2,
        current_clock=WorldClock(day=2, phase="清晨"),
    )
    used = template.mark_used(turn_index=2, event_id=event.event_id)
    plan = DirectorPendingMutationPlan(
        events=[event],
        prepared_event_updates=[used],
    )

    original_save = PreparedEventStore.save

    def fail_after_save(self, saved):
        original_save(self, saved)
        raise RuntimeError("injected prepared Event write failure")

    monkeypatch.setattr(PreparedEventStore, "save", fail_after_save)
    with pytest.raises(RuntimeError, match="injected prepared Event write failure"):
        with stores.transaction():
            apply_director_mutations(plan, stores)

    with stores.director_event as store:
        assert store.get_by_id(event.event_id) is None
    with stores.prepared_event as store:
        saved = store.get_by_id(template.template_id)
        assert saved is not None and saved.is_available()

    monkeypatch.setattr(PreparedEventStore, "save", original_save)
    with stores.transaction():
        apply_director_mutations(plan, stores)

    with stores.director_event as store:
        assert store.get_by_id(event.event_id) is not None
    with stores.prepared_event as store:
        saved = store.get_by_id(template.template_id)
    assert saved is not None
    assert saved.used_event_id == event.event_id
    assert saved.used_turn == 2


def test_activation_clamps_legacy_initial_facts_and_keeps_old_templates_readable(tmp_path):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    facts = [f"旧事实{i}。" for i in range(MAX_ACTIVE_EVENT_FACTS + 2)]
    template = seed_template(stores, current_situation=facts)
    legacy_payload = template.model_dump(mode="json")
    legacy_payload.pop("pinned_fact_indices")
    legacy = PreparedEvent.model_validate(legacy_payload)
    assert legacy.pinned_fact_indices == []

    event = legacy.to_event(turn_index=2, current_clock=WorldClock())

    assert [fact.fact for fact in event.current_situation] == facts
    assert sum(fact.active for fact in event.current_situation) == MAX_ACTIVE_EVENT_FACTS


def test_prepared_event_carries_pinned_fact_indices_through_activation(tmp_path):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    template = seed_template(
        stores,
        current_situation=["旧盐仓仍有人出入。", "账目仍不完整。", "货车夜里停靠。"],
        pinned_fact_indices=[2, 0],
    )
    reloaded = PreparedEvent.model_validate_json(template.model_dump_json())
    assert reloaded.pinned_fact_indices == [0, 2]

    event = reloaded.to_event(turn_index=2, current_clock=WorldClock())

    assert [fact.pinned for fact in event.current_situation] == [True, False, True]
