"""Loopback-only HTTP + SSE server exposing AutoClickerController to the Web UI."""

from __future__ import annotations

import json
import queue
import re
import secrets
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from ..controller import AutoClickerController, EventQueue
from . import get_resource_path

HOST = "127.0.0.1"
KEEPALIVE_SEC = 15.0
MAX_BODY_BYTES = 1_000_000

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}

CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)

ERROR_STATUS = {
    "busy": HTTPStatus.CONFLICT,
    "not_found": HTTPStatus.NOT_FOUND,
    "invalid": HTTPStatus.BAD_REQUEST,
}

POINT_ROUTE = re.compile(r"/api/points/(\d{1,6})(?:/(move|jump))?")

# GET endpoints opened by EventSource or a plain link, which cannot send headers.
QUERY_TOKEN_PATHS = ("/api/events", "/api/preset/export")


class ApiError(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


def _number(body: dict[str, Any], key: str, default: Any = ...) -> Any:
    value = body.get(key, default)
    if value is ...:
        raise ApiError(HTTPStatus.BAD_REQUEST, f"Thiếu trường: {key}")
    if value is default:
        return value
    # The magnitude check also rejects NaN and infinity.
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not abs(value) < 1e9:
        raise ApiError(HTTPStatus.BAD_REQUEST, f"Giá trị không hợp lệ: {key}")
    return value


def _text(body: dict[str, Any], key: str) -> str | None:
    value = body.get(key)
    if value is not None and not isinstance(value, str):
        raise ApiError(HTTPStatus.BAD_REQUEST, f"Giá trị không hợp lệ: {key}")
    return value


class _HTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, app: WebUIServer, port: int) -> None:
        self.app = app
        super().__init__((HOST, port), _Handler)

    def handle_error(self, request: Any, client_address: Any) -> None:
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


class WebUIServer:
    """Serves the static UI and the token-protected JSON API on 127.0.0.1."""

    def __init__(
        self,
        controller: AutoClickerController,
        port: int = 0,
        static_dir: Path | None = None,
    ) -> None:
        self.controller = controller
        self.token = secrets.token_urlsafe(24)
        self.static_dir = (
            static_dir or get_resource_path("auto_clicker/webui/static")
        ).resolve()
        self._streams: set[EventQueue] = set()
        self._streams_lock = threading.Lock()
        self._stopping = False
        self._thread: threading.Thread | None = None
        self._httpd = _HTTPServer(self, port)

    @property
    def port(self) -> int:
        return self._httpd.server_address[1]

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.port}/"

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._httpd.serve_forever,
                kwargs={"poll_interval": 0.1},
                name="WebUIServer",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        with self._streams_lock:
            if self._stopping:
                return
            self._stopping = True
            for stream in self._streams:
                stream.push(None)
        if self._thread is not None:
            self._httpd.shutdown()
            self._thread.join(timeout=2.0)
        self._httpd.server_close()

    def open_stream(self) -> EventQueue | None:
        with self._streams_lock:
            if self._stopping:
                return None
            stream = self.controller.subscribe()
            self._streams.add(stream)
            return stream

    def close_stream(self, stream: EventQueue) -> None:
        self.controller.unsubscribe(stream)
        with self._streams_lock:
            self._streams.discard(stream)

    def token_matches(self, candidate: str | None) -> bool:
        return candidate is not None and secrets.compare_digest(
            candidate.encode("utf-8", "replace"), self.token.encode()
        )

    def render_index(self) -> bytes:
        html = (self.static_dir / "index.html").read_text(encoding="utf-8")
        html = html.replace("__AC_TOKEN__", self.token)
        html = html.replace("__AC_THEME__", self.controller.theme or "")
        return html.encode("utf-8")


class _Handler(BaseHTTPRequestHandler):
    server: _HTTPServer
    server_version = "AutoClicker"
    sys_version = ""
    timeout = 30  # a stalled client must not pin its thread forever

    @property
    def app(self) -> WebUIServer:
        return self.server.app

    def log_message(self, format: str, *args: Any) -> None:
        pass

    # ------------------------------------------------------------------
    # Dispatch
    # ------------------------------------------------------------------
    def do_GET(self) -> None:
        self._dispatch(self._handle_get)

    def do_POST(self) -> None:
        self._dispatch(self._handle_write)

    def do_PUT(self) -> None:
        self._dispatch(self._handle_write)

    def do_DELETE(self) -> None:
        self._dispatch(self._handle_write)

    def _dispatch(self, handler: Any) -> None:
        try:
            # Drain the body first: closing with unread data can reset the connection
            # before the client has seen an error response.
            raw = self._read_body()
            # Blocks DNS rebinding: a hostile page resolving its own domain to
            # 127.0.0.1 would otherwise be able to read the token from "/".
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].lower()
            if host not in (HOST, "localhost"):
                raise ApiError(HTTPStatus.FORBIDDEN, "Host không hợp lệ")
            url = urlsplit(self.path)
            if url.path.startswith("/api/"):
                self._require_token(url.path, url.query)
            handler(url.path, raw)
        except ApiError as exc:
            self._send_json({"ok": False, "error": str(exc)}, exc.status)

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Content-Length không hợp lệ")
        if length > MAX_BODY_BYTES:
            raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Dữ liệu quá lớn")
        return self.rfile.read(length) if length else b""

    def _require_token(self, path: str, query: str) -> None:
        if self.app.token_matches(self.headers.get("X-AC-Token")):
            return
        if self.command == "GET" and path in QUERY_TOKEN_PATHS:
            if self.app.token_matches(parse_qs(query).get("token", [None])[0]):
                return
        raise ApiError(HTTPStatus.FORBIDDEN, "Thiếu hoặc sai mã truy cập")

    # ------------------------------------------------------------------
    # Responses
    # ------------------------------------------------------------------
    def _send(
        self,
        body: bytes,
        content_type: str,
        status: HTTPStatus = HTTPStatus.OK,
        extra: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, data: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send(body, "application/json; charset=utf-8", status)

    def _send_result(self, result: dict[str, Any]) -> None:
        status = HTTPStatus.OK if result["ok"] else ERROR_STATUS[result["error_kind"]]
        self._send_json(result, status)

    # ------------------------------------------------------------------
    # GET
    # ------------------------------------------------------------------
    def _handle_get(self, path: str, _raw: bytes) -> None:
        if path == "/":
            self._send(self.app.render_index(), MIME_TYPES[".html"])
        elif path.startswith("/static/"):
            self._send_static(path.removeprefix("/static/"))
        elif path == "/api/state":
            self._send_json(self.app.controller.get_state())
        elif path == "/api/events":
            self._stream_events()
        elif path == "/api/preset/export":
            self._send(
                self.app.controller.export_config_json().encode("utf-8"),
                "application/json; charset=utf-8",
                extra={"Content-Disposition": 'attachment; filename="auto-clicker-preset.json"'},
            )
        else:
            raise ApiError(HTTPStatus.NOT_FOUND, "Không tìm thấy")

    def _send_static(self, encoded: str) -> None:
        root = self.app.static_dir
        try:
            target = (root / unquote(encoded)).resolve()
        except (ValueError, OSError):  # e.g. embedded NUL byte
            raise ApiError(HTTPStatus.NOT_FOUND, "Không tìm thấy") from None
        if not target.is_relative_to(root):
            raise ApiError(HTTPStatus.FORBIDDEN, "Đường dẫn không hợp lệ")
        mime = MIME_TYPES.get(target.suffix)
        if mime is None or not target.is_file():
            raise ApiError(HTTPStatus.NOT_FOUND, "Không tìm thấy")
        self._send(target.read_bytes(), mime)

    def _write_event(self, event: dict[str, Any]) -> None:
        data = json.dumps(event["data"], ensure_ascii=False)
        self.wfile.write(f"event: {event['type']}\ndata: {data}\n\n".encode())
        self.wfile.flush()

    def _stream_events(self) -> None:
        stream = self.app.open_stream()
        if stream is None:
            raise ApiError(HTTPStatus.SERVICE_UNAVAILABLE, "Đang tắt")
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self._write_event({"type": "state", "data": self.app.controller.get_state()})
            while True:
                try:
                    event = stream.get(timeout=KEEPALIVE_SEC)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                if event is None:
                    return
                self._write_event(event)
                if stream.lossy:
                    stream.lossy = False
                    self._write_event(
                        {"type": "state", "data": self.app.controller.get_state()}
                    )
        except (ConnectionError, TimeoutError):
            pass  # client went away
        finally:
            self.app.close_stream(stream)

    # ------------------------------------------------------------------
    # POST / PUT / DELETE
    # ------------------------------------------------------------------
    def _handle_write(self, path: str, raw: bytes) -> None:
        ctl = self.app.controller

        if self.command == "POST" and path == "/api/preset/import":
            self._send_result(ctl.import_config_json(raw.decode("utf-8-sig", "replace")))
            return

        body = self._parse_object(raw)
        match = POINT_ROUTE.fullmatch(path)
        if match is not None:
            self._send_result(self._point_action(int(match[1]), match[2], body))
            return
        if self.command != "POST":
            raise ApiError(HTTPStatus.NOT_FOUND, "Không tìm thấy")

        if path == "/api/ui":
            if not ctl.set_theme(_text(body, "theme") or ""):
                raise ApiError(HTTPStatus.BAD_REQUEST, "Giao diện không hợp lệ")
            self._send_json({"ok": True})
            return

        actions = {
            "/api/config": lambda: ctl.update_config(body),
            "/api/preset/apply": lambda: ctl.apply_preset(_text(body, "id") or ""),
            "/api/reset": ctl.reset_defaults,
            "/api/points": lambda: ctl.add_point(
                _number(body, "x"),
                _number(body, "y"),
                label=_text(body, "label"),
                source=_text(body, "source") or "",
            ),
            "/api/points/clear": ctl.clear_points,
            "/api/picker/open": lambda: ctl.open_picker(_text(body, "mode") or "point"),
            "/api/picker/delayed": lambda: ctl.toggle_delayed_capture(
                int(_number(body, "seconds", 3))
            ),
            "/api/engine/start": ctl.start,
            "/api/engine/stop": ctl.stop,
            "/api/engine/toggle": ctl.toggle_start_stop,
            "/api/engine/pause": ctl.toggle_pause,
            "/api/engine/test-move": ctl.test_move,
            "/api/engine/test-click": ctl.test_click,
            "/api/logs/clear": ctl.clear_logs,
        }
        action = actions.get(path)
        if action is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "Không tìm thấy")
        self._send_result(action())

    @staticmethod
    def _parse_object(raw: bytes) -> dict[str, Any]:
        if not raw.strip():
            return {}
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):
            raise ApiError(HTTPStatus.BAD_REQUEST, "JSON không hợp lệ") from None
        if not isinstance(body, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "JSON phải là một đối tượng")
        return body

    def _point_action(self, index: int, action: str | None, body: dict[str, Any]) -> dict[str, Any]:
        ctl = self.app.controller
        if self.command == "POST" and action == "move":
            return ctl.reorder_point(index, int(_number(body, "delta")))
        if self.command == "POST" and action == "jump":
            return ctl.jump_to_point(index)
        if self.command == "PUT" and action is None:
            return ctl.update_point(
                index,
                x=_number(body, "x", None),
                y=_number(body, "y", None),
                label=_text(body, "label"),
            )
        if self.command == "DELETE" and action is None:
            return ctl.delete_point(index)
        raise ApiError(HTTPStatus.NOT_FOUND, "Không tìm thấy")
