import pytest

import json
from pydantic import ValidationError
from app.domain.director import DirectorSkillRequest
from app.domain.director import DirectorSkillService
from app.domain.core_memory import CoreMemory
from app.domain.npc_profile.schemas import NPCProfile
from app.domain.director.confirmation import DirectorConfirmationExecutor
from app.runtime.paths import CampaignPaths
from app.runtime.uow import CampaignUnitOfWork
from app.tests.factories.director import ScriptedDirectorGateway
from app.tests.factories.director import make_current_state
from app.tests.factories.director import make_decision_batch
from app.tests.factories.director import make_event_selection_output
from app.tests.factories.director_schemas import SkillEventSelectionArguments


def test_created_setting_mention_in_same_confirmation_is_counted(tmp_path):
    from app.domain.world_setting import WorldSettingStore

    def run_with(scene_text, data_dir):
        stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(data_dir))
        gateway = ScriptedDirectorGateway(
            decision={
                "reasoning": "创建一名以本地航运为生的人物。",
                "requests": [{
                    "request_id": "npc_1",
                    "skill": "create_npc",
                    "arguments": {
                        "setting_requirements": [{
                            "kind": "faction",
                            "setting_description": "掌控北境商路的商会联盟，对边境贸易影响深远。",
                            "matched_setting_id": None,
                        }],
                    },
                    "guidance": "创建一名北陆商盟的成员。",
                }],
            },
            setting_output={
                "name": "北陆商盟",
                "summary": "掌控北境商路的商会联盟。",
                "public_facts": ["统一收取过路费。"],
                "hidden_facts": ["商会暗中资助边境私军。"],
            },
            npc_output={
                "creation_reason": "主角走访北境商路。",
                "identity": {
                    "core_motivation": "保住商队往来北境的路权。",
                    "hidden_secret": "北陆商盟暗中资助边境私军。",
                    "role": "北境商队执事",
                    "faction": None,
                },
                "behavior": {
                    "conflict_style": "先谈利益，谈不拢就断其商路。",
                    "social_style": "圆滑而强势。",
                    "personality_trait": "谈事先报价，把每笔往来都摆到台面上",
                },
                "shell": {
                    "known_abilities": [
                        {"name": "商事谈判", "description": "压价与斡旋贸易条件"},
                        {"name": "押运调度", "description": "安排商队路线与护卫"},
                    ],
                    "appearance": "常穿厚重皮袍。",
                    "name": "柴行简",
                },
            },
        )
        DirectorConfirmationExecutor(
            gateway=gateway,
            stores=stores,
            core_memory=CoreMemory(items=[]),
            current_state=make_current_state(),
            user_input="询问昨夜发生的事。",
            scene_facts={"scene_focus": "主角走访社区。", "facts": []},
            recent_summaries=[],
            selection_summaries=[],
            turn_index=2,
            trace_id="confirmation-director",
            scene_text=scene_text,
        ).run()
        with stores.world_setting as store:
            return store.list_all()

    [counted] = run_with(
        "柴行简提到北陆商盟的规矩。",
        tmp_path / "matched",
    )
    assert counted.name == "北陆商盟"
    assert counted.created_turn == 2
    assert counted.hit_count == 1

    [unmatched] = run_with(
        "正文没有提到任何新设定。",
        tmp_path / "unmatched",
    )
    assert unmatched.name == "北陆商盟"
    assert unmatched.hit_count == 0


def test_setting_requirements_accepts_exactly_one_entry_with_optional_id():
    from app.domain.director.skill_specs import CreateEventArguments

    validated = CreateEventArguments.model_validate({
        "setting_requirements": [
            {
                "kind": "location",
                "setting_description": "需要一个山道驿站。",
                "matched_setting_id": "setting_known",
            },
        ],
        "actors": [{"source": "existing", "npc_id": "npc_known"}],
    })
    assert [item.kind for item in validated.setting_requirements] == ["location"]
    assert validated.setting_requirements[0].matched_setting_id == "setting_known"

    with pytest.raises(ValidationError, match="at most 1 item"):
        CreateEventArguments.model_validate({
            "setting_requirements": [
                {"kind": "lore", "guidance": "规则一。"},
                {"kind": "item", "guidance": "规则二。"},
            ],
            "actors": [{"source": "existing", "npc_id": "npc_known"}],
        })

    with pytest.raises(ValidationError):
        CreateEventArguments.model_validate({
            "setting_requirements": [
                {"kind": "lore", "guidance": f"抽象规则 {index}"}
                for index in range(5)
            ],
            "actors": [{"source": "existing", "npc_id": "npc_known"}],
        })


def test_create_event_requires_at_least_one_real_actor():
    from app.domain.director.skill_specs import CreateEventArguments

    base = {
        "setting_requirements": [
            {"kind": "location", "setting_description": "依托山道驿站。"},
        ],
    }
    with pytest.raises(ValidationError, match="at least one real actor"):
        CreateEventArguments.model_validate(base)
    with pytest.raises(ValidationError, match="at least one real actor"):
        CreateEventArguments.model_validate({**base, "actors": []})

    existing = CreateEventArguments.model_validate({
        **base,
        "actors": [{"source": "existing", "npc_id": "npc_1"}],
    })
    assert existing.actors[0].source == "existing"

    mixed = CreateEventArguments.model_validate({
        **base,
        "actors": [
            {"source": "existing", "npc_id": "npc_1"},
            {"source": "new", "guidance": "新人物。"},
        ],
    })
    assert [actor.source for actor in mixed.actors] == ["existing", "new"]


@pytest.mark.parametrize("actor_case", ["existing", "full_actor_list", "free_guidance"])
def test_confirmation_agent_creates_settings_then_runs_wave_b_for_all_requests(
    tmp_path, actor_case,
):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))

    def setting_output(data):
        if data["kind"] == "faction":
            return {
                "name": "北陆商盟",
                "summary": "控制北境货运节点并协调沿途商队的松散联盟。",
                "public_facts": ["联盟在主要驿站设有货栈。"],
                "hidden_facts": ["部分执事私下垄断紧缺货物。"],
            }
        return {
            "name": "寒川驿",
            "summary": "连接北境山道和河运的交通节点。",
            "public_facts": ["商旅会在此更换车马。"],
            "hidden_facts": ["地下仓道通往废弃河港。"],
        }

    existing_actor = NPCProfile(name="寒川驿丞", role="驿站主管")
    with stores.npc_profile as store:
        store.upsert(existing_actor)

    actors = [{"source": "existing", "npc_id": existing_actor.npc_id}]
    if actor_case == "full_actor_list":
        for index in range(5):
            profile = NPCProfile(name=f"驿站伙计{index}", role="伙计")
            with stores.npc_profile as store:
                store.upsert(profile)
            actors.append({"source": "existing", "npc_id": profile.npc_id})
    expected_count = 7 if actor_case == "full_actor_list" else 2
    gateway = ScriptedDirectorGateway(
        decision={
            "reasoning": "为事件准备一名新演员与所需的 Setting。",
            "requests": [
                {
                    "request_id": "npc_1",
                    "skill": "create_npc",
                    "arguments": {
                        "setting_requirements": [{
                            "kind": "faction",
                            "setting_description": "agent 需要的北境势力。",
                        }],
                    },
                    "guidance": {
                        "name": "沈栖舟",
                        "purpose": "负责货路交涉。",
                        "description": "不应传递的人物背景。",
                    },
                },
                {
                    "request_id": "event_1",
                    "skill": "create_event",
                    "arguments": {
                        "setting_requirements": [{
                            "kind": "location",
                            "setting_description": "agent 需要的交通节点。",
                        }],
                        "actors": actors,
                    },
                        "guidance": "建立独立环境事件。",
                },
            ],
        },
        setting_output=setting_output,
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
        event_selection_output=make_event_selection_output([
            {"actor_key": f"actor_{index}", "role_in_event": "处置驿站往来"}
            for index in range(1, expected_count + 1)
        ]),
    )

    # The Director may list the event before the NPC it needs.
    expected_guidance = "沈栖舟: 负责货路交涉。"
    if actor_case == "free_guidance":
        expected_guidance = "行" * 500
        gateway.decision["requests"][0]["guidance"] = expected_guidance + "商"
    gateway.decision["requests"].reverse()
    decision, executions = DirectorConfirmationExecutor(
        gateway=gateway,
        stores=stores,
        core_memory=CoreMemory(items=[]),
        current_state=make_current_state(),
        user_input="询问昨夜发生的事。",
        scene_facts={"scene_focus": "主角走访社区。", "facts": []},
        recent_summaries=[],
        selection_summaries=[],
        turn_index=3,
        trace_id="confirmation-director",
    ).run()

    assert [request.skill for request in decision.requests] == ["create_event"]
    assert [execution.skill for execution in executions.executions] == ["create_event"]
    assert executions.executions[0].output["event_id"].startswith("director_event_")
    with stores.world_setting as store:
        settings = store.list_all()
    assert {setting.name for setting in settings} == {"寒川驿"}
    with stores.director_npc as store:
        drafts = store.list_all()
    assert [npc.name for npc in drafts] == ["沈栖舟"]
    draft = drafts[0]
    with stores.director_event as store:
        events = store.list_all()
    assert len(events) == 1
    assert len(events[0].actors) == expected_count
    assert [actor.ref.resource_id for actor in events[0].actors].count(draft.draft_id) == 1
    assert draft.source_setting_ids == events[0].source_setting_ids
    assert gateway.tasks.index("director_event_design") < gateway.tasks.index("director_npc_create")
    selector_input = gateway.input_data[gateway.tasks.index("director_event_design")]
    required = json.loads(selector_input["required_actors_json"])
    assert required[-1] == {
        "actor_key": f"actor_{expected_count}", "source": "new",
        "guidance": expected_guidance,
    }
    assert "不应传递的人物背景" not in json.dumps(selector_input, ensure_ascii=False)
    assert executions.executions[0].output["new_npc_ids"] == [draft.draft_id]
    npc_input = gateway.input_data[gateway.tasks.index("director_npc_create")]
    assert "寒川驿" in npc_input["settings_json"]
    assert "不应传递的人物背景" not in json.dumps(npc_input, ensure_ascii=False)
    assert expected_guidance in npc_input["director_guidance"]
    assert gateway.event_selection_output["conception"] in npc_input["batch_recent_creations_json"]
    assert "寒川驿" in selector_input["settings_json"]
    from app.domain.director_event.creative_brief import EVENT_CREATIVE_POOLS

    description = next(
        spec["description"] for spec in json.loads(gateway.input_data[0]["available_skills_json"])
        if spec["name"] == "create_event"
    )
    remaining = stores.event_creative_decks.load().model_dump()
    for key, pool in EVENT_CREATIVE_POOLS.items():
        drawn = set(pool) - set(remaining[key])
        assert len(drawn) == 1
        assert pool[drawn.pop()] in description


@pytest.mark.parametrize("actor_state", ["missing", "inactive", "retired"])
def test_create_event_rejects_unavailable_actor_before_setting_creation(tmp_path, actor_state):
    from app.tests.factories.director import make_director_npc

    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    npc_id = "missing"
    if actor_state == "inactive":
        profile = NPCProfile(name="旧渡船工", role="船工", active=False)
        stores.npc_profile.upsert(profile)
        npc_id = profile.npc_id
    if actor_state == "retired":
        draft = make_director_npc().model_copy(update={"status": "retired"})
        stores.director_npc.save(draft)
        npc_id = draft.draft_id
    gateway = ScriptedDirectorGateway(decision={"reasoning": "建立渡口事件。", "requests": [{
        "request_id": "event", "skill": "create_event",
        "arguments": {
            "actors": [{"source": "existing", "npc_id": npc_id}],
            "setting_requirements": [{"kind": "location", "setting_description": "渡口。"}],
        },
        "guidance": "跟进渡船的下落。",
    }]})
    executor = DirectorConfirmationExecutor(
        gateway=gateway, stores=stores, core_memory=CoreMemory(items=[]),
        current_state=make_current_state(), user_input="调查渡口。",
        scene_facts={"scene_focus": "主角调查渡口。", "facts": []},
        recent_summaries=[], selection_summaries=[], turn_index=3, trace_id="confirmation-director",
    )
    decision, executions = executor.run()
    assert decision.requests == [] and executions.executions == []
    assert gateway.tasks == ["director_agent_decide_confirmation"]
    assert any("unknown active NPC" in warning.message for warning in executor.last_warnings)
    assert stores.world_setting.list_all() == []
    assert stores.director_event.list_all() == []


@pytest.mark.parametrize("wave_a_failure", ["duplicate", "provider"])
def test_wave_a_skips_only_requests_depending_on_a_failed_setting(tmp_path, monkeypatch, wave_a_failure):
    from app.core.llm.errors import LLMTimeoutError
    from app.domain.director import confirmation
    from app.domain.world_setting.schemas import WorldSetting
    from app.tests.factories.director import make_director_npc

    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    gateway = ScriptedDirectorGateway(decision={"reasoning": "准备两个独立的角色。", "requests": [
        {
            "request_id": kind, "skill": "create_npc",
            "arguments": {"setting_requirements": [{"kind": kind, "setting_description": label}]},
            "guidance": label,
        } for kind, label in [("location", "渡口"), ("faction", "船帮")]
    ]})

    def create_setting(requirement, **_):
        if wave_a_failure == "provider" and requirement.kind == "faction":
            raise LLMTimeoutError("injected Setting timeout")
        return WorldSetting(
            kind=requirement.kind, name="白 沙渡" if requirement.kind == "faction" else "白沙渡",
            summary="江边的渡运据点。", public_facts=["渡船过午停运。"], created_turn=3,
        )

    def create_npc(_, settings, **kwargs):
        return make_director_npc().model_copy(update={"source_setting_ids": [settings[0].setting_id]})

    monkeypatch.setattr(confirmation, "_create_missing_setting", create_setting)
    monkeypatch.setattr(confirmation.DirectorNPCCreator, "create", create_npc)
    executor = DirectorConfirmationExecutor(
        gateway=gateway, stores=stores, core_memory=CoreMemory(items=[]),
        current_state=make_current_state(), user_input="走向渡口。",
        scene_facts={"scene_focus": "主角走向渡口。", "facts": []},
        recent_summaries=[], selection_summaries=[], turn_index=3, trace_id="confirmation-director",
    )
    decision, executions = executor.run()
    assert [request.request_id for request in decision.requests] == ["location"]
    assert [execution.request_id for execution in executions.executions] == ["location"]
    [setting] = stores.world_setting.list_all()
    [draft] = stores.director_npc.list_all()
    assert setting.name == "白沙渡"
    assert draft.source_setting_ids == [setting.setting_id]
    assert executor.last_warnings[-1].code == "director_setting_creation_failed"
    assert "(faction)" in executor.last_warnings[-1].message


def test_skill_guidance_flows_through_to_execution_handler():
    service = DirectorSkillService()
    seen_guidance: list[str | None] = []

    def handle(arguments: SkillEventSelectionArguments, guidance: str | None = None):
        seen_guidance.append(guidance)
        return {"presented_event_id": arguments.event_id}

    service.register(
        name="present_event",
        description="让已有事件进入本轮舞台。",
        phases={"generation"},
        mutates=False,
        arguments_model=SkillEventSelectionArguments,
        handler=handle,
    )
    batch = make_decision_batch(
        reasoning="两个事件都与本轮行动直接相关。",
        requests=[
            DirectorSkillRequest(
                request_id="request_1",
                skill="present_event",
                arguments={"event_id": "event_a"},
                guidance="以压迫感为导向呈现该事件。",
            ),
            DirectorSkillRequest(
                request_id="request_2",
                skill="present_event",
                arguments={"event_id": "event_b"},
                guidance="以疏离感呈现该事件。",
            ),
        ],
    )

    result = service.execute_batch(batch, phase="generation")

    assert seen_guidance == [
        "以压迫感为导向呈现该事件。",
        "以疏离感呈现该事件。",
    ]
    assert [execution.guidance for execution in result.executions] == [
        "以压迫感为导向呈现该事件。",
        "以疏离感呈现该事件。",
    ]
    assert result.executions[0].guidance == "以压迫感为导向呈现该事件。"


def test_skill_guidance_is_forwarded_into_create_npc_prompt(tmp_path):
    from app.domain.director.schemas import DirectorGuidance
    from app.domain.world_setting import WorldSetting

    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    setting = WorldSetting(
        kind="location",
        name="醉花楼",
        summary="城中最大的歌舞酒楼，也是大额生意往来的地点。",
        public_facts=["二楼雅间常谈大宗买卖。"],
        hidden_facts=["掌柜暗中把持着几条商路。"],
        created_turn=1,
    )
    with stores.world_setting as store:
        store.save(setting)

    gateway = ScriptedDirectorGateway(
        decision={
            "reasoning": "创作备用 NPC 草稿。",
            "requests": [
                {
                    "request_id": "create_1",
                    "skill": "create_npc",
                    "arguments": {
                        "setting_requirements": [{
                            "kind": "location",
                            "setting_description": "她长期在醉花楼二楼雅间谈生意。",
                            "matched_setting_id": setting.setting_id,
                        }],
                    },
                    "guidance": DirectorGuidance(
                        name="苏锦屏",
                        purpose="作为未来商业线索的交涉人。",
                        description="出身行商世家，隐瞒真实货主身份。",
                    ),
                }
            ],
        },
        npc_output={
            "creation_reason": "创作备用商业交涉人。",
            "identity": {
                "core_motivation": "暗中积累资产摆脱家族控制",
                "hidden_secret": "私藏有一批走私灵石",
                "role": "行商谈判代表",
                "faction": "行商会",
            },
            "behavior": {
                "conflict_style": "以利诱之，谋定后动",
                "social_style": "八面玲珑",
                "personality_trait": "外圆内方",
            },
            "shell": {
                "name": "苏锦屏",
                "appearance": "锦缎罗裙，神情精明。",
                "known_abilities": [{"name": "识货", "description": "能辨识珍品"}],
            },
        },
    )

    decision, executions = DirectorConfirmationExecutor(
        gateway=gateway,
        stores=stores,
        core_memory=CoreMemory(items=[]),
        current_state=make_current_state(),
        user_input="询问昨夜发生的事。",
        scene_facts={"scene_focus": "主角走访社区。", "facts": []},
        recent_summaries=[],
        selection_summaries=[],
        turn_index=3,
        trace_id="confirmation-director",
    ).run()

    assert decision.requests[0].skill == "create_npc"
    assert executions.executions[0].guidance == "苏锦屏: 作为未来商业线索的交涉人。"
    npc_input = gateway.input_data[-1]
    assert "苏锦屏" in npc_input["director_guidance"]
    assert "作为未来商业线索的交涉人" in npc_input["director_guidance"]
