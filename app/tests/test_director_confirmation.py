import json

from app.domain.director.generation import _draft_selection_card
from app.domain.director_event.selector import hidden_fact_id
from app.domain.world_setting.schemas import WorldSetting
from app.graph.confirmation_nodes import director_npc_plan_node
from app.runtime.paths import CampaignPaths
from app.runtime.uow import CampaignUnitOfWork
from app.tests.factories.director import ScriptedDirectorGateway, make_event, make_npc_output, make_review_node_state


def test_last_resolution_prepares_one_candidate_without_creating_settings(tmp_path):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    setting = WorldSetting(
        kind="location", name="盐雾港", summary="潮汐盐田与近海货运的港镇。",
        public_facts=["港民熟悉潮汐航道"], hidden_facts=["旧盐仓下有走私暗渠"], created_turn=1,
    )
    stores.world_setting.save(setting)
    ids = [setting.setting_id]
    event = make_event(stage="active", source_setting_ids=ids,
                       source_setting_fact_ids=[hidden_fact_id(setting.hidden_facts[0])])
    other = make_event(title="风暴将至", stage="staged")
    stores.director_event.save(event)
    stores.director_event.save(other)
    stores.director_event.resolve_event(event.event_id, turn_index=3, resolved_reason="沉船案已了结。")
    brief = "熟悉潮路的船工担心家船被卖，认识沿海船队。"
    gateway = ScriptedDirectorGateway(
        npc_plan={"setting_id": setting.setting_id, "npc_brief": brief},
        npc_output=make_npc_output(),
    )

    state = make_review_node_state(stores, gateway)
    director_npc_plan_node(state)
    assert not gateway.tasks
    stores.director_event.resolve_event(other.event_id, turn_index=3, resolved_reason="风暴消散。")
    director_npc_plan_node(state)
    director_npc_plan_node(state)
    director_npc_plan_node(make_review_node_state(stores, gateway, turn_index=4))
    assert gateway.tasks == ["director_npc_plan", "director_npc_create"]
    plan, create = gateway.input_data
    assert len(json.loads(plan["resolved_event_json"])) == 2
    assert setting.hidden_facts[0] not in plan["settings_json"] + create["settings_json"]
    assert create["director_guidance"] == brief
    assert setting.public_facts[0] in create["settings_json"]
    [draft] = stores.director_npc.list_prepared()
    assert draft.source_setting_ids == ids
    assert _draft_selection_card(draft, {})["director_notes"] == brief
    assert [s.setting_id for s in stores.world_setting.list_all()] == ids


def test_unknown_setting_does_not_reopen_event_or_create_setting(tmp_path):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    event = make_event(stage="active")
    stores.director_event.save(event)
    stores.director_event.resolve_event(event.event_id, turn_index=3, resolved_reason="风暴消散。")
    stores.world_setting.save(WorldSetting(
        kind="location", name="盐雾港", summary="港镇", public_facts=["盛产海盐"], created_turn=1,
    ))
    gateway = ScriptedDirectorGateway(npc_plan={"setting_id": "unknown", "npc_brief": "船工"})
    state = make_review_node_state(stores, gateway)
    director_npc_plan_node(state)
    director_npc_plan_node(state)
    assert gateway.tasks == ["director_npc_plan"]
    assert stores.director_event.get_by_id(event.event_id).stage == "resolved"
    assert [s.name for s in stores.world_setting.list_all()] == ["盐雾港"]
    assert not stores.director_npc.list_prepared()
