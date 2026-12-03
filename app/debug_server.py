from __future__ import annotations

import html
import secrets
import sys
from http import HTTPStatus
from http.server import ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.api import (
    acknowledge_operation,
    create_save,
    get_maintenance_job,
    get_operation,
    list_maintenance_jobs,
    list_operations,
    list_saves,
    load_debug_state,
    preview_initialization_config,
    redo_last_turn,
    save_difficulty,
    save_max_chars,
    start_confirmation_operation,
    switch_save,
    undo_last_turn,
)
from app.core.llm import TraceLogger
from app.player_server import (
    PlayerHandler,
    TOKEN_META,
    TokenAuthedPlayerHandler,
    _json_response,
    _read_json,
)
from app.runtime.app_paths import APP_PATHS, validate_debug_resource_paths
from app.runtime.session import get_campaign_runtime

# python -m app.debug_server

DEBUG_STATIC_DIR = APP_PATHS.debug_static_dir
validate_debug_resource_paths(APP_PATHS)

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


class DebugHandler(TokenAuthedPlayerHandler):
    """Development-only routes layered on top of the player HTTP surface.

    All ``/api/*`` routes require the session token generated at startup; the
    token is injected into the ``/debug`` console page only when the server is
    bound to a loopback address.
    """

    def do_GET(self) -> None:
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        if path == "/":
            if self._bound_to_loopback() and not self._valid_host():
                self._forbidden()
                return
            self._serve_player_index(inject_token=self._bound_to_loopback())
            return
        if path in {"/debug", "/debug/"}:
            if self._bound_to_loopback() and not self._valid_host():
                self._forbidden()
                return
            self._debug_index()
            return
        if path.startswith("/debug-assets/"):
            self._static_file(
                DEBUG_STATIC_DIR / path.removeprefix("/debug-assets/"),
                DEBUG_STATIC_DIR,
            )
            return
        if path.startswith("/api/") and not self._authorized():
            self._forbidden()
            return
        if path == "/api/state":
            self._handle_json(load_debug_state)
            return
        if path == "/api/saves":
            self._handle_json(list_saves)
            return
        if path == "/api/traces":
            self._handle_json(self._load_traces)
            return
        if path == "/api/maintenance-jobs":
            self._handle_json(self._load_maintenance_jobs)
            return
        if path == "/api/operations/recoverable":
            self._handle_json(
                lambda: {
                    "operations": list_operations(recoverable_only=True)
                }
            )
            return
        if path.startswith("/api/operations/"):
            self._handle_operation_get(path, parsed_url)
            return
        super().do_GET()

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path.startswith("/api/") and not self._authorized():
            self._forbidden()
            return
        if path.startswith("/api/operations/") and path.endswith("/ack"):
            self._handle_json(lambda: self._acknowledge_operation(path))
            return
        if path == "/api/generate":
            self._handle_operation_start_stream(self._start_generate_operation)
            return
        if path == "/api/confirm":
            self._handle_operation_start_stream(
                self._start_confirmation_operation,
            )
            return
        if path == "/api/rephrase":
            self._handle_operation_start_stream(self._start_rephrase_operation)
            return
        if path == "/api/reroll":
            self._handle_operation_start_stream(self._start_reroll_operation)
            return
        if path == "/api/pending/discard":
            self._handle_json(self._discard_pending_turn)
            return
        if path == "/api/init/preview":
            self._handle_json(
                lambda: preview_initialization_config(_read_json(self))
            )
            return
        if path == "/api/init/campaign-setup":
            self._handle_operation_start_stream(
                self._start_campaign_setup_operation,
            )
            return
        if path == "/api/init/apply":
            self._handle_operation_start_stream(
                self._start_initialization_operation,
            )
            return
        if path == "/api/difficulty":
            self._handle_json(lambda: save_difficulty(_read_json(self)))
            return
        if path == "/api/max-chars":
            self._handle_json(lambda: save_max_chars(_read_json(self)))
            return
        if path == "/api/saves/create":
            self._handle_json(lambda: create_save(_read_json(self)))
            return
        if path == "/api/saves/switch":
            self._handle_json(lambda: switch_save(_read_json(self)))
            return
        if path == "/api/history/undo":
            self._handle_json(undo_last_turn)
            return
        if path == "/api/history/redo":
            self._handle_json(redo_last_turn)
            return
        super().do_POST()

    def do_DELETE(self) -> None:
        path = urlparse(self.path).path
        if path.startswith("/api/") and not self._authorized():
            self._forbidden()
            return
        super().do_DELETE()

    def log_message(self, format: str, *args: Any) -> None:
        print(f"[debug-server] {self.address_string()} - {format % args}")

    def _bound_to_loopback(self) -> bool:
        server = getattr(self, "server", None)
        host = getattr(server, "server_address", (None, None))[0]
        return str(host) in _LOOPBACK_HOSTS

    def _valid_host(self) -> bool:
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in {
            f"127.0.0.1:{port}",
            f"localhost:{port}",
            f"[::1]:{port}",
        }

    def _authorized(self) -> bool:
        if not self._valid_token():
            return False
        if self._bound_to_loopback() and not self._valid_host():
            return False
        return True

    def _forbidden(self) -> None:
        _json_response(
            self,
            HTTPStatus.FORBIDDEN,
            {
                "ok": False,
                "error": {
                    "code": "forbidden",
                    "message": "未授权的访问。",
                    "recoverable": False,
                },
            },
        )

    def _debug_index(self) -> None:
        template = (DEBUG_STATIC_DIR / "index.html").read_text(encoding="utf-8")
        token = self.session_token if self._bound_to_loopback() else ""
        token_meta = (
            '<meta name="loreloop-session-token" content="'
            + html.escape(token, quote=True)
            + '" />'
        )
        payload = template.replace(TOKEN_META, token_meta, 1).encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def _handle_json(self, fn) -> None:
        try:
            _json_response(self, 200, {"ok": True, "data": fn()})
        except Exception as exc:
            from app.player_server import _project_client_error
            status, code, message = _project_client_error(exc, label="debug request")
            _json_response(self, status, {"ok": False, "error": {"code": code, "message": message}})

    def _acknowledge_operation(self, path: str) -> dict[str, Any]:
        operation_id = self._operation_id_from_action_path(
            path,
            player=False,
            action="ack",
        )
        return {"operation": acknowledge_operation(operation_id)}

    def _handle_operation_get(self, path: str, parsed_url) -> None:
        parts = path.strip("/").split("/")
        if len(parts) not in {3, 4}:
            self.send_error(404)
            return
        operation_id = parts[2].strip()
        if len(parts) == 4 and parts[3] == "events":
            self._handle_operation_event_stream(
                operation_id,
                parsed_url,
                resumed=True,
            )
            return
        if len(parts) == 3:
            self._handle_json(lambda: {"operation": get_operation(operation_id)})
            return
        self.send_error(404)

    def _load_traces(self) -> dict[str, Any]:
        params = parse_qs(urlparse(self.path).query)
        trace_id = (params.get("trace_id") or [""])[0]
        if not trace_id:
            raise ValueError("trace_id is required")
        return {
            "trace_id": trace_id,
            "traces": TraceLogger().read_traces(trace_id=trace_id),
        }

    def _load_maintenance_jobs(self) -> dict[str, Any]:
        params = parse_qs(urlparse(self.path).query)
        job_id = (params.get("job_id") or [""])[0].strip()
        if job_id:
            return {"job": get_maintenance_job(job_id)}
        status = (params.get("status") or [""])[0].strip() or None
        job_type = (params.get("job_type") or [""])[0].strip() or None
        try:
            limit = max(1, min(200, int((params.get("limit") or ["100"])[0])))
        except (TypeError, ValueError):
            limit = 100
        return {
            "jobs": list_maintenance_jobs(
                status=status,
                job_type=job_type,
                limit=limit,
            ),
            "status_counts": get_campaign_runtime().operations.status_counts(
                operation_type="maintenance_scene_summary",
            ),
        }

    def _start_confirmation_operation(self) -> str:
        payload = _read_json(self)
        turn_id = str(payload.get("turn_id", "")).strip()
        if not turn_id:
            raise ValueError("turn_id is required")
        scene_text = payload.get("scene_text")
        if scene_text is not None:
            scene_text = str(scene_text).strip()
        request_id = str(payload.get("request_id", "")).strip() or None
        return start_confirmation_operation(
            turn_id,
            write_db=bool(payload.get("write_db", True)),
            scene_text=scene_text,
            request_id=request_id,
        )

def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Run LoreLoop (续章).")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--allow-external",
        action="store_true",
        help=(
            "允许绑定到非回环地址。API 需要访问令牌，且令牌不会注入到 "
            "Debug 控制台页面，需由客户端手动携带 X-LoreLoop-Token。"
            "注意：传输为明文 HTTP，仅限可信局域网使用，禁止跨不可信网络。"
        ),
    )
    args = parser.parse_args()

    if args.host not in _LOOPBACK_HOSTS and not args.allow_external:
        parser.error(
            f"--host {args.host!r} 是非回环地址，需要显式 --allow-external"
        )

    token = secrets.token_hex(32)
    DebugHandler.session_token = token

    server = ThreadingHTTPServer((args.host, args.port), DebugHandler)
    print(f"LoreLoop / 续章: http://{args.host}:{args.port}")
    print(f"Debug Console: http://{args.host}:{args.port}/debug")
    if args.host in _LOOPBACK_HOSTS:
        print("访问令牌已注入到 Debug 控制台页面。")
    else:
        print("=" * 60)
        print("⚠ 已绑定到非回环地址，Debug 控制台不会内置访问令牌。")
        print(f"  访问令牌: {token}")
        print("  请在 Debug 控制台首次调用 API 时手动输入，或由客户端携带")
        print("  X-LoreLoop-Token 请求头访问。")
        print("  ⚠ 传输为明文 HTTP：仅限可信局域网，禁止跨不可信网络使用。")
        print("=" * 60)
    server.serve_forever()


if __name__ == "__main__":
    main()
