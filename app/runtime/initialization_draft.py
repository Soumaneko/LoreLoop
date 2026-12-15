from __future__ import annotations

import json
import os
import threading
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.client_error import ClientValidationError
from app.domain.opening_preset.schemas import OpeningPreset

from .session import get_campaign_runtime


MAX_INITIALIZATION_DRAFT_BYTES = 128 * 1024
_DRAFT_LOCK = threading.RLock()


class InitializationDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[4] = 4
    stage: Literal["config", "campaign_setup"] = "config"
    form: dict[str, Any] = Field(default_factory=dict)
    config: dict[str, Any] | None = None
    campaign_setup: dict[str, Any] | None = None
    opening_preset: OpeningPreset | None = Field(default=None, exclude=True)


def _draft_config_version(draft: InitializationDraft) -> int | None:
    """Read the embedded config version while allowing incomplete form values."""
    if draft.config is None:
        return None
    version = draft.config.get("version")
    return version if isinstance(version, int) else None


def load_initialization_draft() -> dict[str, Any] | None:
    runtime = get_campaign_runtime()
    with runtime.operation_submission(), _DRAFT_LOCK:
        draft = _read_draft(runtime.paths.initialization_draft_json)
        if draft is None:
            return None
        if _draft_config_version(draft) not in (None, 4):
            raise ValueError("Initialization draft config must use version 4")
        return draft.model_dump(mode="json")


def _read_draft(path) -> InitializationDraft | None:
    try:
        return InitializationDraft.model_validate_json(path.read_text(encoding="utf-8"), context={"stored": True})
    except FileNotFoundError:
        return None


def load_frozen_opening_preset(path) -> OpeningPreset | None:
    with _DRAFT_LOCK:
        draft = _read_draft(path)
        return draft.opening_preset if draft else None


def write_opening_preset_draft(path, preset: OpeningPreset) -> None:
    config = preset.config.model_dump(mode="json")
    draft = InitializationDraft(
        stage="campaign_setup",
        config=config,
        campaign_setup=preset.campaign_setup.model_dump(mode="json"),
        form={
            "fields": {name: value for name, value in config.items() if name != "protagonist_abilities"},
            "protagonist_abilities": config["protagonist_abilities"],
        },
        opening_preset=preset,
    )
    _write_draft(path, draft)


def _write_draft(path, draft: InitializationDraft) -> None:
    data = draft.model_dump(mode="json", exclude_none=True)
    if draft.opening_preset is not None:
        data["opening_preset"] = draft.opening_preset.model_dump(mode="json")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def save_initialization_draft(payload: dict[str, Any]) -> dict[str, Any]:
    runtime = get_campaign_runtime()
    if "opening_preset" in payload:
        raise ClientValidationError("开局预设在创建存档时确定")
    draft = InitializationDraft.model_validate(payload)
    if _draft_config_version(draft) not in (None, 4):
        raise ValueError(
            "Initialization draft config is not version 4; "
            "the draft contract has moved on"
        )
    encoded = draft.model_dump_json()
    if len(encoded.encode("utf-8")) > MAX_INITIALIZATION_DRAFT_BYTES:
        raise ValueError("Initialization draft is too large")

    with runtime.operation_submission(), _DRAFT_LOCK:
        if runtime.initialization.load() is not None:
            raise RuntimeError("Campaign setup is already committed")
        path = runtime.paths.initialization_draft_json
        existing = _read_draft(path)
        if existing is not None and existing.opening_preset is not None:
            draft = draft.model_copy(update={"opening_preset": existing.opening_preset})
        _write_draft(path, draft)
    return draft.model_dump(mode="json")


def clear_initialization_draft() -> None:
    runtime = get_campaign_runtime()
    with runtime.operation_submission(), _DRAFT_LOCK:
        runtime.paths.initialization_draft_json.unlink(missing_ok=True)
