from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from contextlib import closing
from typing import Literal

from pydantic import BaseModel, ConfigDict, PrivateAttr

from app.domain.core_memory import (
    CampaignSetupProposal,
    CoreMemory,
    InitConfig,
    build_core_memory,
)
from app.domain.opening_foundation import OpeningFoundation
from app.domain.opening_preset.schemas import OpeningPreset

from .serialization import model_data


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
    _legacy_temporary_assets: list[str] | None = PrivateAttr(default=None)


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
            record = InitializationRecord.model_validate(payload)
            if record.opening_preset is not None:
                legacy_assets = payload["opening_preset"]["opening"].get("temporary_assets")
                fingerprint = initialization_fingerprint(
                    record.config, record.campaign_setup, record.opening_preset,
                    legacy_temporary_assets=legacy_assets,
                )
                if record.fingerprint != fingerprint:
                    raise RuntimeError("The frozen opening preset does not match its initialization fingerprint")
                record._legacy_temporary_assets = legacy_assets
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
        if record._legacy_temporary_assets is not None and record.opening_preset is not None:
            # Pending openings and confirmation rows still refer to the original fingerprint.
            payload["opening_preset"]["opening"]["temporary_assets"] = record._legacy_temporary_assets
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


def initialization_fingerprint(
    config: InitConfig,
    proposal: CampaignSetupProposal,
    opening_preset: OpeningPreset | None = None,
    *,
    legacy_temporary_assets: list[str] | None = None,
) -> str:
    payload = {"config": model_data(config), "campaign_setup": model_data(proposal)}
    if opening_preset is not None:
        preset_data = opening_preset.model_dump(mode="json", exclude={"compiled_opening"})
        if legacy_temporary_assets is not None:
            preset_data["opening"]["temporary_assets"] = legacy_temporary_assets
        for setting in preset_data["settings"]:
            if not setting["aliases"]:
                # Preserve fingerprints made before the optional field existed.
                del setting["aliases"]
        payload["opening_preset"] = preset_data
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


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
    fingerprint = initialization_fingerprint(
        config, proposal, opening_preset,
        legacy_temporary_assets=existing._legacy_temporary_assets if existing is not None else None,
    )
    core_memory = build_core_memory(config, proposal)

    if existing is not None:
        if existing.fingerprint != fingerprint:
            raise RuntimeError(
                "Campaign setup is already committed and cannot be replaced"
            )
        if existing.config != config or existing.campaign_setup != proposal:
            raise RuntimeError("Committed campaign setup does not match its fingerprint")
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
        fingerprint=fingerprint,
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
