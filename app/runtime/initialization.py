from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import closing
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, field_validator

from app.domain.core_memory import (
    CampaignSetupProposal,
    CoreMemory,
    InitConfig,
    build_core_memory,
)
from app.domain.opening_foundation import OpeningFoundation
from app.domain.opening_preset.schemas import OpeningPreset


InitializationPhase = Literal[
    "proposal_committing",
    "core_memory_committed",
    "foundation_ready",
    "opening_pending",
    "completed",
]


class InitializationRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    phase: InitializationPhase
    fingerprint: str
    config: InitConfig
    campaign_setup: CampaignSetupProposal
    core_memory: CoreMemory
    foundation: OpeningFoundation | None = None
    foundation_token_usage: dict | None = None
    opening_preset: OpeningPreset | None = None

    @field_validator("fingerprint")
    @classmethod
    def validate_fingerprint(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Initialization fingerprint cannot be blank")
        return value


class InitializationStore:
    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()

    def load(self) -> InitializationRecord | None:
        with self._lock:
            try:
                payload = json.loads(self.path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return None
            record = InitializationRecord.model_validate(payload, context={"stored": True})
            campaign = self.path.parent / "campaign.db"
            if record.phase == "opening_pending" and campaign.is_file():
                with closing(sqlite3.connect(campaign.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
                    table = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='turn_confirmations' AND type='table'"
                    ).fetchone()
                    saved = table and conn.execute(
                        "SELECT 1 FROM turn_confirmations WHERE kind='opening' AND initialization_fingerprint=?",
                        (record.fingerprint,),
                    ).fetchone()
                if saved:
                    record = record.model_copy(update={"phase": "completed"})
            return record

    def save(self, record: InitializationRecord) -> None:
        payload = record.model_dump(mode="json")
        encoded = json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
        )
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(f".{self.path.name}.tmp")
            try:
                temporary.write_text(encoded, encoding="utf-8")
                os.replace(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)


def _preset_source(preset: OpeningPreset | None) -> OpeningPreset | None:
    # Compiling the same authored opening does not change its setup.
    return preset.model_copy(update={"compiled_opening": None}) if preset is not None else None


def commit_campaign_setup(
    config: InitConfig,
    proposal: CampaignSetupProposal,
    *,
    opening_preset: OpeningPreset | None = None,
) -> InitializationRecord:
    from .session import get_campaign_runtime

    runtime = get_campaign_runtime()
    store = runtime.initialization
    existing = store.load()
    core_memory = build_core_memory(config, proposal)

    if existing is not None:
        if (
            existing.config != config
            or existing.campaign_setup != proposal
            or _preset_source(existing.opening_preset) != _preset_source(opening_preset)
        ):
            raise RuntimeError(
                "Campaign setup is already committed and cannot be replaced"
            )
        if existing.core_memory != core_memory:
            raise RuntimeError(
                "Committed CoreMemory does not match its config and campaign setup"
            )
        with runtime.uow() as uow:
            saved_core = uow.core_memory.load()
            if saved_core is None and existing.phase == "proposal_committing":
                uow.core_memory.save(existing.core_memory)
            elif saved_core != existing.core_memory:
                raise RuntimeError("Committed CoreMemory does not match initialization")
        if existing.phase == "proposal_committing":
            existing = existing.model_copy(
                update={"phase": "core_memory_committed"}
            )
            store.save(existing)
        _clear_draft_without_invalidating_commit(runtime)
        return existing

    with runtime.uow() as uow:
        if uow.core_memory.load() is not None:
            raise RuntimeError("CoreMemory exists without an initialization record")

    record = InitializationRecord(
        phase="proposal_committing",
        fingerprint=str(uuid4()),
        config=config,
        campaign_setup=proposal,
        core_memory=core_memory,
        opening_preset=opening_preset,
    )
    store.save(record)
    with runtime.uow() as uow:
        uow.core_memory.save(core_memory)
    record = record.model_copy(update={"phase": "core_memory_committed"})
    store.save(record)
    _clear_draft_without_invalidating_commit(runtime)
    return record


def _clear_draft_without_invalidating_commit(runtime) -> None:
    from .initialization_draft import clear_initialization_draft

    try:
        clear_initialization_draft()
    except OSError as exc:
        runtime.diagnostics.warning(
            source="initialization",
            code="initialization_draft_cleanup_failed",
            message=str(exc),
            operation_type="initialization_opening",
        )
