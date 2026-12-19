import json
import pytest
from pydantic import ValidationError

from app.core.llm import MockLLM
from app.core.llm.errors import LLMOutputValidationError
from app.domain.core_memory import CoreMemory
from app.domain.current_state import ParticipantState
from app.domain.director.confirmation import DirectorConfirmationExecutor
from app.domain.director.log import assemble_director_log_entry
from app.domain.director.schemas import DirectorResourceRef
from app.domain.director_event.schemas import MAX_ACTIVE_EVENT_FACTS, DirectorActorRef, DirectorEventFact
from app.domain.director_event.updater import DirectorEventFactUpdate, FactUpdateItem
from app.domain.npc_profile.schemas import NPCProfile
from app.graph import confirmation_nodes
from app.runtime.paths import CampaignPaths
from app.runtime.uow import CampaignUnitOfWork
from app.tests.factories.director import (
    ScriptedDirectorGateway, make_current_state, make_event, make_review_node_state,
)


def _executor(stores, gateway, *, participants=()):
    state = make_current_state()
    state.scene.participants.extend(ParticipantState(name=name) for name in participants)
    return DirectorConfirmationExecutor(
        gateway=gateway, stores=stores, core_memory=CoreMemory(items=[]),
        current_state=state, user_input="烧毁渡船。",
        recent_summaries=[], selection_summaries=[], turn_index=3,
        trace_id="event-maintenance", scene_text="玩家烧毁了接应用的渡船。",
    )


def _noop_decision():
    return {"reasoning": "本轮无需新增人物。", "requests": []}


@pytest.mark.parametrize("stage_before,update_payload,stage_after,expect_updated", [
    (
        "active",
        lambda ship_id: {
            "reason": "正文确认玩家烧毁接应渡船，原有可用渡船事实被替换。",
            "resolve": False,
            "fact_updates": [{"replace_fact_ids": [ship_id], "fact": "玩家已经烧毁接应渡船。"}],
            "invalidate_fact_ids": [],
        },
        "active",
        True,
    ),
    (
        "active",
        lambda ship_id: {
            "reason": "接应渡船已烧毁，逃亡通道断绝，冲突就此收束。",
            "resolve": True,
            "fact_updates": [{"replace_fact_ids": [ship_id], "fact": "玩家已经烧毁接应渡船。"}],
            "invalidate_fact_ids": [],
        },
        "resolved",
        True,
    ),
    (
        "active",
        lambda _ship_id: {
            "reason": "接应计划彻底破产，冲突就此收束。",
            "resolve": True,
            "fact_updates": [],
            "invalidate_fact_ids": [],
        },
        "resolved",
        True,
    ),
    (
        "active",
        lambda _ship_id: {
            "reason": "本轮局势照旧。",
            "resolve": False,
            "fact_updates": [],
            "invalidate_fact_ids": [],
        },
        "active",
        False,
    ),
    (
        "staged",
        lambda _ship_id: {
            "reason": "主角已乘船远离港口，彻底错过接应逃亡者。",
            "resolve": True,
        },
        "resolved",
        True,
    ),
    (
        "staged",
        lambda _ship_id: {
            "reason": "主角仍在码头附近，尚有自然切入机会。",
            "resolve": False,
        },
        "staged",
        False,
    ),
])
def test_confirmation_maintains_event_facts_and_stage(
    tmp_path, monkeypatch, stage_before, update_payload, stage_after, expect_updated,
):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    ship = DirectorEventFact(fact="接应方有可用渡船。")
    goal = DirectorEventFact(fact="逃亡者持有账册。")
    old = DirectorEventFact(fact="旧接头点可用。", active=False)
    event = make_event(title="接应逃亡者", stage=stage_before)
    event.current_situation = [ship, goal, old]
    stores.director_event.save(event)
    event = stores.director_event.get_by_id(event.event_id)
    assert event is not None

    payload = update_payload(ship.fact_id)
    has_fact_update = bool(payload.get("fact_updates"))
    mock = MockLLM()
    responses = []
    if stage_before == "active" and has_fact_update:
        # Inject one invalid fact_id attempt to verify validation + retry before applying
        responses.append(json.dumps({
            "reason": "渡船已毁。",
            "resolve": False,
            "fact_updates": [{"replace_fact_ids": ["unknown"], "fact": "不应保存的失败尝试。"}],
            "invalidate_fact_ids": [],
        }, ensure_ascii=False))
    responses.append(json.dumps(payload, ensure_ascii=False))
    responses.append(json.dumps(_noop_decision(), ensure_ascii=False))
    mock.set_responses(responses)

    gateway = mock.build_gateway()
    calls = []
    run = gateway.run

    def record(**kwargs):
        calls.append(kwargs)
        return run(**kwargs)

    monkeypatch.setattr(gateway, "run", record)
    decision, executions = _executor(stores, gateway).run()
    assert not decision.requests

    expected_task = (
        "director_event_update_staged" if stage_before == "staged" else "director_event_update"
    )
    assert [c["task"] for c in calls] == [expected_task, "director_agent_decide_confirmation"]

    maintenance_call = calls[0]
    supplied = maintenance_call["input_data"]
    assert "fact_changes" not in supplied
    assert "director_guidance" not in supplied
    assert supplied["scene_text"] == "玩家烧毁了接应用的渡船。"
    assert "旧接头点可用" not in supplied["event_json"]
    event_view = json.loads(supplied["event_json"])
    assert event_view["stage"] == stage_before
    assert event_view["location"] == event.location
    assert event_view["resolution_criteria"] == event.stakes_and_resolution.resolution_criteria

    schema_props = list(maintenance_call["output_schema"].model_json_schema()["properties"])
    assert schema_props[:2] == ["reason", "resolve"]
    if stage_before == "staged":
        assert schema_props == ["reason", "resolve"]
    else:
        assert "add_actor_npc_ids" not in schema_props
        assert supplied["actor_section"] == ""

    saved = stores.director_event.get_by_id(event.event_id)
    assert saved is not None
    assert saved.stage == stage_after
    assert saved.conflict_core == event.conflict_core
    assert saved.active_obstacles == event.active_obstacles
    assert [f.fact_id for f in saved.current_situation[:3]] == [ship.fact_id, goal.fact_id, old.fact_id]
    assert [f.fact for f in saved.current_situation[:3]] == [ship.fact, goal.fact, old.fact]
    assert [f.active for f in saved.current_situation[:3]] == [not has_fact_update, True, False]

    if not expect_updated:
        assert not executions.executions
        assert saved.updated_turn == event.updated_turn
    else:
        assert len(executions.executions) == 1
        assert executions.executions[0].output["stage_before"] == stage_before
        assert executions.executions[0].output["stage_after"] == stage_after
        assert saved.updated_turn == 3
    if has_fact_update:
        assert saved.current_situation[-1].fact == "玩家已经烧毁接应渡船。"
        assert saved.current_situation[-1].active
        assert all(f.fact != "不应保存的失败尝试。" for f in saved.current_situation)
        reloaded = stores.director_event.get_by_id(event.event_id)
        assert reloaded is not None and reloaded.current_situation == saved.current_situation
    if payload["resolve"]:
        assert saved.resolved_reason == payload["reason"]
        assert saved.resolved_turn == 3 and saved.final_world_impact is None


@pytest.mark.parametrize("resolve", [False, True])
def test_confirmation_binds_only_unbound_scene_actors_during_maintenance(tmp_path, monkeypatch, resolve):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    event = make_event(title="接应", stage="active")
    promoted = NPCProfile(name="加里克", source_director_npc_id="draft_garrick")
    npc = NPCProfile(name="莉娅娜·风痕", aliases=["莉娅娜"], role="接应者")
    absent = NPCProfile(name="老板娘法雷")
    inactive = NPCProfile(name="旧线人", active=False)
    for profile in (promoted, npc, absent, inactive):
        stores.npc_profile.upsert(profile)
    event.actors = [DirectorActorRef(
        name=promoted.name, ref=DirectorResourceRef(kind="npc", resource_id="draft_garrick"),
    )]
    stores.director_event.save(event)

    base_update = {
        "reason": "渡船已烧毁，接应就此结束。" if resolve else "接应有了新进展。",
        "resolve": resolve,
        "fact_updates": [{"replace_fact_ids": [], "fact": "渡船已烧毁。"}],
        "invalidate_fact_ids": [],
    }
    mock = MockLLM()
    if resolve:
        # Even if model emits add_actor_npc_ids when resolving, it must be ignored without retry
        responses = [
            {**base_update, "add_actor_npc_ids": [npc.npc_id]},
            _noop_decision(),
        ]
    else:
        responses = [
            {**base_update, "fact_updates": [{"replace_fact_ids": [], "fact": "错误尝试。"}],
             "add_actor_npc_ids": [absent.npc_id]},
            {**base_update, "add_actor_npc_ids": [npc.npc_id, npc.npc_id]},
            _noop_decision(),
        ]
    mock.set_responses([json.dumps(payload, ensure_ascii=False) for payload in responses])
    gateway = mock.build_gateway()

    update_attempts = 0
    orig_generate = mock.provider.generate

    def count_generate(*args, **kwargs):
        nonlocal update_attempts
        update_attempts += 1
        return orig_generate(*args, **kwargs)

    monkeypatch.setattr(mock.provider, "generate", count_generate)

    run = gateway.run

    def capture(**kwargs):
        if kwargs["task"] == "director_event_update":
            assert npc.npc_id in kwargs["input_data"]["actor_section"]
            assert absent.npc_id not in kwargs["input_data"]["actor_section"]
            assert "add_actor_npc_ids" in kwargs["output_schema"].model_fields
        return run(**kwargs)

    monkeypatch.setattr(gateway, "run", capture)
    result, executions = _executor(
        stores, gateway, participants=(promoted.name, "莉娅娜", inactive.name),
    ).run()
    # resolve=True takes 1 maintenance call + 1 confirmation decision call (no actor retry)
    assert update_attempts == (2 if resolve else 3)

    saved = stores.director_event.get_by_id(event.event_id)
    assert saved is not None
    assert saved.stage == ("resolved" if resolve else "active")
    assert [actor.name for actor in saved.actors] == ([promoted.name] if resolve else [promoted.name, npc.name])
    assert saved.current_situation[-1].fact == "渡船已烧毁。"
    assert all(fact.fact != "错误尝试。" for fact in saved.current_situation)
    if resolve:
        assert saved.resolved_reason == base_update["reason"]

    entry = assemble_director_log_entry(
        turn_index=3, phase="confirmation", decision=result, executions=executions, stores=stores,
    )
    suffix = "更新现状、了结" if resolve else f"更新现状、绑定演员：{npc.name}"
    assert entry["measures"] == f"维护事件「接应」（{suffix}）"


def test_failed_maintenance_preserves_the_event(tmp_path):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    event = make_event(title="接应", stage="active")
    stores.director_event.save(event)
    event = stores.director_event.get_by_id(event.event_id)
    assert event is not None

    class Gateway(ScriptedDirectorGateway):
        def run(self, **kwargs):
            if kwargs["task"] == "director_event_update":
                raise LLMOutputValidationError("invalid fact update")
            kwargs["on_attempt_start"](1)
            return super().run(**kwargs)

    executor = _executor(stores, Gateway(decision=_noop_decision()))
    result, executions = executor.run()
    assert not result.requests and not executions.executions
    assert stores.director_event.get_by_id(event.event_id) == event
    assert executor.last_warnings[-1].code == "director_request_execution_failed"


@pytest.mark.parametrize("updates", [
    [FactUpdateItem(replace_fact_ids=[], fact="重复")] * 4,
    [{"replace_fact_ids": [], "fact": "字" * 81}],
])
def test_fact_update_limits_model_additions(updates):
    with pytest.raises(ValidationError, match="fact_updates"):
        DirectorEventFactUpdate(reason="补充事实。", fact_updates=updates, invalidate_fact_ids=[])


@pytest.mark.parametrize("initial_count", [MAX_ACTIVE_EVENT_FACTS, 31])
def test_fact_maintenance_applies_fifo_without_capacity_retry_and_preserves_pinned_facts(
    tmp_path, monkeypatch, initial_count,
):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    event = make_event(stage="active")
    pinned = DirectorEventFact(fact="始终有效的通行约定。", pinned=True)
    ordinary = [DirectorEventFact(fact=f"阶段记录 {index}") for index in range(initial_count - 1)]
    event.current_situation = [pinned, *ordinary]
    stores.director_event.save(event)

    mock = MockLLM()
    mock.set_responses([json.dumps(payload, ensure_ascii=False) for payload in (
        {
            "reason": "补充最新进展并更新通行约定，超限时由程序按 FIFO 淘汰最早的非长期记录。",
            "resolve": False,
            "fact_updates": [
                {"replace_fact_ids": [pinned.fact_id], "fact": "始终有效的通行约定（已更新）。"},
                {"replace_fact_ids": [], "fact": "最新进展。"},
            ],
            "invalidate_fact_ids": [],
        },
        _noop_decision(),
    )])
    generate_calls = 0
    orig_generate = mock.provider.generate

    def count_generate(*args, **kwargs):
        nonlocal generate_calls
        generate_calls += 1
        return orig_generate(*args, **kwargs)

    monkeypatch.setattr(mock.provider, "generate", count_generate)

    _, executions = _executor(stores, mock.build_gateway()).run()
    # Exactly 1 maintenance call (no capacity retry) + 1 confirmation decision call
    assert generate_calls == 2
    assert len(executions.executions) == 1
    saved = stores.director_event.get_by_id(event.event_id)
    assert saved is not None
    # Historical records keep original IDs
    assert [fact.fact_id for fact in saved.current_situation[:initial_count]] == [
        pinned.fact_id, *(f.fact_id for f in ordinary),
    ]
    assert not saved.current_situation[0].active
    active_facts = [fact for fact in saved.current_situation if fact.active]
    assert len(active_facts) == MAX_ACTIVE_EVENT_FACTS
    assert [fact.fact for fact in active_facts] == [
        *(fact.fact for fact in ordinary[-8:]),
        "始终有效的通行约定（已更新）。",
        "最新进展。",
    ]
    # Replacement of a pinned fact inherits pinned=True and survives FIFO
    replaced_pinned = next(f for f in active_facts if f.fact == "始终有效的通行约定（已更新）。")
    assert replaced_pinned.pinned is True
    assert next(f for f in active_facts if f.fact == "最新进展。").pinned is False


@pytest.mark.parametrize("stage", ["staged", "active"])
def test_no_fixed_review_before_deadline(tmp_path, stage):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    event = make_event(title="未到期", stage=stage)
    stores.director_event.save(event)
    event = stores.director_event.get_by_id(event.event_id)
    assert event is not None
    gateway = ScriptedDirectorGateway(decision={"reasoning": "无变化。", "requests": []})
    result = confirmation_nodes.director_event_expiry_node(make_review_node_state(stores, gateway))
    assert result["director_event_reviews"] == []
    assert gateway.tasks == []
    assert stores.director_event.get_by_id(event.event_id) == event
