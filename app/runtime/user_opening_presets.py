"""Editable local opening presets and validation of a single import document."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from uuid import UUID, uuid4

from pydantic import ValidationError

from app.core.client_error import ClientValidationError
from app.domain.opening_preset.schemas import OpeningPreset
from app.runtime.app_paths import APP_PATHS

_PRESET_LOCK = threading.RLock()


def _presets_dir() -> Path:
    return APP_PATHS.opening_presets_dir


def _checked_directory() -> Path:
    directory = _presets_dir()
    if directory.is_symlink() or directory.parent.is_symlink():
        raise ClientValidationError("预设目录不能是符号链接。")
    return directory


def _preset_id(value: object) -> str:
    try:
        if isinstance(value, str) and str(UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise ClientValidationError("预设 ID 必须是规范 UUID。")


def _preset_path(preset_id: object, *, must_exist: bool = True) -> Path:
    path = _checked_directory() / f"{_preset_id(preset_id)}.json"
    if path.is_symlink():
        raise ClientValidationError("预设文件不能是符号链接。")
    if must_exist and not path.is_file():
        raise ClientValidationError("这个用户预设不存在，请刷新列表后重试。")
    return path


def _validated(payload: dict) -> OpeningPreset:
    try:
        return OpeningPreset.model_validate(payload)
    except ValidationError as exc:
        messages = []
        for error in exc.errors(include_url=False, include_context=False, include_input=False):
            location = ".".join(str(part) for part in error["loc"])
            message = error["msg"]
            messages.append(f"{location}: {message}" if location else message)
        raise ClientValidationError("预设数据校验失败：" + "；".join(messages)) from None


def _document(value, *, label: str) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ClientValidationError(f"{label} 不是有效的 JSON（第 {exc.lineno} 行）。") from None
    if not isinstance(value, dict):
        raise ClientValidationError(f"{label} 必须是 JSON 对象。")
    for key in value:
        if key not in OpeningPreset.model_fields:
            raise ClientValidationError(f"{label}.{key}: 未知字段。")
    return value


def validate_user_opening_preset_import(payload: dict) -> dict:
    document = _document(payload, label="preset")
    if "schema_version" not in document:
        raise ClientValidationError("完整预设必须声明 schema_version。")
    return {"preset": _validated(document).model_dump(mode="json")}


def list_user_opening_presets() -> dict:
    presets = []
    with _PRESET_LOCK:
        for path in sorted(_checked_directory().glob("*.json")):
            try:
                preset = load_user_opening_preset(path.stem)
            except ClientValidationError:
                continue
            presets.append({
                "id": path.stem,
                "name": preset.name,
                "description": preset.description,
                "opening_mode": preset.opening.mode,
            })
    presets.sort(key=lambda item: (item["name"].casefold(), item["id"]))
    return {"presets": presets}


def load_user_opening_preset(preset_id: object) -> OpeningPreset:
    with _PRESET_LOCK:
        path = _preset_path(preset_id)
        try:
            raw = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            raise ClientValidationError("用户预设文件不是 UTF-8 JSON。") from None
        return _validated(_document(raw, label="preset"))


def get_user_opening_preset(preset_id: object) -> dict:
    return {"id": preset_id, "preset": export_user_opening_preset(preset_id)}


def export_user_opening_preset(preset_id: object) -> dict:
    return load_user_opening_preset(preset_id).model_dump(mode="json")


def create_user_opening_preset(payload: dict) -> dict:
    return _save_user_opening_preset(str(uuid4()), payload, must_exist=False)


def update_user_opening_preset(preset_id: object, payload: dict) -> dict:
    return _save_user_opening_preset(preset_id, payload, must_exist=True)


def delete_user_opening_preset(preset_id: object) -> dict:
    with _PRESET_LOCK:
        _preset_path(preset_id).unlink()
    return {"id": preset_id, "deleted": True}


def _save_user_opening_preset(preset_id, payload, *, must_exist: bool) -> dict:
    preset = _validated(_document(payload, label="preset"))
    with _PRESET_LOCK:
        path = _preset_path(preset_id, must_exist=must_exist)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                             prefix=".preset-", delete=False) as file:
                temporary = Path(file.name)
                file.write(preset.model_dump_json(indent=2))
                file.write("\n")
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return {"id": preset_id, "preset": preset.model_dump(mode="json")}
