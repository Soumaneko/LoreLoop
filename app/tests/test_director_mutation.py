import pytest
from app.domain.director import DirectorResourceRef
from app.domain.director_npc.schemas import DirectorNPCDraft
from app.domain.world_setting import WorldSetting
from app.runtime.director_mutation import (
    DirectorPendingActorBinding,
    DirectorPendingMutationPlan,
    apply_director_mutations,
)
from app.runtime.paths import CampaignPaths
from app.runtime.uow import CampaignUnitOfWork


def test_apply_rejects_overwrite_existing_setting(tmp_path):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    setting = WorldSetting(
        kind="location",
        name="旧渡口",
        summary="连接河道两岸的小型渡口。",
        public_facts=["白日有渡船往返。"],
        hidden_facts=["夜间有人偷运货物。"],
        created_turn=2,
    )
    with stores.world_setting as s:
        s.save(setting)
    # Second plan with same ID should be rejected
    duplicate = WorldSetting(
        kind="location",
        name="旧渡口2",
        summary="重复。",
        public_facts=["a"],
        hidden_facts=["b"],
        created_turn=3,
        setting_id=setting.setting_id,
    )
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
    with pytest.raises(ValueError, match="unknown DirectorEvent"):
        apply_director_mutations(DirectorPendingMutationPlan(actor_bindings=[binding]), stores)


def test_apply_rolls_back_after_deck_write_fails(tmp_path, monkeypatch):
    from app.domain.director_event.creative_brief import EventCreativeDecks, draw_event_creative_brief
    from app.domain.director_event.creative_brief_store import EventCreativeDeckStore
    from app.tests.factories.director import make_intrude_event

    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    setting = WorldSetting(
        kind="location",
        name="旧渡口",
        summary="连接河道两岸的小型渡口。",
        public_facts=["白日有渡船往返。"],
        hidden_facts=["夜间有人偷运货物。"],
        created_turn=2,
    )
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
    _, remaining = draw_event_creative_brief(EventCreativeDecks())
    original_save = EventCreativeDeckStore.save

    def fail_deck_save(self, decks):
        original_save(self, decks)
        raise RuntimeError("injected deck write failure")

    monkeypatch.setattr(EventCreativeDeckStore, "save", fail_deck_save)

    plan = DirectorPendingMutationPlan(
        settings=[setting], npc_drafts=[draft], events=[event],
        event_creative_decks=remaining,
    )
    with pytest.raises(RuntimeError, match="injected deck write failure"):
        with stores.transaction():
            apply_director_mutations(plan, stores)

    # Outer transaction rollback: the first write (setting) must be undone.
    with stores.world_setting as s:
        assert s.get_by_id(setting.setting_id) is None
    with stores.director_npc as d:
        assert d.get_by_id(draft.draft_id) is None
    assert stores.director_event.get_by_id(event.event_id) is None
    assert stores.event_creative_decks.load() == EventCreativeDecks()
    monkeypatch.setattr(EventCreativeDeckStore, "save", original_save)
    with stores.transaction():
        apply_director_mutations(plan, stores)
    assert stores.event_creative_decks.load() == remaining
    assert stores.director_event.get_by_id(event.event_id) is not None


def test_resolve_with_binding_is_rejected_before_writing(tmp_path):
    from app.tests.factories.director import make_intrude_event

    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    event = make_intrude_event()
    stores.director_event.save(event)
    setting = WorldSetting(
        kind="location",
        name="旧渡口",
        summary="连接河道两岸的小型渡口。",
        public_facts=["白日有渡船往返。"],
        hidden_facts=["夜间有人偷运货物。"],
        created_turn=2,
    )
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
    assert stores.director_event.get_by_id(event.event_id).stage == event.stage
