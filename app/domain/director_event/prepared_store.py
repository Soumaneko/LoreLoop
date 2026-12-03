import sqlite3

from app.core.time import utc_now
from app.runtime.sqlite import ensure_schema_version, transaction

from .prepared import PreparedEvent

SCHEMA_VERSION = 1


class PreparedEventStore:
    """Dormant Event templates stored beside the other campaign tables.

    Templates have no runtime Event row and no absolute deadline until the
    confirmation Director activates one. The store deliberately never feeds
    ``selector.event_eligible_setting_ids``.
    """

    def __init__(self, conn: sqlite3.Connection, *, owns_connection: bool = False, initialize: bool = True):
        self._conn = conn
        self._owns_connection = owns_connection
        if initialize:
            self._init_table()

    def _init_table(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS prepared_events (
                template_id TEXT PRIMARY KEY,
                used_turn INTEGER,
                used_event_id TEXT,
                template_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        ensure_schema_version(self._conn, "prepared_event", SCHEMA_VERSION)
        self._conn.commit()

    def save(self, template: PreparedEvent) -> str:
        template = template.model_copy(update={"updated_at": utc_now()})
        self._write(template)
        return template.template_id

    def get_by_id(self, template_id: str) -> PreparedEvent | None:
        row = self._conn.execute(
            "SELECT * FROM prepared_events WHERE template_id = ?",
            (template_id,),
        ).fetchone()
        return self._from_row(row) if row else None

    def list_all(self) -> list[PreparedEvent]:
        rows = self._conn.execute(
            "SELECT * FROM prepared_events "
            "ORDER BY created_at ASC, template_id ASC"
        ).fetchall()
        return [self._from_row(row) for row in rows]

    def list_available(self) -> list[PreparedEvent]:
        rows = self._conn.execute(
            "SELECT * FROM prepared_events WHERE used_turn IS NULL "
            "ORDER BY created_at ASC, template_id ASC"
        ).fetchall()
        return [self._from_row(row) for row in rows]

    def _write(self, template: PreparedEvent) -> None:
        with transaction(self._conn):
            self._conn.execute(
                """
                INSERT OR REPLACE INTO prepared_events (
                    template_id, used_turn, used_event_id, template_json,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    template.template_id,
                    template.used_turn,
                    template.used_event_id,
                    template.model_dump_json(),
                    template.created_at,
                    template.updated_at,
                ),
            )

    @staticmethod
    def _from_row(row) -> PreparedEvent:
        template = PreparedEvent.model_validate_json(row["template_json"])
        if (template.template_id, template.used_turn, template.used_event_id) != (
            row["template_id"], row["used_turn"], row["used_event_id"],
        ):
            raise RuntimeError("prepared_event record disagrees with its index")
        return template

    def close(self) -> None:
        if self._owns_connection:
            self._conn.close()

    def __enter__(self) -> "PreparedEventStore":
        return self

    def __exit__(self, *args) -> None:
        self.close()
