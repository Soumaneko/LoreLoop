import shutil
import sqlite3
from contextlib import closing

import pytest
from app.domain.current_state.schemas import CurrentState, PlayerState, SceneState
from app.domain.world_setting.schemas import WorldSetting
from app.runtime.campaign_migration import (
    ensure_campaign_database,
    validate_campaign_database,
)
from app.runtime.paths import CampaignPaths
from app.runtime.uow import CampaignUnitOfWork


def _paths(tmp_path, name="save"):
    return CampaignPaths.from_data_dir(tmp_path / name)


def _downgrade_world_setting_to_v12(paths):
    with CampaignUnitOfWork(paths) as uow:
        uow.world_setting.save(WorldSetting(
            kind="location", name="暴风王国", summary="东部王国的王城。",
            public_facts=["王城由石墙环绕。"], created_turn=0, hit_count=3,
        ))
    with closing(sqlite3.connect(paths.campaign_db)) as conn, conn:
        conn.execute("ALTER TABLE world_settings DROP COLUMN aliases_json")
        conn.execute(
            "UPDATE schema_versions SET version=12 WHERE component='world_setting'"
        )


def _world_setting_version(connection):
    return connection.execute(
        "SELECT version FROM schema_versions WHERE component='world_setting'"
    ).fetchone()[0]


def _world_setting_columns(connection):
    return {
        row[1] for row in connection.execute("PRAGMA table_info(world_settings)")
    }


def test_created_empty_save_has_all_schemas(tmp_path):
    paths = _paths(tmp_path)
    assert ensure_campaign_database(paths) == "created"
    assert paths.campaign_db.is_file()
    with CampaignUnitOfWork(paths) as uow:
        statements = []
        uow._get_conn().set_trace_callback(statements.append)
        assert uow.current_state.load() is None
        assert uow.continuity.list_active() == []
        assert uow.confirmed_history.turn_count() == 0
        assert uow.npc_profile.list_all() == []
        assert uow.world_setting.list_all() == []
        assert uow.director_event.list_all() == []
        assert uow.director_npc.list_all() == []
        assert not any(
            sql.lstrip().upper().startswith(("CREATE", "ALTER", "INSERT", "UPDATE", "DELETE"))
            for sql in statements
        )
    with CampaignUnitOfWork(paths, write=True) as uow:
        uow.current_state.save(CurrentState(
            scene=SceneState(scene_id="fresh", location="新房"),
            player=PlayerState(name="旅人"),
        ))
    assert ensure_campaign_database(paths) == "validated"
    with CampaignUnitOfWork(paths) as uow:
        assert uow.current_state.load().scene.location == "新房"


def test_initialization_failure_cleans_temp_database(tmp_path, monkeypatch):
    paths = _paths(tmp_path)
    paths.data_dir.mkdir(parents=True)

    from app.runtime import campaign_migration

    def boom(conn):
        raise RuntimeError("injected bootstrap failure")

    monkeypatch.setattr(campaign_migration, "_build_campaign_schema", boom)
    with pytest.raises(RuntimeError, match="injected bootstrap failure"):
        ensure_campaign_database(paths)

    assert list(paths.data_dir.glob("campaign.db.*.tmp")) == []


def test_old_world_setting_database_is_upgraded_when_opened(tmp_path):
    paths = _paths(tmp_path)
    assert ensure_campaign_database(paths) == "created"
    _downgrade_world_setting_to_v12(paths)

    assert ensure_campaign_database(paths) == "validated"

    with CampaignUnitOfWork(paths) as uow:
        [setting] = uow.world_setting.list_all()
        assert setting.name == "暴风王国"
        assert setting.public_facts == ["王城由石墙环绕。"]
        assert setting.hit_count == 3
        assert setting.aliases == []
        assert _world_setting_version(uow._get_conn()) == 13
        assert "aliases_json" in _world_setting_columns(uow._get_conn())


def test_read_only_validation_accepts_old_world_setting_but_rejects_newer(tmp_path):
    paths = _paths(tmp_path)
    assert ensure_campaign_database(paths) == "created"
    _downgrade_world_setting_to_v12(paths)

    validate_campaign_database(paths.campaign_db)

    with closing(sqlite3.connect(paths.campaign_db)) as conn, conn:
        assert _world_setting_version(conn) == 12
        assert "aliases_json" not in _world_setting_columns(conn)
        conn.execute(
            "UPDATE schema_versions SET version=14 WHERE component='world_setting'"
        )
    with pytest.raises(RuntimeError, match="world_setting"):
        validate_campaign_database(paths.campaign_db)


def test_failed_campaign_validation_leaves_legacy_setting_table_unchanged(tmp_path):
    paths = _paths(tmp_path)
    ensure_campaign_database(paths)
    _downgrade_world_setting_to_v12(paths)
    with closing(sqlite3.connect(paths.campaign_db)) as conn, conn:
        conn.execute("UPDATE schema_versions SET version=99 WHERE component='npc_profile'")

    with pytest.raises(RuntimeError, match="npc_profile"):
        ensure_campaign_database(paths)

    with closing(sqlite3.connect(paths.campaign_db)) as conn:
        assert _world_setting_version(conn) == 12
        assert "aliases_json" not in _world_setting_columns(conn)


def test_undo_snapshot_restore_upgrades_old_world_setting_database(tmp_path):
    from app.runtime.snapshots import install_snapshot

    paths = _paths(tmp_path)
    assert ensure_campaign_database(paths) == "created"
    _downgrade_world_setting_to_v12(paths)

    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    shutil.copy2(paths.campaign_db, snapshot / "campaign.db")
    (snapshot / "manifest.json").write_text(
        '{"files": ["campaign.db"]}', encoding="utf-8"
    )

    install_snapshot(paths.data_dir, snapshot)

    with CampaignUnitOfWork(paths) as uow:
        [setting] = uow.world_setting.list_all()
        assert setting.name == "暴风王国"
        assert setting.aliases == []
        assert _world_setting_version(uow._get_conn()) == 13
