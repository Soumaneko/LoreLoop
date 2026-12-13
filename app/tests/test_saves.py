from app.domain.director_event.selector import hidden_fact_id
from app.runtime.settings import CampaignRules
from app.tests.factories.domains import make_pending_turn
from app.core.client_error import ClientValidationError
import json
import os
import threading
import zipfile
from pathlib import Path
import pytest
from app.domain.core_memory import InitConfig, build_initial_current_state
from app.domain.current_state import PlayerState, make_default_state
from app.domain.plot_outline.schemas import PlotOutlineResult
from app.domain.scene_writer.schemas import SceneWriterResult
from app.runtime.app_paths import APP_PATHS
from app.runtime.paths import (
    ACTIVE_SAVE_FILE,
    APP_CONFIG_DIR,
    CampaignPaths,
    SAVES_DIR,
    validate_save_name,
)
from app.runtime.saves import SaveManager
from app.runtime.session import CampaignRuntime, PendingOpening, PendingTurn
from app.runtime.turn_history import CampaignHistory


@pytest.mark.parametrize("preset_id", ["fantasy", "wuxia", "xianxia"])
def test_bundled_opening_is_complete_and_each_creation_is_isolated(
    campaign_runtime, tmp_path, preset_id,
):
    from app.domain.world_setting.schemas import setting_appears_in_text
    from app.domain.core_memory import build_core_memory
    from app.runtime.player_state import load_player_state
    from app.runtime.opening_presets import opening_preset
    from app.runtime.settings import save_difficulty

    runtime = campaign_runtime
    manager = SaveManager(tmp_path / "preset#%20saves", runtime=runtime)
    original_id = manager.create("现有旅程").save_id
    save_difficulty({"difficulty": "简单"})
    preset, _ = opening_preset(preset_id)
    source = json.loads((Path(__file__).resolve().parents[2] / "scripts" / "opening_presets"
                         / f"{preset_id}.json").read_text(encoding="utf-8"))
    first = manager.create("", preset_id=preset_id)
    second = manager.create("", preset_id=preset_id)
    assert first.save_id != second.save_id
    assert (first.name, second.name) == (preset["name"], preset["name"] + " 2")
    assert manager.active_id == original_id

    manager.switch(first.save_id)
    assert load_player_state()["difficulty"] == "简单"
    record = runtime.initialization.load()
    assert record.phase == "completed" and record.foundation is not None
    assert record.config.model_dump() == InitConfig.model_validate(source["config"]).model_dump()
    assert record.campaign_setup.model_dump() == source["campaign_setup"]
    assert record.foundation.model_dump() == source["foundation"]
    assert record.fingerprint.strip()
    assert runtime.stores.core_memory.load() == record.core_memory
    assert record.core_memory == build_core_memory(record.config, record.campaign_setup)
    assert record.core_memory.items
    current = runtime.stores.current_state.load()
    assert current.player.name == record.config.protagonist_name
    assert current.resources.money == source["opening_state"].get("resources", {}).get(
        "money", record.foundation.initial_resources.money,
    )
    assert current.resources.inventory == record.foundation.initial_resources.inventory
    for key, fields in source["opening_state"].items():
        assert all(current.model_dump()[key][field] == value for field, value in fields.items())
    settings = runtime.stores.world_setting.list_all()
    assert {setting.name: {
        "kind": setting.kind, "name": setting.name, "summary": setting.summary,
        "public_facts": setting.public_facts, "hidden_facts": setting.hidden_facts,
    } for setting in settings} == {
        setting["name"]: setting for setting in source["settings"]
    }
    text = source["opening_scene"]["scene_text"]
    for setting in settings:
        assert setting.hit_count == int(setting_appears_in_text(setting.name, text.casefold()))
    with runtime.uow() as uow, uow.transaction(immediate=False) as connection:
        confirmation = connection.execute(
            "SELECT kind, turn_index, scene_text, initialization_fingerprint FROM turn_confirmations"
        ).fetchone()
        assert tuple(confirmation) == ("opening", 0, text, record.fingerprint)
        assert [d.text for d in uow.confirmed_history.documents_for_turn(0)
                if d.source_type == "scene_paragraph"] == text.split("\n\n")
        summary, = uow.scene_summary.get_recent()
        assert (summary.turn_start, summary.turn_end, summary.content) == (0, 0, source["opening_summary"])
        setting_ids_by_name = {setting.name: setting.setting_id for setting in settings}
        profiles = uow.npc_profile.list_all()
        drafts = uow.director_npc.list_all()
        events = uow.director_event.list_all()
        assert {profile.name: (
            profile.role, profile.disclosure_level, profile.created_turn,
            profile.introduced_turn, profile.source_setting_ids,
        ) for profile in profiles} == {
            item["name"]: (
                item.get("role"), item.get("disclosure_level", "remote"), 0,
                0, [setting_ids_by_name[name] for name in item.get("source_setting_ids", [])],
            ) for item in source["npcs"]
        }
        assert {draft.name: (
            draft.role, draft.status, draft.created_turn, draft.source_setting_ids,
        ) for draft in drafts} == {
            item["name"]: (
                item["role"], "prepared", 0,
                [setting_ids_by_name[name] for name in item.get("source_setting_ids", [])],
            ) for item in source["director_npcs"]
        }
        actor_ids_by_name = {
            **{profile.name: profile.npc_id for profile in profiles},
            **{draft.name: draft.draft_id for draft in drafts},
        }
        def expected_fact_ids(item):
            if item.get("stage") != "hidden":
                return item["source_setting_fact_ids"]
            setting = next(s for s in settings if s.name == item["source_setting_ids"][0])
            return [hidden_fact_id(text) for i, text in enumerate(
                setting.hidden_facts, start=len(setting.public_facts) + 1
            ) if f"fact_{i}" in item["source_setting_fact_ids"]]

        assert {event.title: (
            event.stage, event.created_turn, event.source_setting_ids,
            event.source_setting_fact_ids,
            [(actor.name, actor.ref.kind, actor.ref.resource_id) for actor in event.actors],
        ) for event in events} == {
            item["title"]: (
                "staged" if item.get("stage") == "hidden" else item.get("stage", "staged"), 0,
                [setting_ids_by_name[name] for name in item.get("source_setting_ids", [])],
                expected_fact_ids(item),
                [(name, "npc", actor_ids_by_name[name]) for name in dict.fromkeys(item.get("actors", []))],
            ) for item in source["director_events"]
        }
    assert not runtime.operations.list()
    state = load_player_state()
    assert state["needs_init"] is False
    assert state["initialization"]["phase"] == "completed"
    assert state["pending"] == []
    turn, = state["history"]
    assert (turn["turn_index"], turn["user_input"], turn["scene_text"]) == (0, "", preset["opening"])
    assert turn["closing_prompt"] == source["opening_scene"]["closing_prompt"]
    assert turn["action_preview"] == source["opening_action_preview"]
    assert not runtime.history.pending_records()
    assert runtime.history.status()["can_undo"] is False
    with pytest.raises(ValueError, match="No confirmed turn"):
        runtime.undo()

    setting = settings[0]
    with runtime.uow(write=True) as uow:
        uow.world_setting.record_mention(setting.setting_id)
    manager.switch(second.save_id)
    assert runtime.stores.world_setting.get_by_id(setting.setting_id).hit_count == setting.hit_count
    assert load_player_state()["history"] == [turn]
    manager.switch(first.save_id)
    assert runtime.stores.world_setting.get_by_id(setting.setting_id).hit_count == setting.hit_count + 1
    manager.switch(original_id)
    assert runtime.initialization.load() is None
    assert not runtime.pending_openings.values()


def test_compile_and_import_preset_with_authored_assets(campaign_runtime, tmp_path):
    from app.runtime.player_state import load_player_state
    from scripts.build_opening_presets import build_preset

    source = json.loads(
        (Path(__file__).resolve().parents[2] / "scripts/opening_presets/fantasy.json").read_text(encoding="utf-8")
    )
    source["npcs"] = [{
        "name": "艾拉",
        "aliases": ["药师"],
        "role": "精灵药师",
        "hidden_secret": "她认得私账上的签名。",
        "disclosure_level": "face_to_face",
        "last_scene_summary": "邀莱恩去桦树林采药。",
        "source_setting_ids": ["蓝月潮"],
    }]
    source["director_npcs"] = [{
        "name": "罗文",
        "role": "货栈伙计",
        "core_motivation": "守住货栈的差事。",
        "hidden_secret": "他知道私账藏在哪里。",
        "conflict_style": "先问清原委。",
        "social_style": "只说亲眼见过的事。",
        "personality_trait": "谨慎",
        "appearance": "穿灰布短褂。",
        "source_setting_ids": ["冒险者公会"],
    }]
    selected_fact = hidden_fact_id(next(
        s["hidden_facts"][0] for s in source["settings"] if s["name"] == "冒险者公会"
    ))
    source["director_events"] = [{
        "title": "核对货单",
        "subject": "罗文",
        "conflict_core": "罗文要调换账目以保住差事，与核对货单的主角正面相撞。",
        "entry_point": "下一回合，罗文把涂改过的货单推到柜台上。",
        "active_obstacles": ["柜台上货单被撕去一角。", "罗文坚持先核对旧账。"],
        "current_situation": [{"fact": "货单上有一处被涂改。"}],
        "stakes_and_resolution": {
            "resolution_criteria": "查清被调换的账目",
            "player_rewards": "拿回原始货单与罗文的证词",
            "failure_or_ignore_impact": "原始货单被罗文带走保管",
        },
        "actors": ["艾拉", "罗文"],
        "source_setting_ids": ["冒险者公会"],
        "source_setting_fact_ids": [selected_fact],
        "duration_phases": 9,
    }]
    source["opening_continuity"] = [{
        "item": {
            "kind": "open_thread", "subject": "艾拉的采药邀约",
            "premise": "艾拉打听上午顺路进低语桦林搭伴的人手。",
        },
        "reason": "开篇时艾拉正在集市打听同行同伴。",
        "evidence_paragraphs": [4],
    }]

    manager = SaveManager(tmp_path / "authored-saves", runtime=campaign_runtime)
    archive = tmp_path / "authored.zip"
    build_preset(source, manager, archive)
    imported = manager.import_from(archive, "含资产的预设")
    manager.switch(imported.save_id)
    with campaign_runtime.uow() as uow:
        current = uow.current_state.load()
        settings = {setting.name: setting.setting_id for setting in uow.world_setting.list_all()}
        profile, = uow.npc_profile.list_all()
        draft, = uow.director_npc.list_prepared()
        event, = uow.director_event.list_active()
        item, = uow.continuity.list_active()
        log, = uow.continuity.logs_for_item(item.id)
    assert profile.name == "艾拉"
    assert profile.aliases == ["药师"]
    assert profile.hidden_secret == source["npcs"][0]["hidden_secret"]
    assert profile.created_turn == profile.introduced_turn == profile.last_scene_turn == 0
    assert profile.source_scene_ids == [current.scene.scene_id]
    assert profile.source_setting_ids == [settings["蓝月潮"]]
    assert draft.name == "罗文" and draft.status == "prepared" and draft.created_turn == 0
    assert draft.source_setting_ids == [settings["冒险者公会"]]
    assert event.stage == "staged" and event.created_turn == 0
    assert event.deadline_clock == current.world_clock.advance_phase(9)
    assert event.source_setting_ids == [settings["冒险者公会"]]
    assert event.source_setting_fact_ids == [selected_fact]
    assert [(actor.name, actor.ref.kind, actor.ref.resource_id) for actor in event.actors] == [
        ("艾拉", "npc", profile.npc_id), ("罗文", "npc", draft.draft_id),
    ]
    assert log.turn_index == 0 and [entry.evidence_id for entry in log.evidence] == ["turn_0_p004"]
    state = load_player_state()
    highlight = next(item for item in state["highlights"] if item["surface"] == "艾拉")
    assert highlight["profile"]["last_scene_summary"] == source["npcs"][0]["last_scene_summary"]
    assert "hidden_secret" not in highlight["profile"]
    assert all(item["surface"] != "罗文" for item in state["highlights"])
    copied = manager.copy(imported.save_id)
    manager.switch(copied.save_id)
    with campaign_runtime.uow() as uow:
        assert uow.npc_profile.list_all() == [profile]
        assert uow.director_npc.list_prepared() == [draft]
        assert uow.director_event.list_active() == [event]


def test_preset_creation_rejection_preserves_existing_saves(campaign_runtime, tmp_path, monkeypatch):
    from app.runtime import saves
    manager = SaveManager(tmp_path / "saves", runtime=campaign_runtime)
    existing = manager.create("现有旅程")
    before = manager.payload()
    with pytest.raises(ClientValidationError, match="预设不存在"):
        manager.create("", preset_id="../fantasy")
    with pytest.raises(ClientValidationError, match="已存在"):
        manager.create(existing.name, preset_id="fantasy")
    def reject_archive(*_args):
        raise OSError("preset could not be read")
    monkeypatch.setattr(saves, "extract_archive", reject_archive)
    with pytest.raises(OSError, match="preset could not be read"):
        manager.create("新的预设副本", preset_id="fantasy")
    assert manager.payload() == before
    assert not list(manager.root.glob(".import-*"))


def _pending_turn(
    *,
    turn_id: str,
    group_id: str,
    version_index: int,
    state_before,
) -> PendingTurn:
    return make_pending_turn(
        turn_id=turn_id,
        group_id=group_id,
        version_index=version_index,
        user_input="推开门",
        max_chars=900,
        experience_mode="player",
        state_before=state_before,
        outline=PlotOutlineResult(
            scene_stopping_point="门被推开。",
        ),
        scene_result=SceneWriterResult(scene_text=f"待确认版本 {version_index}"),
        turn_index=1,
    )


@pytest.mark.parametrize("legacy", [False, True])
def test_pending_scene_edit_survives_runtime_restart(tmp_path, legacy):
    import sqlite3

    from app.domain.npc_profile.schemas import NPCProfile

    paths = CampaignPaths.from_data_dir(tmp_path / "pending-edit")
    runtime = CampaignRuntime("pending-edit", paths=paths, max_workers=1)
    try:
        pending = _pending_turn(
            turn_id="turn-1",
            group_id="group-1",
            version_index=1,
            state_before=make_default_state(),
        )
        runtime.pending_turns.add(pending)

        edited = runtime.save_pending_scene_edit("turn-1", "玩家保存的正文")

        assert edited == {
            "turn_id": "turn-1",
            "scene_text": "待确认版本 1",
            "saved_scene_text": "玩家保存的正文",
        }
        if legacy:
            payload = json.loads(runtime.history.get_transaction("turn-1")["payload_json"])
            del payload["rules"]
            payload.update(difficulty="普通", max_chars=900, experience_mode="player")
            for state_data in (payload["state_before"], payload["context"]["current_state"]):
                state_data["scene"]["participants"] = [{"name": "加里克", "attitude_to_player": "熟络亲近"}]
            payload["context"]["npc_profiles"] = [{
                "name": "加里克", "attitude_to_player": "熟络亲近", "role": "联络人",
            }]
            runtime.history.save_pending(turn_id="turn-1", kind="turn", group_id="group-1",
                                         turn_index=1, payload=payload)
            profile = NPCProfile(name="加里克", role="联络人")
            runtime.stores.npc_profile.upsert(profile)
            runtime.stores.current_state.save(pending.state_before)
            with sqlite3.connect(paths.campaign_db) as connection:
                connection.execute("UPDATE current_state SET state_json=?", (json.dumps(payload["state_before"]),))
                connection.execute(
                    "UPDATE npc_profiles SET profile_json=? WHERE id=?",
                    (json.dumps({**profile.model_dump(), "attitude_to_player": "熟络亲近"}), profile.npc_id),
                )
    finally:
        runtime.close()

    restarted = CampaignRuntime("pending-edit", paths=paths, max_workers=1)
    try:
        restored = restarted.pending_turns.get("turn-1")
        assert restored is not None
        assert restored.rules == pending.rules
        if legacy:
            assert restored.state_before.scene.participant_names == ["加里克"]
            assert restored.context.current_state == restored.state_before
            assert restored.context.npc_profiles[0].role == "联络人"
            assert "attitude_to_player" not in restored.context.model_dump_json()
            assert restarted.stores.current_state.load() == restored.state_before
            loaded_profile = restarted.stores.npc_profile.get_by_name("加里克")
            assert loaded_profile.role == "联络人"
            assert "attitude_to_player" not in loaded_profile.model_dump()
        assert restored.original_scene_text == "待确认版本 1"
        assert restored.scene_result.scene_text == "玩家保存的正文"

        original = restarted.save_pending_scene_edit("turn-1", None)

        assert original["scene_text"] == "待确认版本 1"
        assert original["saved_scene_text"] is None
        assert restored.original_scene_text is None
        assert restored.scene_result.scene_text == "待确认版本 1"
    finally:
        restarted.close()


@pytest.mark.parametrize(
    "name",
    ["", " ", ".", "..", ".hidden", "../escape", "a/b", "a\\b", "bad\0name"],
)
def test_validate_save_name_rejects_unsafe_display_names(name):
    with pytest.raises(ValueError):
        validate_save_name(name)


def test_default_runtime_paths_are_under_user_data_root():
    assert SAVES_DIR == APP_PATHS.data_root / "saves"
    assert APP_CONFIG_DIR == APP_PATHS.data_root / "config"
    assert ACTIVE_SAVE_FILE == APP_PATHS.data_root / "config" / "active_save"


def test_save_manager_creates_lists_switches_and_isolates_state(tmp_path, monkeypatch):
    from app.runtime import session, settings

    root = tmp_path / "saves"
    runtime = CampaignRuntime(
        "default",
        paths=CampaignPaths.from_data_dir(root / "default"),
        max_workers=1,
    )
    manager = SaveManager(root, runtime=runtime)
    monkeypatch.setattr(session, "_default_runtime", runtime)
    try:
        alpha = manager.create("alpha")
        assert alpha.active is True
        assert settings.current_rules() == CampaignRules()
        settings.save_difficulty({"difficulty": "普通"})
        settings.save_dice_display({"dice_display": "full"})
        settings.save_max_chars({"max_chars": 2400})
        settings.save_canon_validation({"enabled": True})
        settings.save_experience_mode({"experience_mode": "creator"})
        configured = settings.current_rules()
        assert not (runtime.paths.data_dir / "settings.json").exists()
        with runtime.stores.current_state as store:
            store.save(
                make_default_state().model_copy(
                    update={"player": PlayerState(name="Alpha")}
                )
            )

        beta = manager.create("beta")
        assert beta.active is True
        assert settings.current_rules() == configured
        assert not (runtime.paths.data_dir / "settings.json").exists()
        with runtime.stores.current_state as store:
            store.save(
                make_default_state().model_copy(
                    update={"player": PlayerState(name="Beta")}
                )
            )

        manager.switch(alpha.save_id)
        assert settings.current_rules() == configured
        settings.save_difficulty({"difficulty": "简单"})
        updated = settings.current_rules()
        assert updated.difficulty == "简单"
        with runtime.stores.current_state as store:
            assert store.load().player.name == "Alpha"

        assert manager.active_file.read_text(encoding="utf-8") == alpha.save_id
        assert [save.name for save in manager.list()] == ["alpha", "beta"]
        assert manager.payload()["active"] == alpha.save_id
        manager.delete(alpha.save_id, confirmation_name="alpha", replacement_save_id=beta.save_id)
        assert settings.current_rules() == updated
        manager.create("gamma")
        assert settings.current_rules().difficulty == "简单"
    finally:
        runtime.close()

def test_create_inactive_save_has_both_databases(tmp_path):
    root = tmp_path / "saves"
    runtime = CampaignRuntime(
        "default",
        paths=CampaignPaths.from_data_dir(root / "default"),
        max_workers=1,
    )
    manager = SaveManager(root, runtime=runtime)
    try:
        manager.create("active")
        save = manager.create("inactive", activate=False)
        assert save.active is False
        paths = CampaignPaths.from_data_dir(root / save.save_id)
        assert paths.campaign_db.is_file()
        assert paths.control_db.is_file()
        # The control DB must be a valid control DB, not merely a zero-byte file.
        from app.runtime.turn_history import ensure_control_database

        assert ensure_control_database(paths) == "validated"
    finally:
        runtime.close()


def test_switch_preserves_and_restores_pending_turn_variants(tmp_path):
    root = tmp_path / "saves"
    runtime = CampaignRuntime(
        "default",
        paths=CampaignPaths.from_data_dir(root / "default"),
        max_workers=1,
    )
    manager = SaveManager(root, runtime=runtime)
    try:
        original_id = manager.create("original").save_id
        other = manager.create("other", activate=False)
        state_before = make_default_state()
        runtime.pending_turns.add(_pending_turn(
            turn_id="turn-v1",
            group_id="group-1",
            version_index=1,
            state_before=state_before,
        ))
        runtime.pending_turns.add(_pending_turn(
            turn_id="turn-v2",
            group_id="group-1",
            version_index=2,
            state_before=state_before,
        ))

        runtime.save_pending_scene_edit("turn-v2", "玩家编辑的版本 2")
        copied = manager.copy(original_id)
        manager.switch(other.save_id)
        assert runtime.campaign_id == other.save_id
        assert runtime.pending_turns.values() == []
        source_history = CampaignHistory(root / original_id)
        assert [
            record["status"] for record in source_history.pending_records()
        ] == ["awaiting_confirm", "awaiting_confirm"]
        archive = tmp_path / "pending.zip"
        manager.export_to(original_id, archive)
        imported = manager.import_from(archive, "导入草稿")

        for save_id in (original_id, copied.save_id, imported.save_id):
            manager.switch(save_id)
            restored = runtime.pending_turns.variants("group-1")
            assert [pending.turn_id for pending in restored] == ["turn-v1", "turn-v2"]
            assert [pending.version_index for pending in restored] == [1, 2]
            assert [pending.scene_result.scene_text for pending in restored] == [
                "待确认版本 1", "玩家编辑的版本 2",
            ]
            assert restored[1].original_scene_text == "待确认版本 2"
            assert restored[0].context.user_input == "推开门"
            runtime.save_pending_scene_edit("turn-v1", "副本仍可编辑")
    finally:
        runtime.close()


def test_create_and_activate_preserves_pending_opening_in_source_save(tmp_path):
    root = tmp_path / "saves"
    runtime = CampaignRuntime(
        "default",
        paths=CampaignPaths.from_data_dir(root / "default"),
        max_workers=1,
    )
    manager = SaveManager(root, runtime=runtime)
    try:
        original_id = manager.create("original").save_id
        config = InitConfig(
            world_name="泰瑞大陆",
            world_style="奇幻",
            ability_system="魔法",
            protagonist_name="莱尔",
            story_expectation="探索世界。",
        )
        runtime.pending_openings.add(PendingOpening(
            turn_id="opening-1",
            group_id="opening-1",
            version_index=1,
            initialization_fingerprint="fingerprint-1",
            config=config,
            rules=CampaignRules(experience_mode="player"),
            current_state=build_initial_current_state(
                config,
                location="泰瑞大陆",
                currency_unit="金币",
            ),
            scene_result=SceneWriterResult(scene_text="待确认的开场。"),
        ))

        form = {"version": 4, "stage": "config", "form": {"world_name": "未填完的世界"}}
        runtime.paths.initialization_draft_json.write_text(json.dumps(form), encoding="utf-8")
        copied = manager.copy(original_id)
        archive = tmp_path / "opening.zip"
        manager.export_to(original_id, archive)
        imported = manager.import_from(archive, "开场副本")
        created = manager.create("另一段旅程")
        assert created.active is True
        assert runtime.pending_openings.values() == []
        for save_id in (original_id, copied.save_id, imported.save_id):
            manager.switch(save_id)
            restored = runtime.pending_openings.get("opening-1")
            assert restored is not None
            assert restored.scene_result.scene_text == "待确认的开场。"
            assert json.loads(runtime.paths.initialization_draft_json.read_text(encoding="utf-8")) == form
    finally:
        runtime.close()


def test_create_does_not_leave_directory_when_operation_is_active(tmp_path):
    root = tmp_path / "saves"
    runtime = CampaignRuntime(
        "default",
        paths=CampaignPaths.from_data_dir(root / "default"),
        max_workers=1,
    )
    manager = SaveManager(root, runtime=runtime)
    manager.create("active")
    started = threading.Event()
    release = threading.Event()

    def stream():
        started.set()
        assert release.wait(timeout=2)
        yield {"step": "finished", "data": {}}

    try:
        operation_id = runtime.operations.submit_stream("generation", stream)
        assert started.wait(timeout=2)
        with pytest.raises(ClientValidationError, match="active operation"):
            manager.create("should-not-exist")
        assert [save.name for save in manager.list()] == ["active"]
        release.set()
        runtime.operations.wait(operation_id, timeout=2)
    finally:
        release.set()
        runtime.close()


def test_save_manager_ignores_hidden_directories_and_symlinks(tmp_path):
    root = tmp_path / "saves"
    runtime = CampaignRuntime(
        "default",
        paths=CampaignPaths.from_data_dir(root / "default"),
        max_workers=1,
    )
    manager = SaveManager(root, runtime=runtime)
    try:
        (root / ".internal").mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        (root / "linked").symlink_to(outside, target_is_directory=True)

        assert manager.payload() == {"active": None, "saves": []}
        with pytest.raises(ValueError, match="canonical UUID"):
            manager.switch("linked")
    finally:
        runtime.close()


def test_first_import_rolls_back_if_activation_fails_and_can_be_retried(
    campaign_runtime, tmp_path, monkeypatch,
):
    from app.runtime.opening_presets import opening_preset

    manager = SaveManager(tmp_path / "empty-library", runtime=campaign_runtime)
    _, archive = opening_preset("fantasy")

    def cannot_open(*_args):
        raise OSError("campaign could not open")

    with monkeypatch.context() as patch:
        patch.setattr(campaign_runtime, "reconfigure", cannot_open)
        with pytest.raises(OSError, match="campaign could not open"):
            manager.import_from(archive, "导入旅程")

    assert manager.payload() == {"active": None, "saves": []}
    assert not list(manager.root.iterdir())
    imported = manager.import_from(archive, "导入旅程")
    assert imported.active
    assert manager.payload() == {"active": imported.save_id, "saves": [imported.as_dict()]}
    assert campaign_runtime.initialization.load().phase == "completed"


def test_rename_copy_export_import_and_delete_are_identity_safe(tmp_path, monkeypatch):
    from app.runtime import session, settings

    root = tmp_path / "saves"
    runtime = CampaignRuntime(
        "bootstrap",
        paths=CampaignPaths.from_data_dir(tmp_path / "bootstrap"),
        max_workers=1,
    )
    manager = SaveManager(root, runtime=runtime)
    monkeypatch.setattr(session, "_default_runtime", runtime)
    try:
        original = manager.create("原始旅程")
        original_dir = root / original.save_id
        (original_dir / "settings.json").write_text(
            '{"difficulty":"简单","dice_display":"full"}', encoding="utf-8"
        )
        settings.save_difficulty({"difficulty": "普通"})
        with runtime.stores.current_state as store:
            store.save(
                make_default_state().model_copy(
                    update={"player": PlayerState(name="甲")}
                )
            )

        pending = _pending_turn(
            turn_id="saved-turn", group_id="saved-group", version_index=1,
            state_before=runtime.stores.current_state.load(),
        )
        runtime.pending_turns.add(pending)
        runtime.begin_confirmation(pending, write_db=True, scene_text="已确认正文")
        with runtime.uow(write=True) as uow:
            with uow.transaction() as conn:
                uow.current_state.save(pending.state_before.model_copy(update={"player": PlayerState(name="乙")}))
                runtime.history.record_confirmation(conn, pending.turn_id, scene_text="已确认正文")
        runtime.complete_confirmation(pending)
        runtime.pending_turns.discard_group(pending.group_id)

        settings.save_difficulty({"difficulty": "简单"})
        copied = manager.copy(original.save_id)
        assert copied.name == "原始旅程 - 副本"
        assert copied.save_id != original.save_id
        assert (root / copied.save_id).is_dir()
        assert not (root / copied.save_id / "settings.json").exists()
        manager.switch(copied.save_id)
        assert settings.current_rules().difficulty == "简单"
        with runtime.stores.current_state as store:
            assert store.load().player.name == "乙"

        archive = tmp_path / "journey.zip"
        manager.export_to(copied.save_id, archive)
        with zipfile.ZipFile(archive, "a") as bundle:
            assert "save/settings.json" not in bundle.namelist()
            bundle.writestr("save/settings.json", '{"difficulty":"普通","dice_display":"full"}')
        settings.save_difficulty({"difficulty": "困难"})
        configured = settings.current_rules()
        imported = manager.import_from(archive, "导入旅程")
        assert imported.save_id not in {original.save_id, copied.save_id}
        assert imported.protagonist_name == "乙"
        manager.switch(imported.save_id)
        assert settings.current_rules() == configured
        assert not (runtime.paths.data_dir / "settings.json").exists()
        settings.save_experience_mode({"experience_mode": "creator"})
        configured = settings.current_rules()
        assert configured.difficulty == "困难"
        assert configured.dice_display == "outcome"
        runtime.undo()
        assert runtime.stores.current_state.load().player.name == "甲"
        runtime.redo()
        assert settings.current_rules() == configured
        assert runtime.stores.current_state.load().player.name == "乙"
        manager.switch(original.save_id)
        assert settings.current_rules() == configured
        assert runtime.stores.current_state.load().player.name == "乙"

        manager.delete(
            copied.save_id,
            confirmation_name=copied.name,
        )
        assert not (root / copied.save_id).exists()
        assert original_dir.is_dir()
        archive_before = archive.read_bytes()
        original_replace = os.replace
        def fail_export_install(source, destination):
            if destination == archive:
                raise PermissionError("export installation denied")
            return original_replace(source, destination)
        with monkeypatch.context() as patch:
            patch.setattr("app.runtime.saves.os.replace", fail_export_install)
            with pytest.raises(PermissionError, match="export installation"):
                manager.export_to(original.save_id, archive)
        assert archive.read_bytes() == archive_before
        assert runtime.stores.current_state.load().player.name == "乙"
        assert not list(tmp_path.glob(".journey.zip.*.tmp"))

    finally:
        runtime.close()


def test_delete_active_switches_to_explicit_replacement(tmp_path):
    root = tmp_path / "saves"
    runtime = CampaignRuntime(
        "bootstrap",
        paths=CampaignPaths.from_data_dir(tmp_path / "bootstrap"),
        max_workers=1,
    )
    manager = SaveManager(root, runtime=runtime)
    try:
        first = manager.create("第一份")
        second = manager.create("第二份", activate=False)

        manager.delete(
            first.save_id,
            confirmation_name="第一份",
            replacement_save_id=second.save_id,
        )

        assert manager.active_id == second.save_id
        assert manager.active_file.read_text(encoding="utf-8") == second.save_id
        assert [item.name for item in manager.list()] == ["第二份"]
    finally:
        runtime.close()
