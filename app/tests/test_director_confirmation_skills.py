import pytest

import json
from pydantic import ValidationError
from app.domain.core_memory import CoreMemory
from app.domain.npc_profile.schemas import NPCProfile
from app.domain.director.confirmation import DirectorConfirmationExecutor
from app.runtime.paths import CampaignPaths
from app.runtime.uow import CampaignUnitOfWork
from app.tests.factories.director import ScriptedDirectorGateway
from app.tests.factories.director import make_current_state
from app.tests.factories.director import make_event_selection_output


def _seed_event_setting(stores):
    from app.domain.world_setting import WorldSetting
    setting = WorldSetting(kind="location", name="寒川驿", summary="交通节点",
                           hidden_facts=["地下仓道通往废弃河港。"], created_turn=0)
    stores.world_setting.save(setting)
    return setting


def _event_source(setting):
    from app.domain.director_event.selector import hidden_fact_id
    return dict(event_mode="contextual", setting_id=setting.setting_id,
                selected_hidden_fact_id=hidden_fact_id(setting.hidden_facts[0]))


@pytest.mark.parametrize("invalid", [
    {"event_mode": "other"}, {"setting_id": " "}, {"selected_hidden_fact_id": " "},
    {"direction": " "}, {"actors": []}, {"actors": [{"npc_id": None, "brief": " "}]},
    {"actors": [{"npc_id": "x", "brief": "船工"}] * 2},
    {"actors": [{"npc_id": None, "brief": "船工"}] * 4},
    {"actors": [{"npc_id": str(i), "brief": "船工"} for i in range(7)]},
])
def test_planner_rejects_invalid_plan(invalid):
    from app.domain.director_event.planner import DirectorEventPlan

    values = dict(event_mode="contextual", setting_id="setting", selected_hidden_fact_id="fact",
                  direction="封锁渡口", actors=[{"npc_id": None, "brief": "船工"}])
    with pytest.raises(ValidationError):
        DirectorEventPlan.model_validate({**values, **invalid})


def test_planner_binds_existing_profiles_and_creates_new_actor(tmp_path):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))

    setting = _seed_event_setting(stores)
    existing_actor = NPCProfile(name="寒川驿丞", role="驿站主管")
    with stores.npc_profile as store:
        store.upsert(existing_actor)

    expected_guidance = "沈栖舟负责货路交涉。"
    gateway = ScriptedDirectorGateway(
        event_plan={
            **_event_source(setting),
            "actors": [{"npc_id": existing_actor.npc_id, "brief": "驿站主管"},
                       {"npc_id": None, "brief": expected_guidance}],
            "direction": "建立独立环境事件。",
        },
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
            for index in range(1, 3)
        ]),
    )

    decision, executions = DirectorConfirmationExecutor(
        gateway=gateway,
        stores=stores,
        core_memory=CoreMemory(items=[]),
        current_state=make_current_state(),
        user_input="询问昨夜发生的事。",
        scene_text="主角走访社区。",
        selection_summaries=[],
        turn_index=3,
        trace_id="confirmation-director",
    ).run()

    assert not decision.requests
    assert gateway.tasks[0] == "director_event_plan"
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
    assert len(events[0].actors) == 2
    assert [actor.ref.resource_id for actor in events[0].actors].count(draft.draft_id) == 1
    assert draft.source_setting_ids == events[0].source_setting_ids
    assert gateway.tasks.index("director_event_design") < gateway.tasks.index("director_npc_create")
    selector_input = gateway.input_data[gateway.tasks.index("director_event_design")]
    required = json.loads(selector_input["required_actors_json"])
    assert required[-1] == {
        "actor_key": "actor_2", "source": "new",
        "guidance": expected_guidance,
    }
    assert required[0]["npc_id"] == existing_actor.npc_id
    assert events[0].actors[0].ref.resource_id == existing_actor.npc_id
    assert executions.executions[0].output["new_npc_ids"] == [draft.draft_id]
    npc_input = gateway.input_data[gateway.tasks.index("director_npc_create")]
    assert "寒川驿" in npc_input["settings_json"]
    assert expected_guidance in npc_input["director_guidance"]
    assert gateway.event_selection_output["conception"] in npc_input["batch_recent_creations_json"]
    assert "寒川驿" in selector_input["settings_json"]
    assert "director_setting_create" not in gateway.tasks


@pytest.mark.parametrize("actor_state", ["missing", "inactive", "prepared"])
def test_create_event_rejects_unavailable_actor_before_setting_creation(tmp_path, actor_state):
    from app.tests.factories.director import make_director_npc

    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    setting = _seed_event_setting(stores)
    npc_id = "missing"
    if actor_state == "inactive":
        profile = NPCProfile(name="旧渡船工", role="船工", active=False)
        stores.npc_profile.upsert(profile)
        npc_id = profile.npc_id
    if actor_state == "prepared":
        draft = make_director_npc()
        stores.director_npc.save(draft)
        npc_id = draft.draft_id
    gateway = ScriptedDirectorGateway(event_plan={
        "actors": [{"npc_id": npc_id, "brief": "渡船船工"}],
        **_event_source(setting), "direction": "跟进渡船的下落。",
    })
    executor = DirectorConfirmationExecutor(
        gateway=gateway, stores=stores, core_memory=CoreMemory(items=[]),
        current_state=make_current_state(), user_input="调查渡口。",
        scene_text="主角调查渡口。",
        selection_summaries=[], turn_index=3, trace_id="confirmation-director",
    )
    decision, executions = executor.run()
    assert decision.requests == [] and executions.executions == []
    assert gateway.tasks == ["director_event_plan"]
    assert any("unknown active NPC" in warning.message for warning in executor.last_warnings)
    assert len(stores.world_setting.list_all()) == 1
    assert stores.director_event.list_all() == []
