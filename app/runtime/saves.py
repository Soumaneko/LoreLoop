from __future__ import annotations

from app.core.client_error import ClientValidationError

import os
import shutil
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from .paths import (
    ACTIVE_SAVE_FILE,
    SAVES_DIR,
    CampaignPaths,
    resolve_active_save_id,
    validate_save_name,
)
from .campaign_migration import ensure_campaign_database
from .turn_history import ensure_control_database
from .initialization import InitializationStore
from .model_config import _CONFIG_WRITE_LOCK
from .save_archive import (
    ArchiveInspection,
    create_consistent_snapshot,
    export_save as write_save_archive,
    extract_archive,
    validate_save_directory,
)
from .save_manifest import (
    SaveManifestRepository,
    load_save_metadata,
)
from .session import CampaignRuntime, get_campaign_runtime


@dataclass(frozen=True)
class SaveInfo:
    save_id: str
    name: str
    active: bool
    initialized: bool
    last_played_at: str
    turn_count: int
    protagonist_name: str | None
    location: str | None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class SaveManager:
    """Own local save identity, lifecycle operations, and active runtime binding."""

    def __init__(
        self,
        root: str | Path = SAVES_DIR,
        *,
        runtime: CampaignRuntime | None = None,
        active_file: str | Path | None = None,
    ) -> None:
        self.root = Path(root)
        self._runtime = runtime
        if active_file is not None:
            self.active_file = Path(active_file)
        elif self.root == SAVES_DIR:
            self.active_file = ACTIVE_SAVE_FILE
        else:
            self.active_file = self.root / ".active_save"
        self._lock = threading.RLock()
        self.root.mkdir(parents=True, exist_ok=True)
        self._cleanup_staging()
        self.active_id: str | None = None
        active_id = resolve_active_save_id(root=self.root, active_file=self.active_file)
        if active_id is not None:
            self._bind_runtime(active_id, CampaignPaths.from_data_dir(self._require_save(active_id)))
            self._write_active_id(active_id)

    def _require_runtime(self) -> CampaignRuntime:
        if self._runtime is None:
            raise ClientValidationError("请先创建或导入存档。")
        return self._runtime

    @contextmanager
    def _save_task(self):
        with self._lock:
            if self.active_id is None:
                # Keep model activation and runtime startup outside the first save install.
                with _CONFIG_WRITE_LOCK:
                    yield
                return
        with self._require_runtime().save_task(), self._lock:
            yield

    def list(self) -> list[SaveInfo]:
        with self._lock:
            saves = [self._describe(path) for path in self._save_directories()]
        saves.sort(key=lambda item: item.name.casefold())
        saves.sort(key=lambda item: item.last_played_at, reverse=True)
        saves.sort(key=lambda item: item.active, reverse=True)
        return saves

    def create(
        self,
        name: str,
        *,
        activate: bool = True,
        preset_id: str | None = None,
        user_preset_id: str | None = None,
    ) -> SaveInfo:
        if user_preset_id is not None:
            if preset_id is not None:
                raise ClientValidationError("请只选择一种开局预设。")
            return self._create_from_user_preset(user_preset_id, name)
        if preset_id is not None:
            from .opening_presets import opening_preset

            preset, archive = opening_preset(preset_id)
            return self.import_from(
                archive, name if name.strip() else preset["name"],
                unique_name=not name.strip(),
            )
        with self._save_task():
            clean_name = self._available_name(name)
            path = self._create_directory(clean_name)
            save_id = path.name
            try:
                if activate or self.active_id is None:
                    self._switch_locked(save_id)
                return self._describe(path)
            except BaseException:
                if self.active_id != save_id:
                    shutil.rmtree(path, ignore_errors=True)
                raise

    def _create_from_user_preset(self, preset_id: str, name: str) -> SaveInfo:
        from .authored_opening import build_user_authored_opening
        from .initialization_draft import write_opening_preset_draft
        from .user_opening_presets import load_published_user_opening_preset

        preset = load_published_user_opening_preset(preset_id)
        with self._save_task():
            clean_name = self._available_name(name) if name.strip() else self._unique_name(preset.name)
            save_id = str(uuid4())
            destination = self._save_path(save_id)
            staging = Path(tempfile.mkdtemp(prefix=".import-", dir=self.root))
            try:
                paths = self._initialize_directory(staging, clean_name, save_id)
                if preset.opening.mode == "authored":
                    build_user_authored_opening(paths, save_id, preset)
                else:
                    write_opening_preset_draft(paths.initialization_draft_json, preset)
                validate_save_directory(staging)
                os.replace(staging, destination)
            except BaseException:
                shutil.rmtree(staging, ignore_errors=True)
                raise
            if self.active_id is None:
                try:
                    self._activate(save_id, CampaignPaths.from_data_dir(destination))
                except BaseException:
                    shutil.rmtree(destination, ignore_errors=True)
                    raise
            return self._describe(destination)

    def switch(self, save_id: str) -> SaveInfo:
        with self._save_task():
            return self._switch_locked(self._validate_save_id(save_id))

    def rename(self, save_id: str, name: str) -> SaveInfo:
        clean_id = self._validate_save_id(save_id)
        with self._lock:
            clean_name = self._available_name(name, excluding=clean_id)
            path = self._require_save(clean_id)
            SaveManifestRepository(path).rename(clean_name)
            return self._describe(path)

    def copy(self, save_id: str, name: str = "") -> SaveInfo:
        source_id = self._validate_save_id(save_id)
        with self._require_runtime().save_task(), self._lock:
            source = self._require_save(source_id)
            if str(name).strip():
                clean_name = self._available_name(name)
            else:
                original = SaveManifestRepository(source).load().display_name
                candidate = f"{original} - 副本"
                suffix = 2
                while True:
                    try:
                        clean_name = self._available_name(candidate)
                        break
                    except ValueError:
                        candidate = f"{original} - 副本 {suffix}"
                        suffix += 1
            destination_id = str(uuid4())
            destination = self._save_path(destination_id)
            staging = Path(tempfile.mkdtemp(prefix=".copy-", dir=self.root))
            try:
                create_consistent_snapshot(source, staging)
                (staging / "save_manifest.json").unlink(missing_ok=True)
                SaveManifestRepository(staging).create(
                    clean_name,
                    save_id=destination_id,
                )
                os.replace(staging, destination)
            except BaseException:
                shutil.rmtree(staging, ignore_errors=True)
                raise
            return self._describe(destination)

    def delete(
        self,
        save_id: str,
        *,
        confirmation_name: str,
        replacement_save_id: str | None = None,
    ) -> dict[str, Any]:
        clean_id = self._validate_save_id(save_id)
        with self._save_task():
            path = self._require_save(clean_id)
            manifest = SaveManifestRepository(path).load()
            if confirmation_name != manifest.display_name:
                raise ClientValidationError("确认名称不匹配：请输入与原存档完全一致的名称。")
            if len(self._save_directories()) <= 1:
                raise ClientValidationError("最后一个存档无法删除。")
            if clean_id == self.active_id:
                if self._require_runtime().has_pending_content():
                    raise ClientValidationError(
                        "当前有未确认的正文：请先【确认本回合】或【删除】，再删除此存档。"
                    )
                replacement = (
                    self._validate_save_id(replacement_save_id)
                    if replacement_save_id
                    else next(
                        item.name for item in self._save_directories()
                        if item.name != clean_id
                    )
                )
                if replacement == clean_id:
                    raise ClientValidationError("用于替代的当前存档必须与被删除存档不同。")
                self._switch_locked(replacement)
            trash = self.root / f".trash-{uuid4()}"
            os.replace(path, trash)
            try:
                shutil.rmtree(trash)
            except OSError:
                # Hidden trash is excluded from all save enumeration and can be
                # cleaned on the next application start.
                pass
            return self.payload()

    def export_to(self, save_id: str, destination: str | Path) -> ArchiveInspection:
        clean_id = self._validate_save_id(save_id)
        destination_path = Path(destination)
        with self._require_runtime().save_task(), self._lock:
            source = self._require_save(clean_id)
            destination_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = destination_path.with_name(
                f".{destination_path.name}.{uuid4().hex}.tmp"
            )
            try:
                inspection = write_save_archive(source, temporary)
                os.replace(temporary, destination_path)
                return inspection
            finally:
                temporary.unlink(missing_ok=True)

    def import_from(self, archive: str | Path, name: str, *, unique_name: bool = False) -> SaveInfo:
        with self._save_task():
            clean_name = self._unique_name(name) if unique_name else self._available_name(name)
            save_id = str(uuid4())
            destination = self._save_path(save_id)
            staging = Path(tempfile.mkdtemp(prefix=".import-", dir=self.root))
            try:
                extract_archive(Path(archive), staging)
                from .opening_presets import PRESETS_DIR, prepare_bundled_events
                if Path(archive).parent == PRESETS_DIR:
                    prepare_bundled_events(staging)
                (staging / "save_manifest.json").unlink(missing_ok=True)
                SaveManifestRepository(staging).create(clean_name, save_id=save_id)
                os.replace(staging, destination)
            except BaseException:
                shutil.rmtree(staging, ignore_errors=True)
                raise
            if self.active_id is None:
                try:
                    self._activate(save_id, CampaignPaths.from_data_dir(destination))
                except BaseException:
                    shutil.rmtree(destination, ignore_errors=True)
                    raise
            return self._describe(destination)

    def touch_active(self) -> None:
        with self._lock:
            if self.active_id is not None:
                SaveManifestRepository(self._require_save(self.active_id)).touch()

    def payload(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active": self.active_id,
                "saves": [save.as_dict() for save in self.list()],
            }

    def _switch_locked(self, save_id: str) -> SaveInfo:
        path = self._require_save(save_id)
        self._activate(save_id, CampaignPaths.from_data_dir(path))
        return self._describe(path)

    def _activate(self, save_id: str, paths: CampaignPaths) -> None:
        if self.active_id is None:
            self._write_active_id(save_id)
            try:
                self._bind_runtime(save_id, paths)
            except BaseException:
                self.active_file.unlink(missing_ok=True)
                raise
        else:
            self._bind_runtime(save_id, paths)
            self._write_active_id(save_id)

    def _bind_runtime(self, save_id: str, paths: CampaignPaths) -> None:
        if self._runtime is None:
            self._runtime = (
                get_campaign_runtime() if self.root == SAVES_DIR
                else CampaignRuntime(save_id, paths=paths)
            )
        if self._runtime.campaign_id != save_id or self._runtime.paths != paths:
            self._runtime.reconfigure(save_id, paths)
        self._runtime.configure_save_touch(self.touch_active)
        self.active_id = save_id

    def _create_directory(self, display_name: str) -> Path:
        save_id = str(uuid4())
        path = self._save_path(save_id)
        path.mkdir(parents=False, exist_ok=False)
        try:
            self._initialize_directory(path, display_name, save_id)
        except BaseException:
            shutil.rmtree(path, ignore_errors=True)
            raise
        return path

    @staticmethod
    def _initialize_directory(path: Path, name: str, save_id: str) -> CampaignPaths:
        paths = CampaignPaths.from_data_dir(path)
        SaveManifestRepository(path).create(name, save_id=save_id)
        ensure_campaign_database(paths)
        ensure_control_database(paths)
        return paths

    def _unique_name(self, name: str) -> str:
        base_name = name = validate_save_name(name)
        names = {item.name.casefold() for item in self.list()}
        suffix = 2
        while name.casefold() in names:
            ending = f" {suffix}"
            name = f"{base_name[:80 - len(ending)].rstrip()}{ending}"
            suffix += 1
        return name

    def _available_name(self, name: str, *, excluding: str | None = None) -> str:
        clean = validate_save_name(name)
        folded = clean.casefold()
        for path in self._save_directories():
            if path.name == excluding:
                continue
            if SaveManifestRepository(path).load().display_name.casefold() == folded:
                raise ClientValidationError(f"存档名称已存在（{clean}）：请修改存档名称。")
        return clean

    def _describe(self, path: Path) -> SaveInfo:
        manifest = SaveManifestRepository(path).load()
        metadata = load_save_metadata(path)
        initialization = InitializationStore(
            CampaignPaths.from_data_dir(path).initialization_json
        ).load()
        return SaveInfo(
            save_id=manifest.save_id,
            name=manifest.display_name,
            active=manifest.save_id == self.active_id,
            initialized=(
                initialization is not None
                and initialization.phase == "completed"
            ),
            last_played_at=manifest.last_played_at,
            turn_count=metadata.turn_count,
            protagonist_name=metadata.protagonist_name,
            location=metadata.location,
        )

    def _save_directories(self) -> list[Path]:
        return sorted(
            (
                path for path in self.root.iterdir()
                if path.is_dir()
                and not path.is_symlink()
                and not path.name.startswith(".")
                and self._is_save_id(path.name)
                and (path / "save_manifest.json").is_file()
            ),
            key=lambda path: path.name,
        )

    def _require_save(self, save_id: str) -> Path:
        path = self._save_path(save_id)
        if not path.is_dir() or path.is_symlink():
            raise ClientValidationError(f"Save not found: {save_id}")
        manifest = SaveManifestRepository(path).load()
        if manifest.save_id != save_id:
            raise ValueError("Save identity does not match its directory")
        return path

    def _save_path(self, save_id: str) -> Path:
        clean = self._validate_save_id(save_id)
        path = self.root / clean
        if path.parent.resolve() != self.root.resolve():
            raise ValueError("Save path must be inside the saves directory")
        return path

    def _cleanup_staging(self) -> None:
        for path in self.root.iterdir():
            if path.is_dir() and any(
                path.name.startswith(prefix)
                for prefix in (".copy-", ".import-", ".trash-")
            ):
                shutil.rmtree(path, ignore_errors=True)

    def _write_active_id(self, save_id: str) -> None:
        temporary = self.active_file.with_name(f"{self.active_file.name}.tmp")
        try:
            temporary.write_text(save_id, encoding="utf-8")
            os.replace(temporary, self.active_file)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _is_save_id(value: str) -> bool:
        try:
            return str(UUID(value)) == value
        except (ValueError, AttributeError):
            return False

    def _validate_save_id(self, value: object) -> str:
        clean = str(value).strip()
        if not self._is_save_id(clean):
            raise ClientValidationError("save_id must be a canonical UUID")
        return clean


_save_manager: SaveManager | None = None
_save_manager_lock = threading.Lock()


def _get_save_manager() -> SaveManager:
    global _save_manager
    if _save_manager is None:
        with _save_manager_lock:
            if _save_manager is None:
                _save_manager = SaveManager()
    return _save_manager


def list_saves() -> dict[str, Any]:
    return _get_save_manager().payload()


def create_save(payload: dict[str, Any]) -> dict[str, Any]:
    save = _get_save_manager().create(
        str(payload.get("name", "")),
        activate=bool(payload.get("activate", True)),
        preset_id=payload.get("preset_id"),
        user_preset_id=payload.get("user_preset_id"),
    )
    return {"save": save.as_dict(), **_get_save_manager().payload()}


def switch_save(payload: dict[str, Any]) -> dict[str, Any]:
    save = _get_save_manager().switch(str(payload.get("save_id", "")))
    return {"save": save.as_dict(), **_get_save_manager().payload()}


def rename_save(payload: dict[str, Any]) -> dict[str, Any]:
    save = _get_save_manager().rename(
        str(payload.get("save_id", "")),
        str(payload.get("name", "")),
    )
    return {"save": save.as_dict(), **_get_save_manager().payload()}


def copy_save(payload: dict[str, Any]) -> dict[str, Any]:
    save = _get_save_manager().copy(
        str(payload.get("save_id", "")),
        str(payload.get("name", "")),
    )
    return {"save": save.as_dict(), **_get_save_manager().payload()}


def delete_save(payload: dict[str, Any]) -> dict[str, Any]:
    return _get_save_manager().delete(
        str(payload.get("save_id", "")),
        confirmation_name=str(payload.get("confirmation_name", "")),
        replacement_save_id=(
            str(payload["replacement_save_id"])
            if payload.get("replacement_save_id") else None
        ),
    )


def export_save_archive(save_id: str, destination: str | Path) -> dict[str, Any]:
    inspection = _get_save_manager().export_to(save_id, destination)
    return {
        "file_count": len(inspection.files),
        "total_size": inspection.total_size,
    }


def import_save_archive(archive: str | Path, name: str) -> dict[str, Any]:
    save = _get_save_manager().import_from(archive, name)
    return {"save": save.as_dict(), **_get_save_manager().payload()}
