import pytest
from app.domain.director import DirectorResourceRef
from app.domain.director_event.store import DirectorEventStore
from app.domain.director_npc.schemas import DirectorNPCDraft
from app.domain.world_setting import WorldSetting
from app.runtime.director_mutation import (
    DirectorPendingActorBinding,
    DirectorPendingMutationPlan,
    DirectorPlanRejected,
    apply_director_mutations,
)
from app.runtime.paths import CampaignPaths
from app.runtime.uow import CampaignUnitOfWork
from app.tests.factories.director import make_event, make_intrude_event


def _setting(name="旧渡口"):
    return WorldSetting(
        kind="location",
        name=name,
        summary="连接河道两岸的小型渡口。",
        public_facts=["白日有渡船往返。"],
        hidden_facts=["夜间有人偷运货物。"],
        created_turn=2,
    )


def test_apply_rejects_overwrite_existing_setting(tmp_path):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    setting = _setting()
    with stores.world_setting as s:
        s.save(setting)
    duplicate = setting.model_copy(update={"name": "旧渡口2"})
    with pytest.raises(RuntimeError, match="overwrite an existing Setting"):
        apply_director_mutations(DirectorPendingMutationPlan(settings=[duplicate]), stores)


def test_apply_rejects_unknown_event_binding(tmp_path):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    binding = DirectorPendingActorBinding(
        event_id="missing-event",
        actor_name="陆远舟",
        actor_ref=DirectorResourceRef(kind="npc", resource_id="npc_1"),
        turn_index=2,
    )
    with pytest.raises(DirectorPlanRejected, match="unknown DirectorEvent"):
        apply_director_mutations(DirectorPendingMutationPlan(actor_bindings=[binding]), stores)


def test_apply_rolls_back_after_event_write_fails(tmp_path, monkeypatch):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    setting = _setting()
    draft = DirectorNPCDraft(
        draft_id="d-fail",
        name="失败草稿",
        role="npc",
        status="prepared",
        core_motivation="测试动机",
        hidden_secret="测试秘密",
        conflict_style="回避",
        social_style="冷淡",
        personality_trait="沉默",
        appearance="灰袍",
        created_turn=2,
    )
    event = make_intrude_event()
    original_save = DirectorEventStore.save

    def fail_event_save(self, saved_event):
        if saved_event.event_id == event.event_id:
            raise RuntimeError("injected event write failure")
        return original_save(self, saved_event)

    monkeypatch.setattr(DirectorEventStore, "save", fail_event_save)

    plan = DirectorPendingMutationPlan(
        settings=[setting], npc_drafts=[draft], events=[event],
    )
    with pytest.raises(RuntimeError, match="injected event write failure"):
        with stores.transaction():
            apply_director_mutations(plan, stores)

    # Outer transaction rollback: earlier writes must be undone.
    with stores.world_setting as s:
        assert s.get_by_id(setting.setting_id) is None
    with stores.director_npc as d:
        assert d.get_by_id(draft.draft_id) is None
    assert stores.director_event.get_by_id(event.event_id) is None
    monkeypatch.setattr(DirectorEventStore, "save", original_save)
    with stores.transaction():
        apply_director_mutations(plan, stores)
    assert stores.director_event.get_by_id(event.event_id) is not None


@pytest.mark.parametrize("existing_stage", ["staged", "active"])
def test_staged_and_active_both_occupy_the_single_unresolved_slot(tmp_path, existing_stage):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    with stores.director_event as store:
        store.save(make_event(title="既有事件", stage=existing_stage))

    with pytest.raises(DirectorPlanRejected, match="another Event is active"):
        apply_director_mutations(
            DirectorPendingMutationPlan(events=[make_event(title="新事件")]), stores,
        )
    assert [event.title for event in stores.director_event.list_all()] == ["既有事件"]


def test_resolving_an_unresolved_event_frees_the_slot(tmp_path):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    existing = make_event(title="既有事件", stage="staged")
    stores.director_event.save(existing)
    resolved = existing.model_copy(update={"stage": "resolved", "resolved_turn": 2})

    apply_director_mutations(
        DirectorPendingMutationPlan(
            events=[make_event(title="新事件")],
            event_updates=[resolved],
        ),
        stores,
    )

    titles = {event.title: event.stage for event in stores.director_event.list_all()}
    assert titles == {"既有事件": "resolved", "新事件": "staged"}


def test_resolve_with_binding_is_rejected_before_writing(tmp_path):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    event = make_intrude_event()
    stores.director_event.save(event)
    setting = _setting()
    binding = DirectorPendingActorBinding(
        event_id=event.event_id,
        actor_name="x",
        actor_ref=DirectorResourceRef(kind="npc", resource_id="y"),
        turn_index=1,
    )
    with pytest.raises(ValueError, match="Event it resolves"):
        apply_director_mutations(
            DirectorPendingMutationPlan(
                settings=[setting],
                event_updates=[event.model_copy(update={"stage": "resolved"})],
                actor_bindings=[binding],
            ),
            stores,
        )
    assert stores.world_setting.get_by_id(setting.setting_id) is None
    persisted = stores.director_event.get_by_id(event.event_id)
    assert persisted is not None and persisted.stage == event.stage
