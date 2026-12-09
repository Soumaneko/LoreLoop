from __future__ import annotations

import json
import sqlite3

from app.core.text import normalize_compact_key
from app.runtime.sqlite import (
    LEGACY_WORLD_SETTING_SCHEMA_VERSION,
    WORLD_SETTING_SCHEMA_VERSION,
    ensure_column,
    ensure_schema_version,
    transaction,
)

from .schemas import WorldSetting, utc_now


class WorldSettingStore:
    def __init__(self, conn: sqlite3.Connection, *, owns_connection: bool = False, initialize: bool = True):
        self._conn = conn
        self._owns_connection = owns_connection
        if initialize:
            with transaction(self._conn):
                self._init_tables()

    def _current_schema_version(self) -> int | None:
        versions_table = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            ("schema_versions",),
        ).fetchone()
        if versions_table is None:
            return None
        row = self._conn.execute(
            "SELECT version FROM schema_versions WHERE component = ?",
            ("world_setting",),
        ).fetchone()
        return int(row["version"]) if row is not None else None

    def _init_tables(self) -> None:
        persisted_version = self._current_schema_version()
        if persisted_version not in {None, LEGACY_WORLD_SETTING_SCHEMA_VERSION, WORLD_SETTING_SCHEMA_VERSION}:
            raise RuntimeError(
                "Unsupported world_setting database schema: "
                f"expected {WORLD_SETTING_SCHEMA_VERSION}, got {persisted_version}"
            )
        migrating = persisted_version == LEGACY_WORLD_SETTING_SCHEMA_VERSION
        if migrating and self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='world_settings'"
        ).fetchone() is None:
            raise RuntimeError("campaign.db is missing the world_settings table")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS world_settings (
                setting_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                name TEXT NOT NULL,
                aliases_json TEXT NOT NULL DEFAULT '[]',
                normalized_name TEXT NOT NULL UNIQUE,
                summary TEXT NOT NULL,
                public_facts_json TEXT NOT NULL,
                hidden_facts_json TEXT NOT NULL,
                related_setting_ids_json TEXT NOT NULL,
                created_turn INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                hit_count INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        if migrating:
            ensure_column(
                self._conn,
                "world_settings",
                "aliases_json",
                "TEXT NOT NULL DEFAULT '[]'",
            )
        expected_columns = {
            "setting_id",
            "kind",
            "name",
            "aliases_json",
            "normalized_name",
            "summary",
            "public_facts_json",
            "hidden_facts_json",
            "related_setting_ids_json",
            "created_turn",
            "created_at",
            "updated_at",
            "hit_count",
        }
        actual_columns = {
            row["name"]
            for row in self._conn.execute(
                "PRAGMA table_info(world_settings)"
            ).fetchall()
        }
        if actual_columns != expected_columns:
            raise RuntimeError(
                "world_settings.db does not match the current static Setting contract"
            )
        self._conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_world_settings_kind
            ON world_settings(kind, created_turn, setting_id)
            """
        )
        ensure_schema_version(
            self._conn,
            "world_setting",
            WORLD_SETTING_SCHEMA_VERSION,
            exact=not migrating,
        )

    def save(self, setting: WorldSetting) -> str:
        self._require_related_settings(setting.related_setting_ids)
        with transaction(self._conn):
            self._insert_setting(setting)
        return setting.setting_id

    def save_many(self, settings: list[WorldSetting]) -> list[str]:
        """Persist settings atomically, allowing references within the batch."""
        if not settings:
            return []
        with transaction(self._conn):
            for setting in settings:
                self._insert_setting(setting)
            for setting in settings:
                self._require_related_settings(setting.related_setting_ids)
        return [setting.setting_id for setting in settings]

    def _insert_setting(self, setting: WorldSetting) -> None:
        try:
            self._conn.execute(
                """
                INSERT INTO world_settings (
                    setting_id, kind, name, aliases_json, normalized_name, summary,
                    public_facts_json, hidden_facts_json,
                    related_setting_ids_json, created_turn, created_at, updated_at,
                    hit_count
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    setting.setting_id,
                    setting.kind,
                    setting.name,
                    json.dumps(setting.aliases, ensure_ascii=False),
                    normalize_compact_key(setting.name),
                    setting.summary,
                    json.dumps(setting.public_facts, ensure_ascii=False),
                    json.dumps(setting.hidden_facts, ensure_ascii=False),
                    json.dumps(setting.related_setting_ids, ensure_ascii=False),
                    setting.created_turn,
                    setting.created_at,
                    setting.updated_at,
                    setting.hit_count,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"setting name already exists: {setting.name}") from exc

    def update(self, setting: WorldSetting) -> None:
        if self.get_by_id(setting.setting_id) is None:
            raise ValueError(f"setting not found: {setting.setting_id}")
        self._require_related_settings(setting.related_setting_ids)
        updated = setting.model_copy(update={"updated_at": utc_now()})
        with transaction(self._conn):
            try:
                self._conn.execute(
                    """
                    UPDATE world_settings
                    SET kind = ?, name = ?, aliases_json = ?, normalized_name = ?,
                        summary = ?, public_facts_json = ?, hidden_facts_json = ?,
                        related_setting_ids_json = ?, updated_at = ?
                    WHERE setting_id = ?
                    """,
                    (
                        updated.kind,
                        updated.name,
                        json.dumps(updated.aliases, ensure_ascii=False),
                        normalize_compact_key(updated.name),
                        updated.summary,
                        json.dumps(updated.public_facts, ensure_ascii=False),
                        json.dumps(updated.hidden_facts, ensure_ascii=False),
                        json.dumps(updated.related_setting_ids, ensure_ascii=False),
                        updated.updated_at,
                        updated.setting_id,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"setting name already exists: {setting.name}") from exc

    def list_all(self) -> list[WorldSetting]:
        rows = self._conn.execute(
            "SELECT * FROM world_settings ORDER BY created_turn, created_at"
        ).fetchall()
        return [self._from_row(row) for row in rows]

    def get_by_id(self, setting_id: str) -> WorldSetting | None:
        row = self._conn.execute(
            "SELECT * FROM world_settings WHERE setting_id = ?",
            (setting_id,),
        ).fetchone()
        return self._from_row(row) if row is not None else None

    def count(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS count FROM world_settings"
        ).fetchone()
        return int(row["count"])

    def record_mention(self, setting_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM world_settings WHERE setting_id = ?",
            (setting_id,),
        ).fetchone()
        if row is None:
            return False
        with transaction(self._conn):
            self._conn.execute(
                """
                UPDATE world_settings
                SET hit_count = hit_count + 1, updated_at = ?
                WHERE setting_id = ?
                """,
                (utc_now(), setting_id),
            )
        return True

    def _require_related_settings(self, setting_ids: list[str]) -> None:
        if not setting_ids:
            return
        placeholders = ", ".join("?" for _ in setting_ids)
        rows = self._conn.execute(
            f"SELECT setting_id FROM world_settings WHERE setting_id IN ({placeholders})",
            tuple(setting_ids),
        ).fetchall()
        found = {str(row["setting_id"]) for row in rows}
        missing = sorted(set(setting_ids) - found)
        if missing:
            raise ValueError(f"unknown related setting IDs: {', '.join(missing)}")

    @staticmethod
    def _from_row(row: sqlite3.Row) -> WorldSetting:
        return WorldSetting(
            setting_id=row["setting_id"],
            kind=row["kind"],
            name=row["name"],
            aliases=json.loads(row["aliases_json"] or "[]"),
            summary=row["summary"],
            public_facts=json.loads(row["public_facts_json"] or "[]"),
            hidden_facts=json.loads(row["hidden_facts_json"] or "[]"),
            related_setting_ids=json.loads(
                row["related_setting_ids_json"] or "[]"
            ),
            created_turn=row["created_turn"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            hit_count=int(row["hit_count"] or 0),
        )

    def delete_by_id(self, setting_id: str) -> None:
        with transaction(self._conn):
            self._conn.execute(
                "DELETE FROM world_settings WHERE setting_id = ?",
                (setting_id,),
            )

    def close(self) -> None:
        if self._owns_connection:
            self._conn.close()

    def __enter__(self) -> "WorldSettingStore":
        return self

    def __exit__(self, *args) -> None:
        self.close()
