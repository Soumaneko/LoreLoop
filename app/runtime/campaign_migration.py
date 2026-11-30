from __future__ import annotations

import os
import sqlite3
import uuid
from pathlib import Path

from app.domain.confirmed_history.store import ConfirmedHistoryStore
from app.domain.continuity.store import ContinuityStore
from app.domain.current_state.store import CurrentStateStore
from app.domain.director.log_store import RecentDirectorLogStore
from app.domain.director_event.store import DirectorEventStore
from app.domain.director_event.prepared import PreparedEvent
from app.domain.director_event.prepared_store import PreparedEventStore
from app.domain.director_event.creative_brief_store import EventCreativeDeckStore
from app.domain.director_npc.store import DirectorNPCStore
from app.domain.npc_profile.store import NPCProfileStore
from app.domain.scene_summary.store import SceneSummaryStore
from app.domain.short_term_memory.schemas import ShortTermMemoryStore
from app.domain.world_setting.store import WorldSettingStore
from app.runtime.sqlite import (
    OPTIONAL_SCHEMA_COMPONENTS,
    SUPPORTED_SCHEMA_VERSIONS,
    connect_sqlite,
)
from .paths import CampaignPaths
from .confirmation_store import ensure_confirmation_schema


def ensure_campaign_database(paths: CampaignPaths) -> str:
    """Open the current campaign database, or create a fresh one."""
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    if paths.campaign_db.exists():
        validate_campaign_database(paths.campaign_db)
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


_REQUIRED_BUSINESS_TABLES = (
    "turn_confirmations",
    "current_state",
    "continuity_items",
    "continuity_logs",
    "continuity_log_evidence",
    "continuity_processed_turns",
    "short_term_scenes",
    "scene_summaries",
    "scene_summary_meta",
    "history_turns",
    "history_documents",
    "npc_profiles",
    "npc_field_change_logs",
    "npc_field_change_evidence",
    "npc_field_change_processed_turns",
    "director_events",
    "director_npcs",
    "director_log",
    "world_settings",
)


def validate_campaign_database(path: Path) -> None:
    """Validate a concrete ``campaign.db`` file (reusable for restore staging).

    Phase 4 promotes the former private ``_validate`` so offline restore can
    validate a staged temporary copy with the same schema/foreign-key/quick_check
    contract as first-install migration.
    """
    conn = None
    try:
        conn = connect_sqlite(path)
        optional_present = set()
        for component, version in SUPPORTED_SCHEMA_VERSIONS.items():
            row = conn.execute(
                "SELECT version FROM schema_versions WHERE component = ?",
                (component,),
            ).fetchone()
            if row is None:
                if component in OPTIONAL_SCHEMA_COMPONENTS:
                    continue
                raise RuntimeError(
                    f"campaign.db is missing schema version for {component!r}"
                )
            if int(row["version"]) != version:
                raise RuntimeError(
                    f"campaign.db schema version for {component!r} is "
                    f"{row['version']}, expected {version}"
                )
            if component in OPTIONAL_SCHEMA_COMPONENTS:
                optional_present.add(component)
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        missing = [name for name in _REQUIRED_BUSINESS_TABLES if name not in tables]
        if missing:
            raise RuntimeError(
                "campaign.db is missing required business tables: "
                + ", ".join(sorted(missing))
            )
        has_prepared_events = "prepared_events" in tables
        if has_prepared_events != ("prepared_event" in optional_present):
            raise RuntimeError("campaign.db prepared_event table and schema version disagree")
        if has_prepared_events:
            for row in conn.execute("SELECT template_id, used_turn, used_event_id, template_json FROM prepared_events"):
                try:
                    template = PreparedEvent.model_validate_json(row["template_json"])
                except ValueError as exc:
                    raise RuntimeError("campaign.db contains an invalid prepared_event record") from exc
                if (template.template_id, template.used_turn, template.used_event_id) != (
                    row["template_id"], row["used_turn"], row["used_event_id"],
                ):
                    raise RuntimeError("campaign.db prepared_event record disagrees with its index")
        mismatches = conn.execute("PRAGMA foreign_key_check").fetchall()
        if mismatches:
            raise RuntimeError(
                f"campaign.db failed foreign key check ({len(mismatches)} rows)"
            )
        quick = conn.execute("PRAGMA quick_check").fetchone()
        if quick is None or str(quick[0]) != "ok":
            raise RuntimeError(
                f"campaign.db failed quick_check: {quick[0] if quick else 'no result'}"
            )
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
