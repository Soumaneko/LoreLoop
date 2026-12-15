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


def _preset_paths(preset_id: object) -> tuple[Path, Path]:
    key = _preset_id(preset_id)
    directory = _checked_directory()
    paths = directory / f"{key}.json", directory / f"{key}.draft.json"
    for path in paths:
        if path.is_symlink():
            raise ClientValidationError("预设文件不能是符号链接。")
    return paths


def _validated(
    payload: dict, *, authoring: bool = False, importing: bool = False, stored: bool = False,
) -> OpeningPreset:
    try:
        return OpeningPreset.model_validate(payload, context={
            "authoring": authoring, "importing": importing, "stored": stored,
        })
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
    return {"preset": _validated(document, importing=True).model_dump(mode="json")}


def _read(path: Path, *, for_play: bool = False) -> OpeningPreset | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except UnicodeDecodeError:
        raise ClientValidationError("用户预设文件不是 UTF-8 JSON。") from None
    return _validated(_document(raw, label="preset"), stored=not for_play)


def _is_published(preset: OpeningPreset | None) -> bool:
    return preset is not None and (preset.opening.mode == "auto" or preset.compiled_opening is not None)


def _versions(paths: tuple[Path, Path], *, must_exist=True) -> tuple[OpeningPreset | None, OpeningPreset | None]:
    published, draft = map(_read, paths)
    if published and not _is_published(published):
        draft = draft or published
        published = None
    if must_exist and not (published or draft):
        raise ClientValidationError("这个用户预设不存在，请刷新列表后重试。")
    return published, draft


def _detail(preset_id, published, draft):
    return {
        "id": preset_id,
        "has_published": published is not None,
        "has_draft": draft is not None,
        "published": published.model_dump(mode="json") if published else None,
        "draft": draft.model_dump(mode="json") if draft else None,
        "preset": (draft or published).model_dump(mode="json"),
    }


def list_user_opening_presets() -> dict:
    presets = []
    with _PRESET_LOCK:
        keys = {path.stem.removesuffix(".draft") for path in _checked_directory().glob("*.json")}
        for key in keys:
            try:
                published, draft = _versions(_preset_paths(key))
            except ClientValidationError:
                continue
            preset = published or draft
            presets.append({
                "id": key, "name": preset.name, "description": preset.description,
                "opening_mode": preset.opening.mode,
                "has_published": published is not None, "has_draft": draft is not None,
            })
    presets.sort(key=lambda item: (item["name"].casefold(), item["id"]))
    return {"presets": presets}


def load_user_opening_preset(preset_id: object) -> OpeningPreset:
    with _PRESET_LOCK:
        published, draft = _versions(_preset_paths(preset_id))
        return draft or published


def load_published_user_opening_preset(preset_id: object) -> OpeningPreset:
    with _PRESET_LOCK:
        published_path, draft_path = _preset_paths(preset_id)
        published = _read(published_path, for_play=True)
        if published is None and not draft_path.is_file():
            raise ClientValidationError("这个用户预设不存在，请刷新列表后重试。")
        if not _is_published(published):
            raise ClientValidationError("该预设尚未完成序章解析，请先在预设编辑器中完成解析。")
        return published


def get_user_opening_preset(preset_id: object) -> dict:
    with _PRESET_LOCK:
        return _detail(preset_id, *_versions(_preset_paths(preset_id)))


def export_user_opening_preset(preset_id: object) -> dict:
    with _PRESET_LOCK:
        published_path, draft_path = _preset_paths(preset_id)
        published = _read(published_path)
        if _is_published(published):
            return published.model_dump(mode="json")
        draft = _read(draft_path) or published
        if draft is None:
            raise ClientValidationError("这个用户预设不存在，请刷新列表后重试。")
        return draft.model_dump(mode="json")


def create_user_opening_preset(payload: dict) -> dict:
    return _save_user_opening_preset(str(uuid4()), payload, must_exist=False)


def import_user_opening_preset(payload: dict) -> dict:
    document = validate_user_opening_preset_import(payload)["preset"]
    return _save_user_opening_preset(str(uuid4()), document, must_exist=False, importing=True)


def update_user_opening_preset(preset_id: object, payload: dict) -> dict:
    return _save_user_opening_preset(preset_id, payload, must_exist=True)


def discard_user_opening_preset_draft(preset_id: object) -> dict:
    with _PRESET_LOCK:
        paths = _preset_paths(preset_id)
        published, _ = _versions(paths)
        if published is None:
            raise ClientValidationError("只有草稿的预设请使用删除预设。")
        paths[1].unlink(missing_ok=True)
        return _detail(preset_id, published, None)


def delete_user_opening_preset(preset_id: object) -> dict:
    with _PRESET_LOCK:
        paths = _preset_paths(preset_id)
        if not any(path.is_file() for path in paths):
            raise ClientValidationError("这个用户预设不存在，请刷新列表后重试。")
        for path in reversed(paths):
            path.unlink(missing_ok=True)
    return {"id": preset_id, "deleted": True}


def _save_user_opening_preset(preset_id, payload, *, must_exist, importing=False) -> dict:
    document = _document(payload, label="preset")
    if not importing and isinstance(document.get("opening"), dict) and document["opening"].get("mode") == "authored":
        document = {key: value for key, value in document.items() if key != "compiled_opening"}
    preset = _validated(document, authoring=not importing, importing=importing)
    with _PRESET_LOCK:
        paths = _preset_paths(preset_id)
        published, draft = _versions(paths, must_exist=must_exist)
        if _is_published(preset):
            _publish(paths, preset)
            return _detail(preset_id, preset, None)
        if published and not draft:
            metadata = {"name": preset.name, "description": preset.description}
            if published.model_copy(update={**metadata, "compiled_opening": None}) == preset:
                preset = published.model_copy(update=metadata)
                _publish(paths, preset)
                return _detail(preset_id, preset, None)
        _write(paths[1], preset)
        return _detail(preset_id, published, preset)


def _publish(paths, preset):
    published, draft = paths
    had_draft = draft.is_file()
    previous = published.read_bytes() if had_draft and published.is_file() else None
    _write(published, preset)
    if had_draft:
        try:
            draft.unlink(missing_ok=True)
        except OSError:
            if previous is None:
                published.unlink()
            else:
                _write(published, previous)
            raise


def _write(path: Path, preset: OpeningPreset | bytes) -> None:
    contents = preset if isinstance(preset, bytes) else (preset.model_dump_json(indent=2) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent,
                                         prefix=".preset-", delete=False) as file:
            temporary = Path(file.name)
            file.write(contents)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def prepare_user_opening_preset_compile(preset_id, payload):
    document = _document(payload, label="preset")
    preset = _validated(
        {key: value for key, value in document.items() if key != "compiled_opening"},
        authoring=True,
    )
    if preset.opening.mode != "authored":
        raise ClientValidationError("只有固定序章预设需要解析。")
    with _PRESET_LOCK:
        paths = _preset_paths(preset_id)
        _versions(paths)
        _write(paths[1], preset)
        return preset


def publish_compiled_user_opening_preset(preset_id, preset, *, source_draft):
    if preset.compiled_opening is None:
        raise ValueError("发布自带正文预设需要编译产物")
    with _PRESET_LOCK:
        paths = _preset_paths(preset_id)
        if _read(paths[1]) != source_draft:
            raise ClientValidationError("草稿在解析期间已变更，请重新解析。")
        _publish(paths, preset)
        return _detail(preset_id, preset, None)
