from app.domain.director import DirectorStageMaterial, DirectorStageResult
from app.domain.director.scheduled import collect_scheduled_npcs
from app.domain.npc_profile.schemas import NPCProfile
from app.runtime.paths import CampaignPaths
from app.runtime.uow import CampaignUnitOfWork

from app.tests.factories.director import make_director_npc


def test_collect_scheduled_npcs_resolves_trigger_event_actor_refs(tmp_path):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    with stores.npc_profile as store:
        profile_id = store.upsert(NPCProfile(
            name="萨缪尔·灰潮",
            role="走私联络人",
            appearance="深灰色旧风衣。",
            personality_trait="谨慎多疑。",
        ))
    draft = make_director_npc().model_copy(update={"name": "特雷弗·石巷"})
    with stores.director_npc as store:
        store.save(draft)
    stage = DirectorStageResult(
        reasoning="切入暗巷交易。",
        materials=[
            DirectorStageMaterial(
                kind="event",
                resource_id="event_trigger",
                guidance="萨缪尔与特雷弗同时逼近。",
                payload={
                    "event_id": "event_trigger",
                    "actors": [
                        {
                            "name": "萨缪尔·灰潮",
                            "ref": {"kind": "npc", "resource_id": profile_id},
                        },
                        {
                            "name": "特雷弗·石巷",
                            "ref": {"kind": "npc", "resource_id": draft.draft_id},
                        },
                        {"name": "巷口乞儿"},
                    ],
                },
            )
        ],
    )

    with stores.npc_profile as npc_store:
        scheduled = collect_scheduled_npcs(
            stage.materials, npc_store, stores.director_npc,
        )

    by_name = {entry.name: entry for entry in scheduled}
    assert set(by_name) == {"萨缪尔·灰潮", "特雷弗·石巷", "巷口乞儿"}
    assert all(entry.source == "trigger_event" for entry in scheduled)
    assert all(entry.guidance == "萨缪尔与特雷弗同时逼近。" for entry in scheduled)
    assert by_name["萨缪尔·灰潮"].npc_id == profile_id
    assert by_name["萨缪尔·灰潮"].profile is not None
    assert by_name["特雷弗·石巷"].draft_id == draft.draft_id
    assert by_name["特雷弗·石巷"].profile is not None
    assert by_name["巷口乞儿"].npc_id is None
    assert by_name["巷口乞儿"].profile is None
