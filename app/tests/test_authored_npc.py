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
from app.graph.confirmation_helpers import prepare_used_npc_profiles
from app.graph.confirmation_state import ConfirmationState
from app.runtime.paths import CampaignPaths
from app.runtime.uow import CampaignUnitOfWork
from app.tests.factories.director import make_current_state, make_director_npc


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
    presence: Literal["appeared", "mentioned_only"] | None,
    director_usages: list[str],
):
    return SceneWriterResult(
        scene_text=scene_text,
        npc_usages=[NPCUsage(
            name="林澈", surfaces=["医生"], presence=presence,
        )] if presence else [],
        director_usages=director_usages,
        npc_usages_text_hash=hashlib.sha256(
            scene_text.encode("utf-8")
        ).hexdigest(),
    )


def _prepare(tmp_path, draft, material, scene_result, scene_text):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    with stores.director_npc as store:
        store.save(draft)
    pending = SimpleNamespace(
        director_stage=DirectorStageResult(
            reasoning="安排候场人物登场。",
            materials=[material],
        )
    )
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


def test_legacy_prepared_flag_is_discarded():
    draft = make_director_npc()
    for model in (draft, draft.private_view()):
        data = model.model_dump(mode="json")
        assert "authored_prepared" not in data
        for flag in (True, False):
            loaded = type(model).model_validate({**data, "authored_prepared": flag})
            assert loaded.model_dump(mode="json") == data


@pytest.mark.parametrize(
    "presence,used_material,expected",
    [
        ("appeared", True, True),
        ("mentioned_only", False, True),
        (None, True, True),
        (None, False, False),
    ],
)
def test_prepared_npc_promotes_on_either_receipt(
    tmp_path, presence, used_material, expected,
):
    draft = make_director_npc()
    scene_text = "林澈走进屋内。" if presence != "mentioned_only" else "有人提起林澈。"
    result = _scene_result(
        scene_text, presence=presence,
        director_usages=[draft.draft_id] if used_material else [],
    )
    stores, prepared_ids, drafts = _prepare(
        tmp_path, draft, _material(draft), result, scene_text,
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
    draft = make_director_npc()
    edited_text = "有人提起林澈，但没有人进屋。"
    scene_result = _scene_result(
        "林澈走进屋内。", presence="appeared", director_usages=[draft.draft_id],
    )
    stores, prepared_ids, drafts = _prepare(
        tmp_path, draft, _material(draft), scene_result, edited_text,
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


def test_event_receipt_alone_does_not_promote_actors(tmp_path):
    draft = make_director_npc()
    event = DirectorStageMaterial(
        kind="event", resource_id="event_1", payload={"actors": [draft.name]},
    )
    result = _scene_result(
        "诊所门前排起长队。", presence=None, director_usages=[event.resource_id],
    )
    stores, _, _ = _prepare(tmp_path, draft, event, result, result.scene_text)
    with stores.npc_profile as store:
        assert store.list_all() == []
