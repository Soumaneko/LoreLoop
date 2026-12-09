from __future__ import annotations

from contextlib import closing
import os
import sqlite3
import uuid
from pathlib import Path

from app.domain.confirmed_history.store import ConfirmedHistoryStore
from app.domain.continuity.store import ContinuityStore
from app.domain.current_state.store import CurrentStateStore
from app.domain.director.log_store import RecentDirectorLogStore
from app.domain.director_event.store import DirectorEventStore
from app.domain.director_event.prepared_store import PreparedEventStore
from app.domain.director_event.creative_brief_store import EventCreativeDeckStore
from app.domain.director_npc.store import DirectorNPCStore
from app.domain.npc_profile.store import NPCProfileStore
from app.domain.scene_summary.store import SceneSummaryStore
from app.domain.short_term_memory.schemas import ShortTermMemoryStore
from app.domain.world_setting.store import WorldSettingStore
from app.runtime.sqlite import (
    LEGACY_WORLD_SETTING_SCHEMA_VERSION,
    SUPPORTED_SCHEMA_VERSIONS,
    connect_sqlite,
)
from .paths import CampaignPaths
from .confirmation_store import ensure_confirmation_schema


def ensure_campaign_database(paths: CampaignPaths) -> str:
    """Open the current campaign database, or create a fresh one."""
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    if paths.campaign_db.exists():
        prepare_existing_database(paths.campaign_db, check_foreign_keys=False)
        return "validated"
    _create_empty(paths)
    return "created"


def _build_campaign_schema(conn: sqlite3.Connection) -> None:
    CurrentStateStore(conn)
    ContinuityStore(conn)
    ShortTermMemoryStore(conn, max_items=5)
    SceneSummaryStore(conn)
    ConfirmedHistoryStore(conn)
    NPCProfileStore(conn)
    DirectorEventStore(conn)
    PreparedEventStore(conn)
    EventCreativeDeckStore(conn)
    DirectorNPCStore(conn)
    RecentDirectorLogStore(conn)
    WorldSettingStore(conn)
    ensure_confirmation_schema(conn)
    conn.commit()


def _install_campaign_db(paths: CampaignPaths) -> None:
    """Build ``campaign.db`` in a temporary file, validate, atomically install.

    Shared by first-install creation of an empty database. Any failure before
    ``os.replace`` removes the temporary file; a failure during replace cleans
    up and re-raises.
    """
    temporary = paths.data_dir / f"campaign.db.{uuid.uuid4().hex}.tmp"
    conn = None
    try:
        conn = connect_sqlite(temporary)
        _build_campaign_schema(conn)
        validate_campaign_database(temporary)
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.commit()
        _fsync_file(temporary)
    except BaseException:
        if conn is not None:
            conn.close()
        temporary.unlink(missing_ok=True)
        raise
    finally:
        if conn is not None:
            conn.close()
    try:
        os.replace(temporary, paths.campaign_db)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _create_empty(paths: CampaignPaths) -> None:
    _install_campaign_db(paths)


_OPTIONAL_STORES = {
    "prepared_event": ("prepared_events", PreparedEventStore),
    "event_creative_decks": ("event_creative_decks", EventCreativeDeckStore),
}


def prepare_existing_database(path: Path, *, check_foreign_keys: bool = True) -> None:
    missing, migrate_setting = _validate_database(path, check_foreign_keys=check_foreign_keys)
    if not missing and not migrate_setting:
        return
    try:
        with closing(connect_sqlite(path)) as conn:
            if migrate_setting:
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    WorldSettingStore(conn)
            for component in missing:
                conn.execute("BEGIN IMMEDIATE")
                _OPTIONAL_STORES[component][1](conn)
    except sqlite3.Error as exc:
        raise RuntimeError(str(exc)) from exc


def validate_campaign_database(path: Path) -> None:
    _validate_database(path, check_foreign_keys=True)


def _validate_database(path: Path, *, check_foreign_keys: bool) -> tuple[set[str], bool]:
    """Inspect without initializing or repairing the database under validation."""
    conn = None
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        versions = dict(conn.execute("SELECT component, version FROM schema_versions"))
        migrate_setting = False
        for component, expected in SUPPORTED_SCHEMA_VERSIONS.items():
            if component not in versions:
                if component in _OPTIONAL_STORES:
                    continue
                raise RuntimeError(
                    f"campaign.db is missing schema version for {component!r}"
                )
            version = int(versions[component])
            if component == "world_setting" and version == LEGACY_WORLD_SETTING_SCHEMA_VERSION:
                migrate_setting = True
            elif version != expected:
                raise RuntimeError(
                    f"campaign.db schema version for {component!r} is "
                    f"{versions[component]}, expected {expected}"
                )
        for component, (table, _) in _OPTIONAL_STORES.items():
            present = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            if bool(present) != (component in versions):
                raise RuntimeError(f"campaign.db {component} table and schema version disagree")
        if check_foreign_keys and conn.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("campaign.db failed foreign key check")
        quick = conn.execute("PRAGMA quick_check").fetchone()
        if quick is None or str(quick[0]) != "ok":
            raise RuntimeError(
                f"campaign.db failed quick_check: {quick[0] if quick else 'no result'}"
            )
        return _OPTIONAL_STORES.keys() - versions.keys(), migrate_setting
    except Exception as exc:
        # Normalize to RuntimeError for callers expecting it
        if isinstance(exc, RuntimeError):
            raise
        raise RuntimeError(str(exc)) from exc
    finally:
        if conn is not None:
            conn.close()


def _fsync_file(path: Path) -> None:
    with open(path, "r+b") as handle:
        os.fsync(handle.fileno())
