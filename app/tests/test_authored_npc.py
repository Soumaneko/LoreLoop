import hashlib
from types import SimpleNamespace
from typing import Literal, cast

import pytest

from app.domain.core_memory import CoreMemory
from app.domain.director.schemas import DirectorStageMaterial, DirectorStageResult
from app.domain.npc_profile.schemas import NPCProfile
from app.domain.scene_facts.schemas import SceneFactSet
from app.domain.scene_writer.schemas import NPCUsage, SceneWriterResult
from app.graph import confirmation_nodes
from app.graph.confirmation_helpers import (
    prepare_used_npc_profiles,
    promote_staged_director_npc_profile,
)
from app.graph.confirmation_state import ConfirmationState
from app.runtime.paths import CampaignPaths
from app.runtime.uow import CampaignUnitOfWork
from app.tests.factories.director import make_current_state, make_director_npc


def _draft(*, authored_prepared: bool):
    return make_director_npc().model_copy(
        update={
            "authored_prepared": authored_prepared,
        }
    )


def _material(draft, view_mode="face_to_face"):
    return DirectorStageMaterial(
        kind="npc",
        resource_id=draft.draft_id,
        guidance="以当面身份登场。",
        payload={
            "source": "director_npc",
            "view_mode": view_mode,
            "name": draft.name,
        },
    )


def _scene_result(
    scene_text: str,
    *,
    presence: Literal["appeared", "mentioned_only"],
):
    return SceneWriterResult(
        scene_text=scene_text,
        npc_usages=[NPCUsage(
            name="林澈",
            surfaces=["医生"],
            presence=presence,
        )],
        npc_usages_text_hash=hashlib.sha256(
            scene_text.encode("utf-8")
        ).hexdigest(),
    )


def _prepare(
    tmp_path,
    draft,
    *,
    presence: Literal["appeared", "mentioned_only"],
    scene_text: str,
):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    with stores.director_npc as store:
        store.save(draft)
    pending = SimpleNamespace(
        director_stage=DirectorStageResult(
            reasoning="安排候场人物登场。",
            materials=[_material(draft)],
        )
    )
    scene_result = _scene_result(scene_text, presence=presence)
    prepared_ids, drafts = prepare_used_npc_profiles(
        pending,
        scene_result=scene_result,
        scene_text=scene_text,
        turn_index=3,
        scene_id="scene_001",
        trace_id="trace-authored",
        stores=stores,
        gateway_factory=lambda: None,
        core_memory=CoreMemory(items=[]),
    )
    return stores, prepared_ids, drafts


def test_legacy_npc_records_load_without_authored_relations():
    draft = make_director_npc()
    profile = NPCProfile(name="林澈")
    for model in (draft, draft.private_view(), profile, profile.director_view()):
        data = model.model_dump(mode="json")
        data["authored_relations"] = [{"target_id": "older-npc", "description": "同僚"}]
        loaded = type(model).model_validate(data)
        assert loaded == model
        assert "authored_relations" not in loaded.model_dump(mode="json")


@pytest.mark.parametrize(
    "authored_prepared,presence,expected",
    [
        (True, "appeared", True),
        (True, "mentioned_only", False),
        (False, "mentioned_only", True),
    ],
)
def test_authored_prepared_promotion_requires_appeared_receipt(
    tmp_path, authored_prepared, presence, expected,
):
    draft = _draft(authored_prepared=authored_prepared)
    scene_text = "林澈走进屋内，在桌边坐下。"
    stores, prepared_ids, drafts = _prepare(
        tmp_path,
        draft,
        presence=presence,
        scene_text=scene_text,
    )

    with stores.npc_profile as store:
        profiles = store.list_all()
    with stores.director_npc as store:
        saved_draft = store.get_by_id(draft.draft_id)

    assert bool(prepared_ids) is expected
    assert bool(drafts) is expected
    assert [profile.name for profile in profiles] == (["林澈"] if expected else [])
    assert saved_draft is not None
    assert saved_draft.status == ("introduced" if expected else "prepared")


def test_edited_text_neither_promotes_nor_creates_duplicate_profile(tmp_path):
    draft = _draft(authored_prepared=True)
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    with stores.director_npc as store:
        store.save(draft)
    pending = SimpleNamespace(
        director_stage=DirectorStageResult(
            reasoning="安排候场人物登场。",
            materials=[_material(draft)],
        )
    )
    original_text = "林澈走进屋内。"
    edited_text = "有人提起林澈，但没有人进屋。"
    scene_result = _scene_result(original_text, presence="appeared")

    prepared_ids, drafts = prepare_used_npc_profiles(
        pending,
        scene_result=scene_result,
        scene_text=edited_text,
        turn_index=3,
        scene_id="scene_001",
        trace_id="trace-authored-edited",
        stores=stores,
        gateway_factory=lambda: None,
        core_memory=CoreMemory(items=[]),
    )

    assert prepared_ids == []
    assert drafts == []
    with stores.director_npc as store:
        saved = store.get_by_id(draft.draft_id)
        assert saved is not None and saved.status == "prepared"
    with stores.npc_profile as store:
        assert store.list_all() == []

    state = {
        "write_db": True,
        "pipeline_input": SimpleNamespace(
            turn_index=3,
            user_input="等在屋里。",
        ),
        "trace_id": "trace-authored-edited",
        "cache": {},
        "runtime_services": SimpleNamespace(
            stores=stores,
            gateway=lambda **kwargs: None,
        ),
        "updated_state": make_current_state(),
        "scene_facts": SceneFactSet(scene_focus="有人提起林澈。"),
        "npc_usages": scene_result.usages_for_text(edited_text),
        "effective_scene_text": edited_text,
    }
    confirmation_nodes.npc_profile_update_node(cast(ConfirmationState, state))

    with stores.npc_profile as store:
        assert store.list_all() == []
    with stores.director_npc as store:
        saved = store.get_by_id(draft.draft_id)
        assert saved is not None and saved.status == "prepared"


def test_promotion_helper_without_appearance_evidence_keeps_authored_draft(
    tmp_path,
):
    draft = _draft(authored_prepared=True)
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    with stores.director_npc as store:
        store.save(draft)
    pending = SimpleNamespace(
        director_stage=DirectorStageResult(
            reasoning="候选登场。",
            materials=[_material(draft)],
        )
    )

    assert promote_staged_director_npc_profile(
        pending,
        turn_index=3,
        stores=stores,
        used_names={"林澈"},
    ) == []
    with stores.npc_profile as store:
        assert store.list_all() == []
