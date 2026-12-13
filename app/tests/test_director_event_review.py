import json
import pytest
from pydantic import ValidationError

from app.core.llm import MockLLM
from app.core.llm.errors import LLMOutputValidationError
from app.domain.core_memory import CoreMemory
from app.domain.current_state import ParticipantState, WorldClock
from app.domain.director.confirmation import DirectorConfirmationExecutor
from app.domain.director.log import assemble_director_log_entry, summarize_decision
from app.domain.director.schemas import DirectorResourceRef
from app.domain.director_event.schemas import MAX_ACTIVE_EVENT_FACTS, DirectorActorRef, DirectorEventFact
from app.domain.director_event.updater import DirectorEventFactUpdate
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
        scene_facts={"scene_focus": "接应渡船被烧毁。", "facts": [{"fact": "玩家烧毁了渡船。"}]},
        recent_summaries=[], selection_summaries=[], turn_index=3,
        trace_id="event-maintenance", scene_text="玩家烧毁了接应用的渡船。",
    )


def _decision(event_id, tasks):
    return {"reasoning": "记录本轮事件变化。", "requests": [{
        "request_id": "maintain", "skill": "maintain_event",
        "arguments": {"event_id": event_id, "tasks": tasks,
                      "fact_changes": "接应渡船已被玩家烧毁。" if "update_situation" in tasks else ""},
        "guidance": "渡船已烧毁，记录这一事实并使可用渡船的旧事实失效。",
    }] if tasks else []}


@pytest.mark.parametrize("stage_before,tasks,stage", [
    ("active", ["update_situation"], "active"),
    ("active", ["update_situation", "resolve"], "resolved"),
    ("active", ["resolve"], "resolved"),
    ("staged", ["resolve"], "resolved"),
    ("staged", [], "staged"),
])
def test_confirmation_maintains_event_facts_and_stage(tmp_path, monkeypatch, stage_before, tasks, stage):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    ship = DirectorEventFact(fact="接应方有可用渡船。")
    goal = DirectorEventFact(fact="逃亡者持有账册。")
    old = DirectorEventFact(fact="旧接头点可用。", active=False)
    event = make_event(title="接应逃亡者", stage=stage_before)
    event.current_situation = [ship, goal, old]
    stores.director_event.save(event)
    event = stores.director_event.get_by_id(event.event_id)
    assert event is not None
    mock = MockLLM()
    responses = [json.dumps(_decision(event.event_id, tasks), ensure_ascii=False)]
    if "update_situation" in tasks:
        responses.append(json.dumps({"reason": "渡船已毁。", "add_facts": ["不应保存的失败尝试。"],
                                     "invalidate_fact_ids": ["unknown"]}, ensure_ascii=False))
        responses.append(json.dumps({"reason": "正文确认玩家烧毁接应渡船，原有可用渡船事实不再成立。",
                                     "add_facts": ["玩家已经烧毁接应渡船。"],
                                     "invalidate_fact_ids": [ship.fact_id]}, ensure_ascii=False))
    mock.set_responses(responses)
    gateway = mock.build_gateway()
    calls = []
    run = gateway.run
    def record(**kwargs):
        calls.append(kwargs)
        return run(**kwargs)
    monkeypatch.setattr(gateway, "run", record)
    decision, executions = _executor(stores, gateway).run()
    assert len(decision.requests) == bool(tasks)
    saved = stores.director_event.get_by_id(event.event_id)
    assert saved is not None
    assert saved.stage == stage
    assert saved.conflict_core == event.conflict_core
    assert saved.active_obstacles == event.active_obstacles
    assert [f.fact_id for f in saved.current_situation[:3]] == [ship.fact_id, goal.fact_id, old.fact_id]
    assert [f.fact for f in saved.current_situation[:3]] == [ship.fact, goal.fact, old.fact]
    assert [f.active for f in saved.current_situation[:3]] == ["update_situation" not in tasks, True, False]
    assert [c["task"] for c in calls] == ["director_agent_decide_confirmation"] + (
        ["director_event_update"] if "update_situation" in tasks else [])
    if "update_situation" in tasks:
        assert saved.current_situation[-1].fact == "玩家已经烧毁接应渡船。"
        assert saved.current_situation[-1].active
        assert all(f.fact != "不应保存的失败尝试。" for f in saved.current_situation)
        reloaded = stores.director_event.get_by_id(event.event_id)
        assert reloaded is not None and reloaded.current_situation == saved.current_situation
        supplied = calls[-1]["input_data"]
        assert next(iter(calls[-1]["output_schema"].model_json_schema()["properties"])) == "reason"
        assert supplied["fact_changes"] == "接应渡船已被玩家烧毁。"
        assert "director_guidance" not in supplied
        assert supplied["scene_text"] == "玩家烧毁了接应用的渡船。"
        assert "旧接头点可用" not in supplied["event_json"]
    if tasks:
        assert executions.executions[0].output["stage_before"] == stage_before
    if "resolve" in tasks:
        assert saved.resolved_reason == decision.requests[0].guidance
        assert saved.resolved_turn == 3 and saved.final_world_impact is None


def test_maintenance_schema_binds_tasks_to_each_unresolved_event(tmp_path):
    from app.domain.director.skill_specs import maintain_event_arguments
    staged = make_event(title="潜伏", stage="staged")
    active = make_event(title="介入", stage="active")
    model = maintain_event_arguments([staged, active])
    schema = model.model_json_schema()
    branches = [schema["$defs"][item["$ref"].split("/")[-1]] for item in schema["anyOf"]]
    def task_options(branch):
        items = branch["properties"]["tasks"]["items"]
        return items["enum"] if "enum" in items else [items["const"]]

    options = {b["properties"]["event_id"]["const"]: task_options(b)
               for b in branches}
    assert options == {staged.event_id: ["resolve"],
                       active.event_id: ["update_situation", "resolve"]}
    assert all(list(b["properties"]) == ["event_id", "tasks", "fact_changes"] for b in branches)
    for event_id, task in [
        (staged.event_id, "update_situation"), (staged.event_id, "engage"),
        (active.event_id, "staged"), ("unknown", "resolve"),
    ]:
        with pytest.raises(ValidationError):
            model.model_validate({"event_id": event_id, "tasks": [task], "fact_changes": ""})
    model.model_validate({"event_id": staged.event_id, "tasks": ["resolve"],
                          "fact_changes": ""})
    model.model_validate({"event_id": active.event_id, "tasks": ["update_situation"],
                          "fact_changes": "渡船已烧毁。"})
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    stores.director_event.save(staged)
    stores.director_event.save(active)
    decision = _decision(staged.event_id, ["resolve"])
    decision["requests"].append({"request_id": "resolve", "skill": "maintain_event",
        "arguments": {"event_id": active.event_id, "tasks": ["resolve"], "fact_changes": ""},
        "guidance": "事件目标已经实现。"})
    gateway = ScriptedDirectorGateway(decision=decision)
    _executor(stores, gateway).run()
    staged_saved = stores.director_event.get_by_id(staged.event_id)
    active_saved = stores.director_event.get_by_id(active.event_id)
    assert staged_saved is not None and staged_saved.stage == "resolved"
    assert active_saved is not None and active_saved.stage == "resolved"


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
    tasks = ["update_situation", "resolve"] if resolve else ["update_situation"]
    decision = _decision(event.event_id, tasks)
    update = {"reason": "接应有了新进展。", "add_facts": ["渡船已烧毁。"], "invalidate_fact_ids": []}
    mock = MockLLM()
    mock.set_responses([json.dumps(payload, ensure_ascii=False) for payload in (
        decision,
        {**update, "add_facts": ["错误尝试。"], "add_actor_npc_ids": [npc.npc_id if resolve else absent.npc_id]},
        {**update, "add_actor_npc_ids": [] if resolve else [npc.npc_id, npc.npc_id]},
    )])
    gateway = mock.build_gateway()
    run = gateway.run
    def capture(**kwargs):
        if kwargs["task"] == "director_event_update":
            candidates = json.loads(kwargs["input_data"]["actor_candidates_json"])
            assert candidates == ([] if resolve else [
                {"npc_id": npc.npc_id, "name": npc.name, "role": npc.role},
            ])
        return run(**kwargs)
    monkeypatch.setattr(gateway, "run", capture)
    result, executions = _executor(
        stores, gateway, participants=(promoted.name, "莉娅娜", inactive.name),
    ).run()
    saved = stores.director_event.get_by_id(event.event_id)
    assert saved is not None
    assert saved.stage == ("resolved" if resolve else "active")
    assert [actor.name for actor in saved.actors] == ([promoted.name] if resolve else [promoted.name, npc.name])
    assert saved.current_situation[-1].fact == "渡船已烧毁。"
    assert all(fact.fact != "错误尝试。" for fact in saved.current_situation)
    suffix = "更新现状、了结" if resolve else "更新现状"
    assert summarize_decision(result, stores) == f"维护事件「接应」（{suffix}）"
    entry = assemble_director_log_entry(
        turn_index=3, phase="confirmation", decision=result, executions=executions, stores=stores,
    )
    if not resolve:
        suffix += f"、绑定演员：{npc.name}"
    assert entry["measures"] == f"维护事件「接应」（{suffix}）"


def test_failed_maintenance_preserves_the_event(tmp_path):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    event = make_event(title="接应", stage="active")
    stores.director_event.save(event)
    event = stores.director_event.get_by_id(event.event_id)
    assert event is not None
    decision = _decision(event.event_id, ["update_situation"])

    class Gateway(ScriptedDirectorGateway):
        def run(self, **kwargs):
            if kwargs["task"] == "director_event_update":
                raise LLMOutputValidationError("invalid fact update")
            kwargs["on_attempt_start"](1)
            return super().run(**kwargs)

    executor = _executor(stores, Gateway(decision=decision))
    result, executions = executor.run()
    assert not result.requests and not executions.executions
    assert stores.director_event.get_by_id(event.event_id) == event
    assert executor.last_warnings[-1].code == "director_request_execution_failed"


@pytest.mark.parametrize("additions", [["重复"] * 4, ["字" * 81]])
def test_fact_update_limits_model_additions(additions):
    with pytest.raises(ValidationError, match="add_facts"):
        DirectorEventFactUpdate(reason="补充事实。", add_facts=additions, invalidate_fact_ids=[])


@pytest.mark.parametrize("initial_count", [MAX_ACTIVE_EVENT_FACTS, 31])
def test_fact_maintenance_retries_before_fifo_and_preserves_pinned_facts(tmp_path, initial_count):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    event = make_event(stage="active")
    pinned = DirectorEventFact(fact="始终有效的通行约定。", pinned=True)
    ordinary = [DirectorEventFact(fact=f"阶段记录 {index}") for index in range(initial_count - 1)]
    event.current_situation = [pinned, *ordinary]
    stores.director_event.save(event)
    invalidated = ordinary[:1 if initial_count == MAX_ACTIVE_EVENT_FACTS else 2]
    mock = MockLLM()
    mock.set_responses([json.dumps(payload, ensure_ascii=False) for payload in (
        _decision(event.event_id, ["update_situation"]),
        {"reason": "记录。", "add_facts": ["不应入库。"], "invalidate_fact_ids": []},
        {"reason": "已覆盖。", "add_facts": ["最新进展。"], "invalidate_fact_ids": [f.fact_id for f in invalidated]},
    )])
    _, executions = _executor(stores, mock.build_gateway()).run()
    assert len(executions.executions) == 1
    saved = stores.director_event.get_by_id(event.event_id)
    assert saved is not None
    assert [fact.fact_id for fact in saved.current_situation[:-1]] == [pinned.fact_id, *(f.fact_id for f in ordinary)]
    assert [fact.fact for fact in saved.current_situation if fact.active] == [
        pinned.fact, *(fact.fact for fact in ordinary[-8:]), "最新进展。",
    ]
    assert saved.semantic_view()["current_situation"][0]["pinned"] is True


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
