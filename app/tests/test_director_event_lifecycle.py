import pytest
from copy import deepcopy

import json
from app.domain.core_memory import CoreMemory
from app.domain.director.confirmation import DirectorConfirmationExecutor
from app.runtime.paths import CampaignPaths
from app.runtime.uow import CampaignUnitOfWork
from app.tests.factories.director import ScriptedDirectorGateway
from app.tests.factories.director import make_current_state
from app.tests.factories.director import make_event_selection_output
from app.tests.factories.director import make_event
from app.domain.director_event.selector import hidden_fact_id, unused_hidden_facts
from app.domain.world_setting import WorldSetting


@pytest.mark.parametrize("with_additional", [False, True])
def test_planner_creates_event_with_new_actors(tmp_path, with_additional):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    setting = WorldSetting(
        kind="location",
        name="盐雾港",
        summary="依靠潮汐盐田与近海货运生存的港镇。",
        public_facts=["港民熟悉潮汐航道"],
        hidden_facts=["旧盐仓下有走私暗渠", "码头堤坝年久失修"],
        created_turn=1,
    )
    with stores.world_setting as store:
        store.save(setting)
    gateway = ScriptedDirectorGateway(
        event_plan={
            "event_mode": "contextual" if with_additional else "emergent",
            "setting_id": setting.setting_id,
            "selected_hidden_fact_id": hidden_fact_id(setting.hidden_facts[0]),
            "actors": [
                {"npc_id": None, "brief": "码头把头，世代守着货路。"},
                {"npc_id": None, "brief": "账房先生，暗中替世家管账。"},
            ],
            "direction": "以码头货运世家为核心演员班底。",
        },
        event_selection_output=make_event_selection_output([
            {"actor_key": "actor_1", "role_in_event": "控制码头货路"},
            {"actor_key": "actor_2", "role_in_event": "管理隐秘账目"},
        ]),
        npc_output={
            "creation_reason": "码头上的一等把式。",
            "identity": {
                "core_motivation": "守住码头的货路。",
                "hidden_secret": "当年沉船时他就在船上。",
                "role": "码头把头",
                "faction": "码头会",
            },
            "behavior": {
                "conflict_style": "先硬扛再周旋。",
                "social_style": "话少，办事利落。",
                "personality_trait": "认人不认账，帮过的伙计记一辈子",
            },
            "shell": {
                "known_abilities": [
                    {"name": "盘货", "description": "凭手感辨认船货成色"},
                    {"name": "相人", "description": "看一个人几眼就能判断靠不靠得住"},
                ],
                "appearance": "左臂有一道旧疤。",
                "name": "沈二爷",
            },
        },
    )

    expected_count = 3 if with_additional else 2
    additional_role = "老周，码头船工，负责接收账册并安排转运。"
    gateway.event_selection_output["additional_npcs"] = ([{
        "actor_key": "extra_1", "role_in_event": additional_role,
    }] if with_additional else [])
    names = iter(["沈二爷", "钱先生", "老周"])
    template = gateway.npc_output

    def npc_output(_):
        output = deepcopy(template)
        output["shell"]["name"] = next(names)
        return output

    gateway.npc_output = npc_output

    decision, executions = DirectorConfirmationExecutor(
        gateway=gateway,
        stores=stores,
        core_memory=CoreMemory(items=[]),
        current_state=make_current_state(),
        user_input="询问昨夜发生的事。",
        scene_text="主角走访社区。",
        recent_summaries=[],
        selection_summaries=[],
        turn_index=3,
        trace_id="confirmation-director",
    ).run()

    planner_input = gateway.input_data[gateway.tasks.index("director_event_plan")]
    assert planner_input["scene_text"] == "主角走访社区。"
    from app.domain.director.log import assemble_director_log_entry
    assert not decision.requests
    log = assemble_director_log_entry(turn_index=3, phase="confirmation", decision=decision,
                                      stores=stores, executions=executions)
    assert gateway.event_selection_output["title"] in log["measures"]
    assert "沈二爷" in log["measures"]
    assert executions.executions[0].skill == "create_event"
    output = executions.executions[0].output
    assert len(output["new_npc_ids"]) == expected_count
    assert len(output["actor_names"]) == expected_count
    assert gateway.tasks == [
        "director_event_plan",
        "director_event_design",
        "director_npc_create",
        "director_npc_create",
    ] + (["director_npc_create"] if with_additional else []) + ["director_event_compose"]

    with stores.director_event as store:
        events = store.list_all()
        assert [event.title for event in events] == [gateway.event_selection_output["title"]]
        bound = store.get_by_id(output["event_id"])
        assert bound is not None
        assert bound.stage == "staged"
        assert bound.deadline_clock == make_current_state().world_clock.advance_phase(7)
        assert bound.conflict_core == gateway.event_selection_output["conflict_core"]
        assert bound.source_setting_fact_ids == [hidden_fact_id(setting.hidden_facts[0])]
        assert [fact.fact for fact in bound.current_situation] == gateway.event_selection_output["pre_entry_facts"]
        assert all(fact.fact_id.startswith("event_fact_") and fact.pinned for fact in bound.current_situation)
        store.save(bound)
        assert store.get_by_id(bound.event_id).current_situation == bound.current_situation
        assert bound.semantic_view()["current_situation"][0]["fact_id"] == bound.current_situation[0].fact_id
        assert {(actor.ref.kind, actor.ref.resource_id) for actor in bound.actors if actor.ref} == {
            ("npc", npc_id) for npc_id in output["new_npc_ids"]
        }
        assert set(output["actor_names"]) <= {actor.name for actor in bound.actors}
    with stores.director_npc as store:
        prepared = store.list_prepared()
        assert {draft.draft_id for draft in prepared} == set(output["new_npc_ids"])

    create_calls = [
        entry
        for entry, task in zip(gateway.input_data, gateway.tasks)
        if task == "director_npc_create"
    ]
    assert len(create_calls) == expected_count
    first = create_calls[0]["batch_recent_creations_json"]
    assert json.loads(first)[0]["conception"] == gateway.event_selection_output["conception"]
    assert "沈二爷" not in first
    second = create_calls[1]["batch_recent_creations_json"]
    assert json.loads(second)[0]["conception"] == gateway.event_selection_output["conception"]
    assert "沈二爷" in second
    assert "actor_roles" in second
    assert "控制码头货路" in second
    assert "管理隐秘账目" in second
    assert "码头把头，世代守着货路。" in create_calls[0]["director_guidance"]
    assert "控制码头货路" in create_calls[0]["director_guidance"]
    assert "账房先生，暗中替世家管账。" in create_calls[1]["director_guidance"]
    assert "管理隐秘账目" in create_calls[1]["director_guidance"]
    if with_additional:
        assert create_calls[2]["director_guidance"] == additional_role
        context = json.loads(create_calls[2]["batch_recent_creations_json"])
        assert context[0]["additional_npcs"] == gateway.event_selection_output["additional_npcs"]
        assert "钱先生" in create_calls[2]["batch_recent_creations_json"]
        assert output["actor_names"][-1] == "老周"

    for data in gateway.input_data[1:]:
        assert "码头堤坝年久失修" not in data["settings_json"]
        assert "旧盐仓下有走私暗渠" in data["settings_json"]
        assert "港民熟悉潮汐航道" in data["settings_json"]
    for data in (gateway.input_data[1], gateway.input_data[-1]):
        assert data["event_mode"] == ("contextual" if with_additional else "emergent")
        assert data["director_guidance"] == "以码头货运世家为核心演员班底。"


@pytest.mark.parametrize("fail_at", ["npc", "composition"])
def test_failed_event_creation_preserves_fact_and_discards_actors(
    tmp_path, monkeypatch, fail_at
):
    from app.domain.director_npc.creator import DirectorNPCCreator
    from app.core.llm.errors import LLMTimeoutError

    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    setting = WorldSetting(kind="location", name="寒川驿", summary="交通节点",
                           hidden_facts=["地下仓道通往废弃河港。"], created_turn=0)
    stores.world_setting.save(setting)
    gateway = ScriptedDirectorGateway(
        event_plan={
            "event_mode": "emergent", "setting_id": setting.setting_id,
            "selected_hidden_fact_id": hidden_fact_id(setting.hidden_facts[0]),
            "actors": [{"npc_id": None, "brief": "码头巡夜人。"},
                       {"npc_id": None, "brief": "追查货物。"}],
            "direction": "建立独立环境事件。",
        },
        event_selection_output=make_event_selection_output([
            {"actor_key": "actor_1", "role_in_event": "码头巡夜"},
            {"actor_key": "actor_2", "role_in_event": "追查失踪货物"},
        ]),
        npc_output={
            "creation_reason": "北境商路需要一个长期活动的人物。",
            "identity": {
                "core_motivation": "守住商队赖以生存的货路。",
                "hidden_secret": "私下追查一批失踪货物。",
                "role": "北境行商",
                "faction": "北陆商盟",
            },
            "behavior": {
                "conflict_style": "先谈条件，再切断补给。",
                "social_style": "言简意赅，重视信用。",
                "personality_trait": "报价前先捻三遍算珠，算不清就不松口",
            },
            "shell": {
                "known_abilities": [{"name": "估价", "description": "凭成色与行情估算货物价值"}],
                "appearance": "常穿防风皮袍。",
                "name": "沈栖舟",
            },
        },
    )

    original_create = DirectorNPCCreator.create
    created_drafts = []
    gateway.event_selection_output["additional_npcs"] = [{
        "actor_key": "extra_1", "role_in_event": "码头船工，负责运走货物。",
    }]

    def flaky_create(self, **kwargs):
        if fail_at == "npc" and len(created_drafts) == 2:
            raise LLMTimeoutError("LLM 超时")
        draft = original_create(self, **kwargs)
        created_drafts.append(draft)
        return draft

    monkeypatch.setattr(DirectorNPCCreator, "create", flaky_create)
    if fail_at == "composition":
        def fail_composition(_):
            raise LLMTimeoutError("LLM 超时")
        gateway.event_composition_output = fail_composition

    executor = DirectorConfirmationExecutor(
        gateway=gateway,
        stores=stores,
        core_memory=CoreMemory(items=[]),
        current_state=make_current_state(),
        user_input="询问昨夜发生的事。",
        scene_text="主角走访社区。",
        recent_summaries=[],
        selection_summaries=[],
        turn_index=3,
        trace_id="confirmation-director",
    )
    decision, executions = executor.run()
    assert decision.requests == [] and executions.executions == []
    assert executor.last_warnings[-1].code == "director_execution_fallback"

    assert len(created_drafts) == (2 if fail_at == "npc" else 3)
    assert gateway.tasks.index("director_event_design") < gateway.tasks.index("director_npc_create")
    with stores.world_setting as store:
        assert len(store.list_all()) == 1
    with stores.director_npc as store:
        assert store.list_all() == []
    with stores.director_event as store:
        assert store.list_all() == []
    assert unused_hidden_facts([setting], stores.director_event.list_all()) == {
        setting.setting_id: {hidden_fact_id(setting.hidden_facts[0]): setting.hidden_facts[0]},
    }


def _observe(stores, turn, key="unknown", fact="unknown"):
    gateway = ScriptedDirectorGateway(
        decision={"reasoning": "检查事件", "requests": []},
        event_plan=dict(event_mode="contextual", setting_id=key,
                        selected_hidden_fact_id=hidden_fact_id(fact), direction="封锁渡口。",
                        actors=[dict(npc_id=None, brief="船工")]),
    )
    executor = DirectorConfirmationExecutor(
        gateway=gateway, stores=stores, core_memory=CoreMemory(items=[]),
        current_state=make_current_state(), user_input="在旅店休整。", scene_text="主角回房歇下。",
        recent_summaries=[], selection_summaries=[], turn_index=turn, trace_id="window",
    )
    decision, executions = executor.run()
    assert not decision.requests and not executions.executions
    if gateway.tasks == ["director_event_plan"]:
        data, = gateway.input_data
        assert executor.last_warnings
        assert "available_skills_json" not in data
        return json.loads(data["settings_json"]), json.loads(data["recent_resolved_events_json"])
    assert gateway.tasks[-1] == "director_agent_decide_confirmation"
    data = gateway.input_data[-1]
    resources = json.loads(data["director_observation_json"])["resources"]
    assert "recent_resolved_events" not in resources
    assert all("unused_hidden_facts" not in row for row in resources["settings"])
    return [], {skill["name"] for skill in json.loads(data["available_skills_json"])}


def test_window_filters_inventory_before_ranking_and_rejects_unseen_choices(tmp_path):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    for i in range(7):
        stores.world_setting.save(WorldSetting(
            kind="location", name="旅店" if i == 0 else f"城镇{i}", setting_id=f"s{i}",
            summary="市集", public_facts=["有渡口"], created_turn=i,
            hidden_facts=[f"暗道{i}"] if i != 6 else [],
        ))
    for key, fact in [("s1", "暗道1"), ("s0", "暗道3")]:
        rows, _ = _observe(stores, 8, key, fact)
        assert [row["setting_id"] for row in rows] == ["s0", "s5", "s4", "s3"]
        assert all(row["public_facts"] == ["有渡口"] for row in rows)
    assert not stores.director_event.list_all()


def test_cooldown_and_fact_inventory_follow_resolved_history(tmp_path):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    setting = WorldSetting(kind="location", name="渡口", summary="港湾", created_turn=0,
                           public_facts=["有码头", "有堤坝"], hidden_facts=["暗渠", "危墙", "私船"])
    stores.world_setting.save(setting)
    for index, text in enumerate(setting.hidden_facts):
        turn = 3 + index * 4
        settings, recent = _observe(stores, turn)
        if index:
            assert recent[0]["resolved_turn"] == turn - 2
        facts = settings[0]["unused_hidden_facts"]
        assert [f["content"] for f in facts] == setting.hidden_facts[index:]
        event = make_event(turn_index=turn, source_setting_ids=[setting.setting_id],
                           source_setting_fact_ids=[facts[0]["fact_id"]])
        stores.director_event.save(event)
        assert _observe(stores, turn + 1)[1] == {"create_npc"}
        stores.director_event.resolve_event(event.event_id, turn_index=turn + 2,
                                            resolved_reason="结束", final_world_impact=None)
        for offset in (2, 3):
            assert _observe(stores, turn + offset)[1] == {"create_npc"}
    assert _observe(stores, 15)[1] == {"create_npc"}


def test_design_actor_creation_keeps_existing_actors_and_shares_full_profiles(monkeypatch):
    from app.domain.creative_brief import CreativeBrief
    from app.domain.director_event.design import DirectorEventDesign
    from app.domain.director_event.design_actors import DirectorEventActorCreator
    from app.domain.director_npc.creator import DirectorNPCCreator
    from app.domain.world_setting import WorldSetting
    from app.tests.factories.director import make_director_npc

    existing = make_director_npc()
    required = [
        {"actor_key": "existing", "source": "existing", "npc_id": existing.draft_id,
         "guidance": "提供藏身处", "profile": existing.private_view().model_dump(mode="json")},
        {"actor_key": "new", "source": "new", "guidance": "接应人"},
    ]
    design = DirectorEventDesign(
        current_story_direction="调查河岸旧案", conception="接应持有账本的逃亡者",
        subject="接应人", conflict_core="接走逃亡者",
        actor_roles=[
            {"actor_key": "existing", "role_in_event": "提供藏身处"},
            {"actor_key": "new", "role_in_event": "在码头接应"},
        ],
        additional_npcs=[{"actor_key": "fugitive", "role_in_event": "持有账本的逃亡者"}],
    )
    setting = WorldSetting(kind="location", name="码头", summary="河岸货运码头",
                           public_facts=["设有渡口", "码头设有仓库"],
                           hidden_facts=["仓库留有旧账本"], created_turn=1)
    calls = []

    def create(self, **kwargs):
        calls.append(deepcopy(kwargs))
        return make_director_npc().model_copy(update={"name": f"新人物{len(calls)}"})

    monkeypatch.setattr(DirectorNPCCreator, "create", create)
    reserved = [{"name": "预备人物"}]
    drafts = DirectorEventActorCreator(object()).create(
        design=design, required_actors=required, core_memory=CoreMemory(items=[]),
        settings=[setting], existing_npcs=[], reserved_npcs=reserved,
        protagonist_name="主角", turn_index=3,
    )

    assert list(drafts) == ["new", "fugitive"]
    assert calls[0]["guidance"] == "接应人\n在本事件中的职责：在码头接应"
    assert calls[1]["guidance"] == "持有账本的逃亡者"
    initial = calls[0]["recent_creations"][0]
    assert initial["required_actors"] == required
    assert initial["conception"] == design.conception
    prior = calls[1]["recent_creations"][1]
    assert prior["actor_key"] == "new"
    assert prior["draft_id"] == drafts["new"].draft_id
    assert prior["hidden_secret"] == drafts["new"].hidden_secret
    assert prior["known_abilities"] == drafts["new"].private_view().model_dump(mode="json")["known_abilities"]
    assert calls[0]["reserved_npcs"][-1]["name"] == existing.name
    assert calls[1]["reserved_npcs"][-1]["name"] == drafts["new"].name
    assert all(c["creation_context"].setting_ids == [setting.setting_id] for c in calls)
    assert all(isinstance(c["creative_brief"], CreativeBrief) for c in calls)
    assert reserved == [{"name": "预备人物"}]
    assert all(c["settings"][0].public_facts == setting.public_facts for c in calls)
    assert all(c["settings"][0].hidden_facts == ["仓库留有旧账本"] for c in calls)

    from app.core.llm import MockLLM
    from app.domain.director_event.composition import DirectorEventComposer, DirectorEventComposition

    output = {
        key: value for key, value in make_event_selection_output().items()
        if key in DirectorEventComposition.model_fields
    }
    output["pre_entry_facts"] = ["逃亡者持有账本，藏在码头。"]
    mock = MockLLM()
    over_limit = {**output, "pre_entry_facts": [f"事实 {index}" for index in range(5)]}
    mock.set_responses([json.dumps(item, ensure_ascii=False) for item in (over_limit, output)])
    gateway = mock.build_gateway()
    composition_calls = []
    original_run = gateway.run

    def record(**kwargs):
        composition_calls.append(deepcopy(kwargs["input_data"]))
        return original_run(**kwargs)

    monkeypatch.setattr(gateway, "run", record)

    input_data = {
        "core_memory_json": CoreMemory(items=[]).model_dump_json(),
        "current_state_json": make_current_state().model_dump_json(),
        "recent_summaries_json": "[]",
        "settings_json": json.dumps([setting.director_view()]),
        "event_mode": "contextual",
        "events_json": "[]",
        "director_guidance": "接应持有账本的逃亡者。",
    }
    result = DirectorEventComposer(gateway).compose(
        input_data=input_data, design=design, required_actors=required, new_npcs=drafts,
    )
    assert result == DirectorEventComposition.model_validate(output)
    supplied = composition_calls[0]
    [projected_setting] = json.loads(supplied["settings_json"])
    assert projected_setting == setting.director_view()
    assert json.loads(supplied["event_design_json"]) == design.model_dump(mode="json")
    actors = json.loads(supplied["actors_json"])
    assert [actor["actor_key"] for actor in actors] == ["existing", "new", "fugitive"]
    assert actors[0]["profile"] == required[0]["profile"]
    assert actors[1]["profile"] == drafts["new"].private_view().model_dump(mode="json")
    assert actors[2]["profile"] == drafts["fugitive"].private_view().model_dump(mode="json")
    assert "event_design_json" not in input_data
    with pytest.raises(ValueError, match="new_npcs"):
        DirectorEventComposer(gateway).compose(
            input_data=input_data, design=design, required_actors=required, new_npcs={},
        )
    assert len(composition_calls) == 1
