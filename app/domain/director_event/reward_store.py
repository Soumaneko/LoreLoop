"""SQLite persistence for aftermath EventRewardOffer records."""

from __future__ import annotations

import sqlite3

from app.core.time import utc_now
from app.runtime.sqlite import ensure_schema_version, transaction

from .rewards import EventRewardOffer

SCHEMA_VERSION = 1


class EventRewardOfferStore:
    """Stores player-selectable aftermath reward offers inside campaign.db.

    Participates in CampaignUnitOfWork transactions and full-database Undo/Redo
    snapshots without introducing a separate state ledger in StateUpdater.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        owns_connection: bool = False,
        initialize: bool = True,
    ):
        self._conn = conn
        self._owns_connection = owns_connection
        if initialize:
            self._init_table()

    def _init_table(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS event_reward_offers (
                offer_id TEXT PRIMARY KEY,
                event_id TEXT NOT NULL,
                turn_index INTEGER NOT NULL,
                status TEXT NOT NULL,
                chosen_option_id TEXT,
                offer_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        ensure_schema_version(self._conn, "event_reward_offer", SCHEMA_VERSION)
        self._conn.commit()

    def save(self, offer: EventRewardOffer) -> str:
        offer = offer.model_copy(update={"updated_at": utc_now()})
        with transaction(self._conn):
            self._conn.execute(
                """
                INSERT OR REPLACE INTO event_reward_offers (
                    offer_id, event_id, turn_index, status, chosen_option_id,
                    offer_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    offer.offer_id,
                    offer.event_id,
                    offer.turn_index,
                    offer.status,
                    offer.chosen_option_id,
                    offer.model_dump_json(),
                    offer.created_at,
                    offer.updated_at,
                ),
            )
        return offer.offer_id

    def get_by_id(self, offer_id: str) -> EventRewardOffer | None:
        row = self._conn.execute(
            "SELECT * FROM event_reward_offers WHERE offer_id = ?",
            (offer_id,),
        ).fetchone()
        return self._from_row(row) if row else None

    def get_by_event_id(self, event_id: str) -> EventRewardOffer | None:
        row = self._conn.execute(
            "SELECT * FROM event_reward_offers WHERE event_id = ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (event_id,),
        ).fetchone()
        return self._from_row(row) if row else None

    def list_all(self) -> list[EventRewardOffer]:
        rows = self._conn.execute(
            "SELECT * FROM event_reward_offers "
            "ORDER BY turn_index ASC, created_at ASC, rowid ASC"
        ).fetchall()
        return [self._from_row(row) for row in rows]

    def list_available(self) -> list[EventRewardOffer]:
        rows = self._conn.execute(
            "SELECT * FROM event_reward_offers WHERE status = 'available' "
            "ORDER BY turn_index ASC, created_at ASC, rowid ASC"
        ).fetchall()
        return [self._from_row(row) for row in rows]

    @staticmethod
    def _from_row(row) -> EventRewardOffer:
        offer = EventRewardOffer.model_validate_json(row["offer_json"])
        if (
            offer.offer_id,
            offer.event_id,
            offer.turn_index,
            offer.status,
            offer.chosen_option_id,
        ) != (
            row["offer_id"],
            row["event_id"],
            row["turn_index"],
            row["status"],
            row["chosen_option_id"],
        ):
            raise RuntimeError("event_reward_offer record disagrees with its index")
        return offer

    def close(self) -> None:
        if self._owns_connection:
            self._conn.close()

    def __enter__(self) -> "EventRewardOfferStore":
        return self

    def __exit__(self, *args) -> None:
        self.close()
