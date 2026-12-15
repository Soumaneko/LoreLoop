import json
import sqlite3
from contextlib import closing

import pytest

from app.domain.core_memory import CoreMemory
from app.domain.current_state import WorldClock
from app.domain.director.confirmation import DirectorConfirmationExecutor
from app.domain.director_event.prepared import AuthoredEventComposition
from app.domain.director_event.prepared import PreparedEvent
from app.domain.director_event.prepared_store import PreparedEventStore
from app.domain.director_event.schemas import (
    MAX_ACTIVE_EVENT_FACTS,
)
from app.domain.world_setting import WorldSetting
from app.runtime.campaign_migration import (
    ensure_campaign_database,
    validate_campaign_database,
)
from app.runtime.paths import CampaignPaths
from app.runtime.uow import CampaignUnitOfWork
from app.tests.factories.director import (
    ScriptedDirectorGateway,
    make_current_state,
)


def make_composition(**changes) -> AuthoredEventComposition:
    values = {
        "subject": "旧盐仓",
        "current_situation": ["旧盐仓夜里仍有人出入。"],
        "conflict_core": "走私网络试图继续控制港口夜路。",
        "location": "旧盐仓后门",
        "active_obstacles": ["海雾阻挡视线", "走私者正在销毁账目"],
        "stakes_and_resolution": {
            "resolution_criteria": "货物离港或被扣下",
            "player_rewards": "取得货运账目",
            "failure_or_ignore_impact": "港口夜间秩序恶化。",
        },
        "title": "夜盐仓",
        "duration_phases": 3,
    }
    values.update(changes)
    return AuthoredEventComposition(**values)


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


def test_legacy_prepared_template_can_still_activate(tmp_path):
    from app.tests.test_custom_opening_preset import _legacy_event

    paths = CampaignPaths.from_data_dir(tmp_path / "save")
    with CampaignUnitOfWork(paths) as stores:
        template = seed_template(stores)
    row = template.model_dump(mode="json")
    row["event"] = {k: v for k, v in _legacy_event().items()
                    if k not in {"key", "status", "opening_hook_ids", "actors"}}
    with closing(sqlite3.connect(paths.campaign_db)) as conn, conn:
        conn.execute("UPDATE prepared_events SET template_json=?", (json.dumps(row),))
    with CampaignUnitOfWork(paths) as stores:
        restored, = stores.prepared_event.list_available()
    event = restored.to_event(turn_index=2, current_clock=WorldClock(day=2, phase="黄昏"))
    assert event.location == "东门"
    assert event.conflict_core == "绕开盘查"
    assert event.stakes_and_resolution.failure_or_ignore_impact == "吴行于夜间出城。"


def test_prepared_events_follow_author_order_before_planning(tmp_path):
    from types import SimpleNamespace
    from app.domain.director.log import assemble_director_log_entry
    from app.domain.scene_writer import SceneWriterResult
    from app.graph.confirmation_graph import build_confirmation_director_graph
    from app.tests.factories.director import make_review_node_state

    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    setting = seed_setting(stores)
    from app.domain.director_event.selector import hidden_fact_id

    first = seed_template(stores, setting=setting,
                          source_setting_fact_ids=[hidden_fact_id(setting.hidden_facts[0])])
    # Equal timestamps and reverse ID order exercise preset insertion order.
    second = first.model_copy(update={
        "template_id": "aaa", "event": make_composition(title="第二条"),
        "source_setting_fact_ids": [],
    })
    stores.prepared_event.save(second)
    gateway = ScriptedDirectorGateway(decision={"reasoning": "无需干预。", "requests": []})
    for turn, template in [(1, first), (4, second)]:
        if turn == 1:
            graph_gateway = ScriptedDirectorGateway()
            state = make_review_node_state(stores, graph_gateway, turn_index=turn)
            state["pipeline_input"].scene_result = SceneWriterResult(scene_text="来到盐仓。")
            state.update(pending=SimpleNamespace(director_stage=None), effective_scene_text="来到盐仓。")
            result = build_confirmation_director_graph().invoke(state)
            assert not result.get("node_errors")
            assert graph_gateway.tasks == ["director_setting_replenish"]
            assert stores.world_setting.count() == 2
            decision, executions = result["director_decision"], result["director_executions"]
        else:
            _, decision, executions = run_executor(stores, gateway, turn_index=turn)
        assert not gateway.tasks and not decision.requests
        execution, = executions.executions
        event = stores.director_event.get_by_id(execution.output["event_id"])
        assert event.stage == "staged" and event.title == template.event.title
        assert event.stakes_and_resolution == template.event.stakes_and_resolution
        used = stores.prepared_event.get_by_id(template.template_id)
        assert (used.used_turn, used.used_event_id) == (turn, event.event_id)
        entry = assemble_director_log_entry(turn_index=turn, phase="confirmation",
                                            decision=decision, stores=stores, executions=executions)
        stores.director_log.save_entries([entry])
        assert event.title in stores.director_log.recent()[0]["measures"]
        if turn == 1:
            stores.director_event.resolve_event(event.event_id, turn_index=2,
                                               resolved_reason="结束", final_world_impact=None)
            cooldown = ScriptedDirectorGateway(decision=gateway.decision)
            run_executor(stores, cooldown, turn_index=3)
            assert cooldown.tasks == ["director_agent_decide_confirmation"]
            assert [t.template_id for t in stores.prepared_event.list_available()] == ["aaa"]
    assert not stores.prepared_event.list_available()


def test_prepared_event_stays_dormant_and_does_not_consume_setting_facts(tmp_path):
    from app.domain.director_event.selector import event_eligible_setting_ids, hidden_fact_id
    from app.domain.director_event.workflows import resolve_expired_staged_events

    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    setting = seed_setting(
        stores,
        public_facts=["白天有盐工进出"],
        hidden_facts=["夜间仍有货车停靠"],
    )
    template = seed_template(
        stores,
        setting=setting,
        source_setting_fact_ids=["fact_1"],
    )

    template.source_setting_fact_ids = [hidden_fact_id(setting.hidden_facts[0])]
    assert event_eligible_setting_ids(
        [setting], stores.director_event.list_all(),
    ) == {setting.setting_id}
    active_event = template.to_event(turn_index=1, current_clock=WorldClock())
    assert event_eligible_setting_ids([setting], [active_event]) == set()
    assert resolve_expired_staged_events(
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
