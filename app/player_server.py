from __future__ import annotations

import json
import hmac
import html
import mimetypes
import os
import sys
import tempfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from collections.abc import Callable
from typing import Any
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, urlparse

from app.api import (
    acknowledge_operation,
    cancel_operation,
    choose_event_reward,
    copy_save,
    create_save,
    compile_user_opening_preset_stream,
    create_user_opening_preset,
    delete_save,
    delete_user_opening_preset,
    discard_user_opening_preset_draft,
    discard_pending_turn,
    export_save_archive,
    export_user_opening_preset,
    get_operation,
    get_user_opening_preset,
    generate_preset_campaign_setup,
    import_save_archive,
    import_user_opening_preset,
    list_operations,
    list_saves,
    list_opening_presets,
    list_user_opening_presets,
    load_player_history,
    load_player_records,
    load_player_state,
    load_initialization_draft,
    load_reader_preferences,
    load_player_events,
    load_core_memory_items,
    save_core_memory_items,
    activate_model_config,
    delete_model_config,
    list_model_configs,
    model_config_status,
    model_presets,
    rename_save,
    redo_last_turn,
    save_dice_display,
    save_canon_validation,
    save_difficulty,
    save_experience_mode,
    save_initialization_draft,
    save_model_config,
    save_pending_scene_edit,
    record_player_diagnostic,
    save_reader_preferences,
    start_confirmation_operation,
    start_generation_operation,
    start_feedback_rewrite_operation,
    start_initialization_operation,
    start_opening_rewrite_operation,
    start_rephrase_operation,
    start_reroll_operation,
    start_campaign_setup_operation,
    switch_save,
    test_model_connection,
    undo_last_turn,
    update_player_record,
    update_user_opening_preset,
    validate_user_opening_preset_import,
)
from app.core.client_error import ClientValidationError, describe_error
from app.core.diagnostics import record_local_failure
from app.core.crash_logging import _redact_known_secrets
from app.core.llm import FORMAL_LLM_CALL_TIMEOUT_SECONDS
from app.runtime.session import get_campaign_runtime
from app.runtime.settings import save_composer_thinking
from app.runtime.runtime_feedback import public_input_rejection
from app.runtime.player_state import load_confirmation_outcome, player_saves_payload
from app.runtime.operation_types import (
    PLAYER_OPERATION_TYPES,
    operation_policy,
)
from app.runtime.app_paths import APP_PATHS

PLAYER_STATIC_DIR = APP_PATHS.player_static_dir

_CLIENT_DISCONNECT_ERRORS = (
    BrokenPipeError,
    ConnectionResetError,
    ConnectionAbortedError,
)


def _json_response(
    handler: BaseHTTPRequestHandler, status: int, data: dict[str, Any], *,
    download_filename: str | None = None,
) -> None:
    payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
    try:
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(payload)))
        if download_filename is not None:
            handler.send_header("Content-Disposition", f'attachment; filename="{download_filename}"')
            handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        handler.wfile.write(payload)
    except _CLIENT_DISCONNECT_ERRORS:
        handler.close_connection = True


def _read_json(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    try:
        length = int(handler.headers.get("Content-Length", "0"))
    except ValueError as exc:
        raise ClientValidationError("请求长度无效，请刷新界面后重试。") from exc
    if length <= 0:
        return {}
    try:
        raw = handler.rfile.read(length).decode("utf-8")
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ClientValidationError("请求内容不是有效的 JSON，请刷新界面后重试。") from exc
    if not isinstance(payload, dict):
        raise ClientValidationError("请求内容必须是 JSON 对象，请刷新界面后重试。")
    return payload


def _path_id(path: str, prefix: str, suffix: str) -> str:
    """Extract the id segment between a path prefix and suffix."""
    if not path.startswith(prefix) or not path.endswith(suffix):
        raise ClientValidationError("Invalid model-configs path")
    start = len(prefix)
    end = len(path) - len(suffix) if suffix else len(path)
    config_id = path[start:end].strip()
    if not config_id:
        raise ClientValidationError("config_id is required")
    return config_id


def _model_config_guard(fn: Callable[[], Any]) -> Any:
    """Surface store-level ValueError as a client validation error."""
    try:
        return fn()
    except ValueError as exc:
        raise ClientValidationError(str(exc)) from exc


def _project_client_error(exc: Exception, *, label: str) -> tuple[int, str, str]:
    """Explain a local failure and point to a real diagnostic record."""
    status, code, message = describe_error(exc)
    try:
        logger = getattr(get_campaign_runtime(), "diagnostics", None)
    except Exception:
        logger = None
    message = _redact_known_secrets(message, secrets=getattr(logger, "secrets", ()))
    if not isinstance(exc, ClientValidationError):
        message += "\n" + record_local_failure(exc, source=label, logger=logger)
    return status, code, message


TOKEN_META = '<meta name="loreloop-session-token" content="" />'


class PlayerHandler(BaseHTTPRequestHandler):
    def _serve_player_index(self, *, inject_token: bool = False) -> None:
        template = (PLAYER_STATIC_DIR / "index.html").read_text(encoding="utf-8")
        if TOKEN_META not in template:
            raise RuntimeError("player index is missing the desktop session token marker")
        token_meta = (
            '<meta name="loreloop-session-token" content="'
            + html.escape(getattr(self, "session_token", "") if inject_token else "", quote=True)
            + '" />'
        )
        payload = template.replace(TOKEN_META, token_meta, 1).encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        if path == "/":
            self._serve_player_index(inject_token=False)
            return
        if path.startswith("/assets/"):
            self._static_file(
                PLAYER_STATIC_DIR / path.removeprefix("/assets/"),
                PLAYER_STATIC_DIR,
            )
            return
        if path == "/api/player/confirmation":
            query = parse_qs(parsed_url.query)
            self._handle_player_json(lambda: load_confirmation_outcome(
                query.get("save_id", [""])[0], query.get("turn_id", [""])[0],
            ))
            return
        if path == "/api/player/state":
            self._handle_player_json(load_player_state)
            return
        if path == "/api/player/model-config":
            self._handle_player_json(model_config_status)
            return
        if path == "/api/player/model-configs":
            self._handle_player_json(list_model_configs)
            return
        if path == "/api/player/model-presets":
            if parse_qs(parsed_url.query).get("refresh") == ["1"]:
                self._handle_player_json(lambda: model_presets(refresh=True))
            else:
                self._handle_player_json(model_presets)
            return
        if path == "/api/player/reader-preferences":
            self._handle_player_json(load_reader_preferences)
            return
        if path == "/api/player/init/draft":
            self._handle_player_json(
                lambda: {"draft": load_initialization_draft()}
            )
            return
        if path == "/api/player/history":
            query = parse_qs(parsed_url.query)
            before = query.get("before_turn", [None])[0]
            limit = query.get("limit", ["5"])[0]
            self._handle_player_json(
                lambda: load_player_history(
                    before_turn_index=int(before) if before is not None else None,
                    limit=int(limit),
                )
            )
            return
        if path == "/api/player/saves":
            self._handle_player_json(lambda: player_saves_payload(list_saves()))
            return
        if path == "/api/player/opening-presets":
            self._handle_player_json(list_opening_presets)
            return
        if path == "/api/player/opening-presets/user":
            self._handle_player_json(list_user_opening_presets)
            return
        if path.startswith("/api/player/opening-presets/user/"):
            preset_id = path.removeprefix("/api/player/opening-presets/user/")
            if preset_id.endswith("/export"):
                preset_id = preset_id.removesuffix("/export")
                self._handle_player_json(
                    lambda: export_user_opening_preset(preset_id),
                    download_filename=f"opening-preset-{preset_id}.json",
                )
            else:
                self._handle_player_json(
                    lambda: get_user_opening_preset(preset_id)
                )
            return
        if path == "/api/player/records":
            view = parse_qs(parsed_url.query).get("view", ["general"])[0]
            self._handle_player_json(
                lambda: load_player_records(view=view)
            )
            return
        if path == "/api/player/events":
            self._handle_player_json(load_player_events)
            return
        if path == "/api/player/core-memory":
            self._handle_player_json(load_core_memory_items)
            return
        if path == "/api/player/saves/export":
            query = parse_qs(parsed_url.query)
            self._handle_save_export(query.get("save_id", [""])[0])
            return
        if path == "/api/player/operations/recoverable":
            self._handle_player_json(self._load_recoverable_player_operations)
            return
        if path.startswith("/api/player/operations/"):
            self._handle_player_operation_get(path, parsed_url)
            return
        self.send_error(404)

    def do_POST(self) -> None:
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        if path.startswith("/api/player/operations/") and path.endswith("/ack"):
            self._handle_player_json(
                lambda: self._acknowledge_player_operation(path)
            )
            return
        if path.startswith("/api/player/operations/") and path.endswith("/cancel"):
            self._handle_player_json(
                lambda: self._cancel_player_operation(path)
            )
            return
        if path == "/api/player/generate":
            self._handle_operation_start_stream(
                self._start_generate_operation,
                player=True,
            )
            return
        if path == "/api/player/confirm":
            self._handle_operation_start_stream(
                self._start_player_confirmation_operation,
                player=True,
            )
            return
        if path == "/api/player/rephrase":
            self._handle_operation_start_stream(
                self._start_rephrase_operation,
                player=True,
            )
            return
        if path == "/api/player/reroll":
            self._handle_operation_start_stream(
                self._start_reroll_operation,
                player=True,
            )
            return
        if path == "/api/player/feedback-rewrite":
            self._handle_operation_start_stream(
                self._start_feedback_rewrite_operation,
                player=True,
            )
            return
        if path == "/api/player/opening/rewrite":
            self._handle_operation_start_stream(
                self._start_opening_rewrite_operation,
                player=True,
            )
            return
        if path == "/api/player/event-rewards/choose":
            self._handle_player_json(
                lambda: self._choose_event_reward_from_request()
            )
            return
        if path == "/api/player/pending/discard":
            self._handle_player_json(lambda: self._discard_pending_turn())
            return
        if path == "/api/player/pending/edit":
            self._handle_player_json(lambda: self._save_pending_scene_edit())
            return
        if path == "/api/player/diagnostics":
            self._handle_player_json(
                lambda: record_player_diagnostic(_read_json(self))
            )
            return
        if path == "/api/player/records/update":
            self._handle_player_json(
                lambda: self._update_player_record()
            )
            return
        if path == "/api/player/core-memory":
            self._handle_player_json(
                lambda: save_core_memory_items(_read_json(self))
            )
            return
        if path == "/api/player/init":
            self._handle_operation_start_stream(
                self._start_initialization_operation,
                player=True,
            )
            return
        if path == "/api/player/init/campaign-setup":
            self._handle_operation_start_stream(
                self._start_campaign_setup_operation,
                player=True,
            )
            return
        if path == "/api/player/init/draft":
            self._handle_player_json(
                lambda: {
                    "draft": save_initialization_draft(_read_json(self))
                }
            )
            return
        if path == "/api/player/opening-presets/user/import":
            self._handle_player_json(
                lambda: validate_user_opening_preset_import(_read_json(self))
            )
            return
        if path == "/api/player/opening-presets/user/import/save":
            self._handle_player_json(
                lambda: import_user_opening_preset(_read_json(self)), campaign_scoped=False,
            )
            return
        if path.startswith("/api/player/opening-presets/user/") and path.endswith("/compile"):
            self._handle_preset_compile(path)
            return
        if path == "/api/player/opening-presets/user/campaign-setup":
            self._handle_player_json(
                lambda: {"campaign_setup": generate_preset_campaign_setup(_read_json(self)).model_dump(mode="json")},
                campaign_scoped=False,
            )
            return
        if path == "/api/player/opening-presets/user":
            self._handle_player_json(
                lambda: create_user_opening_preset(_read_json(self))
            )
            return
        if path.startswith("/api/player/opening-presets/user/"):
            preset_id = path.removeprefix("/api/player/opening-presets/user/")
            self._handle_player_json(
                lambda: update_user_opening_preset(preset_id, _read_json(self))
            )
            return
        if path == "/api/player/difficulty":
            self._handle_player_json(lambda: save_difficulty(_read_json(self)))
            return
        if path == "/api/player/dice-display":
            self._handle_player_json(lambda: save_dice_display(_read_json(self)))
            return
        if path == "/api/player/canon-validation":
            self._handle_player_json(
                lambda: save_canon_validation(_read_json(self))
            )
            return
        if path == "/api/player/composer-thinking":
            self._handle_player_json(
                lambda: save_composer_thinking(_read_json(self))
            )
            return
        if path == "/api/player/experience-mode":
            self._handle_player_json(
                lambda: save_experience_mode(_read_json(self))
            )
            return
        if path == "/api/player/reader-preferences":
            self._handle_player_json(lambda: save_reader_preferences(_read_json(self)))
            return
        if path == "/api/player/model-configs":
            self._handle_player_json(
                lambda: _model_config_guard(
                    lambda: save_model_config(_read_json(self))
                )
            )
            return
        if path == "/api/player/model-configs/test":
            self._handle_player_json(
                lambda: test_model_connection(_read_json(self))
            )
            return
        if path.startswith("/api/player/model-configs/") and path.endswith("/activate"):
            config_id = _path_id(path, "/api/player/model-configs/", "/activate")
            self._handle_player_json(
                lambda: _model_config_guard(
                    lambda: activate_model_config(config_id)
                )
            )
            return
        if path == "/api/player/saves/create":
            self._handle_player_json(
                lambda: player_saves_payload(create_save(_read_json(self)))
            )
            return
        if path == "/api/player/saves/switch":
            self._handle_player_json(
                lambda: player_saves_payload(switch_save(_read_json(self)))
            )
            return
        if path == "/api/player/saves/rename":
            self._handle_player_json(
                lambda: player_saves_payload(rename_save(_read_json(self)))
            )
            return
        if path == "/api/player/saves/copy":
            self._handle_player_json(
                lambda: player_saves_payload(copy_save(_read_json(self)))
            )
            return
        if path == "/api/player/saves/delete":
            self._handle_player_json(
                lambda: player_saves_payload(delete_save(_read_json(self)))
            )
            return
        if path == "/api/player/saves/import":
            query = parse_qs(parsed_url.query)
            self._handle_save_import(query.get("name", [""])[0])
            return
        if path == "/api/player/history/undo":
            self._handle_player_json(undo_last_turn)
            return
        if path == "/api/player/history/redo":
            self._handle_player_json(redo_last_turn)
            return
        self.send_error(404)

    def do_DELETE(self) -> None:
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        if path.startswith("/api/player/opening-presets/user/"):
            preset_id = path.removeprefix("/api/player/opening-presets/user/")
            if preset_id.endswith("/draft"):
                self._handle_player_json(
                    lambda: discard_user_opening_preset_draft(preset_id.removesuffix("/draft")),
                    campaign_scoped=False,
                )
            else:
                self._handle_player_json(
                    lambda: delete_user_opening_preset(preset_id), campaign_scoped=False,
                )
            return
        if path.startswith("/api/player/model-configs/"):
            config_id = _path_id(path, "/api/player/model-configs/", "")
            self._handle_player_json(
                lambda: _model_config_guard(
                    lambda: delete_model_config(config_id)
                )
            )
            return
        self.send_error(404)

    def log_message(self, format: str, *args: Any) -> None:
        print(f"[player-server] {self.address_string()} - {format % args}")

    def _static_file(self, path: Path, static_root: Path) -> None:
        try:
            resolved = path.resolve()
            root = static_root.resolve()
            if root not in resolved.parents and resolved != root:
                self.send_error(403)
                return
            if not resolved.is_file():
                self.send_error(404)
                return
            payload = resolved.read_bytes()
            content_type = mimetypes.guess_type(str(resolved))[0] or "application/octet-stream"
            if resolved.suffix == ".js":
                content_type = "text/javascript; charset=utf-8"
            elif resolved.suffix in {".html", ".css"}:
                content_type = f"{content_type}; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)
        except Exception:
            self.send_error(500)

    def _handle_preset_compile(self, path: str) -> None:
        self._send_sse_headers()
        try:
            preset_id = _path_id(path, "/api/player/opening-presets/user/", "/compile")
            events = compile_user_opening_preset_stream(preset_id, _read_json(self))
            try:
                for event in events:
                    self._write_sse_payload({"ok": True, **event})
                self._write_sse_payload({"ok": True, "step": "done"})
            finally:
                events.close()
        except _CLIENT_DISCONNECT_ERRORS:
            return
        except Exception as exc:
            _, code, message = describe_error(exc)
            try:
                self._write_sse_payload({"ok": False, "error": {"code": code, "message": message}})
            except _CLIENT_DISCONNECT_ERRORS:
                pass

    def _handle_player_json(self, fn, *, download_filename: str | None = None,
                            campaign_scoped: bool = True) -> None:
        try:
            data = fn()
            if download_filename is None:
                _json_response(self, 200, {"ok": True, "data": data})
            else:
                _json_response(self, 200, data, download_filename=download_filename)
        except Exception as exc:
            if campaign_scoped:
                status, code, message = _project_client_error(exc, label="player request")
            else:
                status, code, message = describe_error(exc)
            _json_response(
                self,
                status,
                {
                    "ok": False,
                    "error": {
                        "code": code,
                        "message": message,
                    },
                },
            )

    def _handle_save_export(self, save_id: str) -> None:
        temporary_path: Path | None = None
        response_started = False
        try:
            descriptor, raw_path = tempfile.mkstemp(prefix="loreloop-save-", suffix=".zip")
            os.close(descriptor)
            temporary_path = Path(raw_path)
            temporary_path.unlink()
            export_save_archive(save_id, temporary_path)
            saves = list_saves().get("saves", [])
            save = next((item for item in saves if item.get("save_id") == save_id), None)
            display_name = str(save.get("name", "LoreLoop-save")) if save else "LoreLoop-save"
            payload_size = temporary_path.stat().st_size
            with temporary_path.open("rb") as archive:
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(payload_size))
                    self.send_header(
                        "Content-Disposition",
                        f"attachment; filename=save.zip; filename*=UTF-8''{quote(display_name + '.zip')}",
                    )
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                except _CLIENT_DISCONNECT_ERRORS:
                    self.close_connection = True
                    return

                response_started = True
                for block in iter(lambda: archive.read(1024 * 1024), b""):
                    try:
                        self.wfile.write(block)
                    except _CLIENT_DISCONNECT_ERRORS:
                        self.close_connection = True
                        return
        except Exception as exc:
            if not response_started and not self.wfile.closed:
                status, code, message = _project_client_error(
                    exc,
                    label="save export",
                )
                _json_response(
                    self,
                    status,
                    {
                        "ok": False,
                        "error": {
                            "code": code,
                            "message": message,
                        },
                    },
                )
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def _handle_save_import(self, name: str) -> None:
        temporary_path: Path | None = None
        try:
            content_type = self.headers.get("Content-Type", "").split(";", 1)[0]
            if content_type not in {"application/zip", "application/octet-stream"}:
                raise ClientValidationError("Import body must be a ZIP archive")
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as exc:
                raise ClientValidationError("ZIP 上传长度无效，请重新选择文件。") from exc
            if length < 1 or length > 512 * 1024 * 1024:
                raise ClientValidationError("ZIP archive size must be between 1 byte and 512 MB")
            descriptor, raw_path = tempfile.mkstemp(prefix="loreloop-import-", suffix=".zip")
            temporary_path = Path(raw_path)
            remaining = length
            with os.fdopen(descriptor, "wb") as destination:
                while remaining:
                    block = self.rfile.read(min(1024 * 1024, remaining))
                    if not block:
                        raise ClientValidationError("ZIP upload ended before Content-Length")
                    destination.write(block)
                    remaining -= len(block)
            data = player_saves_payload(import_save_archive(temporary_path, name))
            _json_response(self, 200, {"ok": True, "data": data})
        except Exception as exc:
            status, code, message = _project_client_error(
                exc,
                label="save import",
            )
            _json_response(
                self,
                status,
                {
                    "ok": False,
                    "error": {
                        "code": code,
                        "message": message,
                    },
                },
            )
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    @staticmethod
    def _player_event(event: dict[str, Any]) -> dict[str, Any]:
        step = str(event.get("step", "progress"))
        data = event.get("data") or {}
        if step == "runtime_notice":
            public_data = {key: data.get(key) for key in ("notice_id", "code", "message", "operation_type", "created_at")}
        elif step == "narrative_checked":
            public_data = {"validation_skipped": bool(data.get("validation_skipped", False))}
        elif step == "operation_started":
            public_data = {
                "operation_id": data.get("operation_id"),
                "operation_type": data.get("operation_type"),
                "resumed": bool(data.get("resumed", False)),
            }
        elif step == "operation_events_truncated":
            public_data = {
                "first_available_sequence": data.get("first_available_sequence"),
            }
        elif step == "input_rejected":
            public_data = public_input_rejection(data)
        elif step == "action_parsed":
            parse_result = data.get("action_parse_result") or {}
            raw_actions = parse_result.get("atomic_actions") or []
            public_data = {
                "action_parse_result": {
                    "atomic_actions": [
                        {
                            "verb": a.get("verb"),
                            "target": a.get("target"),
                            "raw_text": a.get("raw_text"),
                        }
                        for a in raw_actions
                        if isinstance(a, dict)
                    ],
                },
            }
        elif step == "rolls_done":
            raw_rolls = data.get("roll_results") or []
            public_data = {
                "roll_results": [
                    {
                        "dice": r.get("dice"),
                        "value": r.get("value"),
                        "dice_sides": r.get("dice_sides"),
                        "raw_value": r.get("raw_value"),
                    }
                    for r in raw_rolls
                    if isinstance(r, dict)
                ],
            }
        elif step == "action_judgments_done":
            raw_judgments = data.get("action_judgments") or []
            public_data = {
                "action_judgments": [
                    {
                        "action_type": judgment.get("action_type"),
                        "outcome_band": judgment.get("outcome_band"),
                    }
                    for judgment in raw_judgments
                    if isinstance(judgment, dict)
                ],
            }
        elif step == "scene_text_delta":
            public_data = {"delta": data.get("delta", "")}
        elif step == "scene_stream_started":
            public_data = {
                "attempt": data.get("attempt", 1),
                "version_index": data.get("version_index"),
                "revision": bool(data.get("revision", False)),
            }
            if data.get("rewrite_mode") is not None:
                public_data["rewrite_mode"] = data.get("rewrite_mode")
        elif step == "llm_usage":
            public_data = {
                "task": data.get("task"),
                "call_index": data.get("call_index"),
                "attempt": data.get("attempt"),
                "input_tokens": data.get("input_tokens"),
                "output_tokens": data.get("output_tokens"),
                "total_tokens": data.get("total_tokens"),
                "cached_tokens": data.get("cached_tokens"),
                "cache_creation_tokens": data.get("cache_creation_tokens"),
                "cache_hit_rate": data.get("cache_hit_rate"),
                "reported": bool(data.get("reported", False)),
            }
        elif step in {
            "rephrase_started",
            "reroll_started",
            "feedback_rewrite_started",
            "opening_rewrite_started",
        }:
            public_data = {"version_index": data.get("version_index")}
        elif step == "feedback_rewrite_strategy_selected":
            public_data = {
                "strategy": data.get("strategy"),
                "reason_code": data.get("reason_code"),
            }
        elif step == "campaign_setup_done":
            public_data = {
                "config": data.get("config"),
                "campaign_setup": data.get("campaign_setup"),
            }
        elif step == "opening_foundation_ready":
            public_data = {"reused": bool(data.get("reused"))}
        elif step == "opening_settings_done":
            public_data = {
                "reused": bool(data.get("reused")),
                "count": int(data.get("count") or 0),
            }
        elif step == "initialization_pending":
            public_data = {
                "turn_id": data.get("turn_id"),
                "status": data.get("status"),
            }
        elif step == "scene_written":
            scene_result = data.get("scene_result") or {}
            public_data = {
                "turn_id": data.get("turn_id"),
                "group_id": data.get("group_id"),
                "version_index": data.get("version_index"),
                "turn_index": data.get("turn_index"),
                "scene_text": scene_result.get("scene_text", ""),
                "closing_prompt": scene_result.get("closing_prompt", ""),
            }
        elif step == "finish":
            public_data = {
                "turn_id": data.get("turn_id"),
                "status": data.get("status"),
                "action_preview": data.get("action_preview"),
                "state_update_warnings": data.get("state_update_warnings"),
            }
        else:
            public_data = {}
        return {"step": step, "data": public_data}

    @staticmethod
    def _player_operation(operation: dict[str, Any]) -> dict[str, Any]:
        metadata = operation.get("metadata") or {}
        policy = operation_policy(str(operation.get("operation_type", "")))
        public_metadata = {
            key: metadata[key] for key in ("user_input", "turn_id", "group_id", "stage", "difficulty")
            if metadata.get(key) is not None
        }
        if operation.get("status") == "succeeded" and metadata.get("input_rejection"):
            rejection = public_input_rejection(metadata["input_rejection"])
            if rejection["can_force_continue"]:
                runtime = get_campaign_runtime()
                staged = runtime.rejected_input
                rejection["can_force_continue"] = bool(
                    staged and staged.epoch == runtime.generation_cache_epoch
                    and staged.user_input == metadata.get("user_input")
                    and staged.rules.difficulty == metadata.get("difficulty")
                )
            public_metadata["input_rejection"] = rejection
        failure = {}
        if operation.get("status") == "failed":
            code, message = PlayerHandler._project_operation_failure(SimpleNamespace(**operation))
            failure = {"error": {"code": code, "message": message}}
        return {
            "operation_id": operation.get("operation_id"),
            "operation_type": operation.get("operation_type"),
            "status": operation.get("status"),
            "current_step": operation.get("current_step"),
            **failure,
            "submitted_at": operation.get("submitted_at"),
            "started_at": operation.get("started_at"),
            "recovery_kind": policy.recovery_kind,
            "metadata": public_metadata,
        }

    def _load_recoverable_player_operations(self) -> dict[str, Any]:
        newest_first = [
            operation
            for operation in list_operations(recoverable_only=True, limit=None)
            if operation.get("operation_type") in PLAYER_OPERATION_TYPES
        ]
        return {
            "operations": [
                self._player_operation(operation)
                for operation in reversed(newest_first)
            ]
        }

    @staticmethod
    def _operation_id_from_action_path(
        path: str,
        *,
        player: bool,
        action: str,
    ) -> str:
        parts = path.strip("/").split("/")
        expected_length = 5 if player else 4
        if len(parts) != expected_length or parts[-1] != action:
            raise ClientValidationError(f"Invalid Operation {action} path")
        operation_id = parts[-2].strip()
        if not operation_id:
            raise ClientValidationError("operation_id is required")
        return operation_id

    def _acknowledge_player_operation(self, path: str) -> dict[str, Any]:
        operation_id = self._operation_id_from_action_path(
            path,
            player=True,
            action="ack",
        )
        self._load_player_operation(operation_id)
        acknowledge_operation(operation_id)
        return {"operation_id": operation_id, "acknowledged": True}

    def _cancel_player_operation(self, path: str) -> dict[str, Any]:
        operation_id = self._operation_id_from_action_path(
            path,
            player=True,
            action="cancel",
        )
        self._load_player_operation(operation_id)
        return cancel_operation(operation_id)

    def _handle_player_operation_get(self, path: str, parsed_url) -> None:
        parts = path.strip("/").split("/")
        if len(parts) not in {4, 5}:
            self.send_error(404)
            return
        operation_id = parts[3].strip()
        if len(parts) == 5 and parts[4] == "events":
            self._handle_operation_event_stream(
                operation_id,
                parsed_url,
                player=True,
                resumed=True,
            )
            return
        if len(parts) == 4:
            self._handle_player_json(
                lambda: self._load_player_operation(operation_id)
            )
            return
        self.send_error(404)

    def _load_player_operation(self, operation_id: str) -> dict[str, Any]:
        operation = get_operation(operation_id)
        if (
            operation is None
            or operation.get("operation_type") not in PLAYER_OPERATION_TYPES
        ):
            raise ClientValidationError("Operation not found")
        public = self._player_operation(operation)
        if operation.get("status") == "succeeded":
            operation_type = operation["operation_type"]
            result = operation.get("result") or {}
            metadata = operation.get("metadata") or {}
            if operation_type == "initialization_campaign_setup":
                public["result"] = self._player_event({
                    "step": "campaign_setup_done", "data": result,
                })["data"]
            elif operation_policy(operation_type).recovery_kind == "generation":
                decision = metadata.get("rewrite_decision") or {}
                public["result"] = {
                    "turn_id": metadata.get("generated_turn_id"),
                    "strategy": decision.get("strategy"),
                    "reason_code": decision.get("reason_code"),
                }
        return {"operation": public}

    def _handle_operation_start_stream(self, starter, *, player: bool = False) -> None:
        try:
            operation_id = starter()
        except Exception as exc:
            self._write_operation_start_error(exc, player=player)
            return
        self._handle_operation_event_stream(
            operation_id,
            urlparse(self.path),
            player=player,
            resumed=False,
        )

    def _write_operation_start_error(self, exc: Exception, *, player: bool) -> None:
        self._send_sse_headers()
        _, code, message = _project_client_error(exc, label="operation start")
        error = {
            "ok": False,
            "error": {
                "code": code,
                "message": message,
            },
        }
        try:
            self._write_sse_payload(error)
        except _CLIENT_DISCONNECT_ERRORS:
            pass
        self.close_connection = True

    _PROVIDER_CODES = frozenset({
        "auth_failed",
        "permission_denied",
        "model_not_found",
        "thinking_unsupported",
        "rate_limited",
        "timeout",
        "endpoint_unreachable",
        "provider_error",
    })

    _TIMEOUT_OPERATION_LABELS = {
        "generation": "生成剧情",
        "rephrase": "重新措辞",
        "reroll": "重新判定",
        "feedback_rewrite": "意见重写",
        "opening_rewrite": "开场重写",
        "confirmation": "确认回合",
        "initialization_campaign_setup": "生成世界惯例",
        "initialization_opening": "生成开场",
    }

    @staticmethod
    def _timeout_message(operation_type: Any) -> str:
        label = PlayerHandler._TIMEOUT_OPERATION_LABELS.get(
            str(operation_type or ""), "模型请求"
        )
        seconds = int(FORMAL_LLM_CALL_TIMEOUT_SECONDS)
        if label == "模型请求":
            return f"模型请求超过{seconds}秒，已停止等待。"
        return f"{label}的模型请求超过{seconds}秒，已停止等待。"

    @staticmethod
    def _project_operation_failure(failed) -> tuple[str, str]:
        """Project a failed Operation snapshot into a player-safe (code, message)."""
        public_failure = (getattr(failed, "metadata", None) or {}).get("public_failure")
        if public_failure:
            if public_failure["code"] == "timeout":
                _, _, diagnostic = public_failure["message"].partition("\n")
                return "timeout", PlayerHandler._timeout_message(getattr(failed, "operation_type", None)) + "\n" + diagnostic
            return public_failure["code"], public_failure["message"]
        if failed is not None and failed.error_type == "timeout":
            return "timeout", PlayerHandler._timeout_message(
                getattr(failed, "operation_type", None)
            )
        if failed is not None and failed.error_type in PlayerHandler._PROVIDER_CODES:
            return failed.error_type, failed.error_message or "模型服务暂时不可用，请检查后重试。"
        if (
            failed is not None
            and failed.error_type == "ClientValidationError"
            and failed.error_message
        ):
            return "validation_error", failed.error_message
        return "operation_failed", "本地操作未能完成，请复制诊断信息以便排查。"

    def _handle_operation_event_stream(
        self,
        operation_id: str,
        parsed_url,
        *,
        player: bool = False,
        resumed: bool,
    ) -> None:
        try:
            after_sequence = max(
                0,
                int((parse_qs(parsed_url.query).get("after") or ["0"])[0]),
            )
        except (TypeError, ValueError):
            after_sequence = 0
        try:
            operations = get_campaign_runtime().operations
        except ClientValidationError as error:
            self._write_operation_start_error(error, player=player)
            return
        operation = operations.get(operation_id)
        if operation is None or (
            player
            and operation.operation_type not in PLAYER_OPERATION_TYPES
        ):
            self._write_operation_start_error(
                ClientValidationError("Operation not found"),
                player=player,
            )
            return

        self._send_sse_headers()
        started_event = {
            "step": "operation_started",
            "data": {
                "operation_id": operation.operation_id,
                "operation_type": operation.operation_type,
                "resumed": resumed,
            },
        }
        if player:
            started_event = self._player_event(started_event)
        try:
            self._write_sse_payload({"ok": True, **started_event, "sequence": 0})
            while True:
                batch = operations.read_events(
                    operation_id,
                    after_sequence=after_sequence,
                    wait_timeout=15,
                )
                if batch.truncated:
                    truncated_event = {
                        "step": "operation_events_truncated",
                        "data": {
                            "first_available_sequence": (
                                batch.first_available_sequence
                            ),
                        },
                    }
                    if player:
                        truncated_event = self._player_event(truncated_event)
                    self._write_sse_payload({"ok": True, **truncated_event})
                for stored_event in batch.events:
                    event = {
                        "step": stored_event.step,
                        "data": stored_event.data,
                    }
                    if player:
                        event = self._player_event(event)
                    self._write_sse_payload({
                        "ok": True,
                        **event,
                        "sequence": stored_event.sequence,
                    })
                    after_sequence = stored_event.sequence
                if batch.status == "succeeded":
                    self._write_sse_payload({"ok": True, "step": "done"})
                    break
                if batch.status == "cancelled":
                    self._write_sse_payload({
                        "ok": True,
                        "step": "operation_cancelled",
                        "data": {},
                    })
                    self._write_sse_payload({"ok": True, "step": "done"})
                    break
                if batch.status == "failed":
                    failed = operations.get(operation_id)
                    code, message = self._project_operation_failure(failed)
                    error = {
                        "ok": False,
                        "error": {
                            "code": code,
                            "message": message,
                        },
                    }
                    self._write_sse_payload(error)
                    break
                if not batch.events:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
        except _CLIENT_DISCONNECT_ERRORS:
            pass
        except Exception as exc:
            _, code, message = _project_client_error(exc, label="operation stream")
            error = {
                "ok": False,
                "error": {
                    "code": code,
                    "message": message,
                },
            }
            try:
                self._write_sse_payload(error)
            except Exception:
                pass
        self.close_connection = True

    def _send_sse_headers(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

    def _write_sse_payload(self, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, ensure_ascii=False)
        self.wfile.write(f"data: {encoded}\n\n".encode("utf-8"))
        self.wfile.flush()

    def _start_generate_operation(self) -> str:
        payload = _read_json(self)
        user_input = str(payload.get("user_input", "")).strip()
        if not user_input:
            raise ClientValidationError("user_input is required")
        request_id = str(payload.get("request_id", "")).strip() or None
        return start_generation_operation(
            user_input,
            difficulty=payload.get("difficulty"),
            max_chars=payload.get("max_chars"),
            confirm_rejected_input=payload.get("confirm_rejected_input") is True,
            request_id=request_id,
        )

    def _start_player_confirmation_operation(self) -> str:
        payload = _read_json(self)
        turn_id = str(payload.get("turn_id", "")).strip()
        if not turn_id:
            raise ClientValidationError("turn_id is required")
        scene_text = payload.get("scene_text")
        if scene_text is not None:
            scene_text = str(scene_text).strip()
        request_id = str(payload.get("request_id", "")).strip() or None
        return start_confirmation_operation(
            turn_id,
            write_db=True,
            scene_text=scene_text,
            request_id=request_id,
        )

    def _start_campaign_setup_operation(self) -> str:
        payload = _read_json(self)
        request_id = str(payload.pop("request_id", "")).strip() or None
        return start_campaign_setup_operation(payload, request_id=request_id)

    def _start_initialization_operation(self) -> str:
        payload = _read_json(self)
        request_id = str(payload.pop("request_id", "")).strip() or None
        return start_initialization_operation(payload, request_id=request_id)

    def _retry_request(self) -> tuple[str, str | None]:
        payload = _read_json(self)
        turn_id = str(payload.get("turn_id", "")).strip()
        if not turn_id:
            raise ClientValidationError("turn_id is required")
        request_id = str(payload.get("request_id", "")).strip() or None
        return turn_id, request_id

    def _start_rephrase_operation(self) -> str:
        turn_id, request_id = self._retry_request()
        return start_rephrase_operation(turn_id, request_id=request_id)

    def _start_reroll_operation(self) -> str:
        turn_id, request_id = self._retry_request()
        return start_reroll_operation(turn_id, request_id=request_id)

    def _start_opening_rewrite_operation(self) -> str:
        turn_id, request_id = self._retry_request()
        return start_opening_rewrite_operation(
            turn_id,
            request_id=request_id,
        )

    def _start_feedback_rewrite_operation(self) -> str:
        payload = _read_json(self)
        turn_id = str(payload.get("turn_id", "")).strip()
        raw_source_scene_text = payload.get("source_scene_text")
        if not isinstance(raw_source_scene_text, str):
            raise ClientValidationError("source_scene_text must be a string")
        source_scene_text = raw_source_scene_text.strip()
        raw_user_feedback = payload.get("user_feedback")
        if not isinstance(raw_user_feedback, str):
            raise ClientValidationError("user_feedback must be a string")
        user_feedback = raw_user_feedback.strip()
        if not turn_id:
            raise ClientValidationError("turn_id is required")
        if not source_scene_text:
            raise ClientValidationError("source_scene_text is required")
        if not user_feedback:
            raise ClientValidationError("user_feedback is required")
        request_id = str(payload.get("request_id", "")).strip() or None
        return start_feedback_rewrite_operation(
            turn_id,
            source_scene_text=source_scene_text,
            user_feedback=user_feedback,
            request_id=request_id,
        )

    def _choose_event_reward_from_request(self):
        payload = _read_json(self)
        option_id = payload.get("option_id")
        return choose_event_reward(
            offer_id=str(payload.get("offer_id", "")),
            option_id=None if option_id is None else str(option_id),
        )

    def _discard_pending_turn(self):
        payload = _read_json(self)
        turn_id = str(payload.get("turn_id", "")).strip()
        if not turn_id:
            raise ClientValidationError("turn_id is required")
        return discard_pending_turn(turn_id)

    def _save_pending_scene_edit(self):
        payload = _read_json(self)
        turn_id = str(payload.get("turn_id", "")).strip()
        if not turn_id:
            raise ClientValidationError("turn_id is required")
        scene_text = payload.get("scene_text")
        if scene_text is not None and not isinstance(scene_text, str):
            raise ClientValidationError("scene_text must be a string or null")
        return save_pending_scene_edit(turn_id, scene_text)

    def _update_player_record(self):
        payload = _read_json(self)
        kind = str(payload.get("kind", "")).strip()
        record_id = str(payload.get("record_id", "")).strip()
        return update_player_record(
            kind,
            record_id,
            payload.get("payload"),
            view=payload.get("view", "general"),
        )


class TokenAuthedPlayerHandler(PlayerHandler):
    """Player surface that requires a session token (and a loopback Host)."""

    session_token = ""

    def _valid_token(self) -> bool:
        supplied = self.headers.get("X-LoreLoop-Token", "")
        return bool(self.session_token) and hmac.compare_digest(
            supplied,
            self.session_token,
        )

    def _valid_host(self) -> bool:
        expected = f"127.0.0.1:{self.server.server_address[1]}"
        return hmac.compare_digest(self.headers.get("Host", ""), expected)


class DesktopPlayerHandler(TokenAuthedPlayerHandler):
    """Authenticated loopback-only player surface used by the desktop shell."""

    def do_GET(self) -> None:
        if not self._valid_host():
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        path = urlparse(self.path).path
        if path == "/":
            self._desktop_player_index()
            return
        if path.startswith("/assets/"):
            super().do_GET()
            return
        if path.startswith("/api/player/"):
            if not self._valid_token():
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            super().do_GET()
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        if not self._valid_host():
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        path = urlparse(self.path).path
        if not path.startswith("/api/player/"):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if not self._valid_token():
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        super().do_POST()

    def do_DELETE(self) -> None:
        if not self._valid_host():
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        path = urlparse(self.path).path
        if not path.startswith("/api/player/"):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if not self._valid_token():
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        super().do_DELETE()

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _desktop_player_index(self) -> None:
        self._serve_player_index(inject_token=True)


def make_player_handler(session_token: str) -> type[DesktopPlayerHandler]:
    clean_token = str(session_token).strip()
    if not clean_token:
        raise ValueError("desktop session token cannot be empty")

    class ConfiguredDesktopPlayerHandler(DesktopPlayerHandler):
        session_token = clean_token

    return ConfiguredDesktopPlayerHandler
