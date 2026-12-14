"""HTTP plumbing for the control panel: routes, SSE stream and page asset."""

from __future__ import annotations

import json
import mimetypes
import socket
import sys
import threading
import webbrowser
from uuid import UUID
from urllib.parse import parse_qs
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any

from loguru import logger

from ..core.control import PanelControl
from ..core.monitor import PARADIGM, STREAMS
from ..core.params import ConfigError
from .log_buffer import LogBuffer
from .schema import config_payload
from .sse import stream

MAX_REQUEST_BYTES = 1024 * 1024

class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # http.server enables SO_REUSEADDR, which on Windows lets a second process
    # bind the same port and silently steal connections; an exclusive bind
    # makes a port clash fail loudly instead.
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, address, handler):
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, handler)

    def server_bind(self) -> None:
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()



# ----------------------------------------------------------------------
# HTTP plumbing
# ----------------------------------------------------------------------
STATIC_PREFIX = "/assets/"


def _static_file(station: PanelControl, relative: str) -> bytes | None:
    """Read a file from the running paradigm's built web UI.

    Every paradigm ships its own front end in ``<paradigm>.webui/static``; the
    panel resolves the package through the paradigm instead of hard-coding one
    bundle, so serving a different paradigm serves a different page.
    """
    parts = [part for part in relative.split("/") if part not in ("", ".", "..")]
    if not parts:
        parts = ["index.html"]
    package = getattr(station.paradigm, "webui_package", "")
    if not package:
        logger.warning(
            "paradigm {!r} declares no web UI package", station.paradigm.name
        )
        return None
    try:
        root = resources.files(package).joinpath("static")
    except (ImportError, TypeError):
        logger.warning("web UI package {!r} is not importable", package)
        return None
    candidate = root
    for part in parts:
        candidate = candidate.joinpath(part)
    if not candidate.is_file():
        return None
    return candidate.read_bytes()


def _content_type(name: str) -> str:
    guessed, _ = mimetypes.guess_type(name)
    if guessed is None:
        return "application/octet-stream"
    if guessed.startswith("text/") or guessed in (
        "application/javascript",
        "application/json",
    ):
        return f"{guessed}; charset=utf-8"
    return guessed


def _make_handler(station: PanelControl, logs: LogBuffer, closed: threading.Event) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "bcimi-station"

        def do_GET(self) -> None:
            path, _, query = self.path.partition("?")
            try:
                if path in ("/", "/index.html"):
                    self._send(
                        HTTPStatus.OK,
                        _static_file(station, "index.html") or b"missing bundle",
                        "text/html; charset=utf-8",
                    )
                elif path.startswith(STATIC_PREFIX):
                    relative = path[len(STATIC_PREFIX) :]
                    body = _static_file(station, f"assets/{relative}")
                    if body is None:
                        self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                    else:
                        self._send(HTTPStatus.OK, body, _content_type(relative))
                elif path in ("/app", "/app/"):
                    self.send_response(HTTPStatus.FOUND)
                    self.send_header("Location", "/")
                    self.end_headers()
                elif path == "/api/state":
                    self._json(HTTPStatus.OK, {**station.snapshot(), "logs": logs.since(0)[0]})
                elif path == "/api/config":
                    self._json(HTTPStatus.OK, config_payload(station))
                elif path.startswith("/api/runs/") and path.endswith("/session-config"):
                    run_id = path[len("/api/runs/") : -len("/session-config")]
                    try:
                        name, body = station.session_config_file(str(UUID(run_id)))
                    except (ValueError, KeyError, OSError) as exc:
                        self._json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                    else:
                        self._download(name, body)
                elif path == "/events":
                    self._events()
                else:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                return  # browser tab closed

        def do_POST(self) -> None:
            path, _, query = self.path.partition("?")
            try:
                if path == "/api/start":
                    payload = self._read_json()
                    self._json(HTTPStatus.OK, station.start(payload))
                elif path in ("/api/stop", "/api/run/streams", "/api/run/enter"):
                    raw_id = self._read_json().get("run_id")
                    if not isinstance(raw_id, str):
                        raise ValueError("run_id 必须是 UUID 字符串")
                    run_id = str(UUID(raw_id))
                    if path == "/api/stop":
                        self._json(HTTPStatus.OK, {"ok": True, "stopping": station.stop(run_id)})
                    else:
                        step = STREAMS if path == "/api/run/streams" else PARADIGM
                        self._json(HTTPStatus.OK, station.advance(run_id, step))
                elif path == "/api/devices/validate":
                    self._json(HTTPStatus.OK, station.validate_devices(self._read_json()))
                elif path == "/api/reward/test":
                    self._json(HTTPStatus.OK, station.reward_self_test(self._read_json()))
                elif path == "/api/config/import":
                    payload = self._read_json()
                    content = payload.get("content")
                    if not isinstance(content, str):
                        raise ValueError("content must be the file text")
                    filename = payload.get("filename") or "imported.toml"
                    if not isinstance(filename, str):
                        raise ValueError("filename must be a string")
                    self._json(
                        HTTPStatus.OK,
                        {**station.import_config(filename, content.encode("utf-8")),
                         "config": config_payload(station)},
                    )
                elif path == "/api/config/reset":
                    station.reset_draft()
                    self._json(HTTPStatus.OK, config_payload(station))
                elif path == "/api/config/export":
                    fmt = (parse_qs(query).get("format") or ["session"])[0]
                    name, text = station.export_config(self._read_json(), fmt)
                    self._download(name, text.encode("utf-8"))
                else:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            except ConfigError as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "field": exc.field})
            except (TypeError, ValueError) as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except RuntimeError as exc:
                self._json(HTTPStatus.CONFLICT, {"error": str(exc)})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                return

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_REQUEST_BYTES:
                raise ValueError("请求体过大")
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw or b"{}")
            except json.JSONDecodeError as exc:
                raise ValueError(f"无效的 JSON: {exc}") from exc
            if not isinstance(payload, dict):
                raise TypeError("请求体必须是 JSON 对象")
            return payload

        def _events(self) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            def write(data: bytes) -> None:
                self.wfile.write(data)
                self.wfile.flush()

            self.connection.settimeout(5.0)
            stream(station, logs, closed, write)

        def _json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
            try:
                body = json.dumps(
                    payload, ensure_ascii=False, default=str, allow_nan=False
                ).encode()
            except (TypeError, ValueError) as exc:
                logger.error("could not serialize panel response: {}", exc)
                status = HTTPStatus.INTERNAL_SERVER_ERROR
                body = json.dumps(
                    {"error": "响应包含无法序列化的配置或状态"}, ensure_ascii=False
                ).encode()
            self._send(status, body, "application/json; charset=utf-8")

        def _download(self, name: str, body: bytes) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/toml; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            logger.trace("station http: " + format, *args)

    return Handler


_WILDCARD_HOSTS = frozenset({"", "0.0.0.0", "::", "[::]"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})

def is_wildcard(host: str) -> bool:
    """True when ``host`` binds every interface, i.e. other computers can connect."""
    return host.strip().lower() in _WILDCARD_HOSTS


def lan_ipv4_addresses() -> list[str]:
    """IPv4 addresses of this computer that another computer can reach.

    The default-route address comes first.  A machine with Hyper-V, WSL or
    VPN adapters resolves its own host name to several addresses, and the
    virtual-switch ones cannot be reached from the lab network.  Loopback and
    link-local (169.254/16) addresses are dropped: they never help a remote
    browser.
    """
    found: list[str] = []

    def add(address: str) -> None:
        if address not in found and not address.startswith(("127.", "169.254.")):
            found.append(address)

    # A connected UDP socket reports the address of the default route without
    # sending a single packet (192.0.2.0/24 is TEST-NET-1, never routed).
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            add(probe.getsockname()[0])
    except OSError:
        pass
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        infos = []
    for info in infos:
        add(str(info[4][0]))
    return found


class PanelServer:
    """Own the listener, HTTP thread and panel log sink."""

    def __init__(
        self, station: PanelControl, host: str = "127.0.0.1", port: int = 8765,
        *, open_browser: bool = False,
    ) -> None:
        self.host = host
        self._wildcard = is_wildcard(host)
        self._loopback = host.strip().lower() in _LOOPBACK_HOSTS
        self._closed = threading.Event()
        self.logs = LogBuffer()
        try:
            self._server = _Server((host.strip("[]") or "0.0.0.0", port),
                                   _make_handler(station, self.logs, self._closed))
            self.port = int(self._server.server_address[1])
            self._thread = threading.Thread(
                target=self._server.serve_forever, name="bcimi-panel", daemon=True,
            )
            try:
                self._thread.start()
            except BaseException:
                self._server.server_close()
                raise
        except BaseException:
            self.logs.close()
            raise
        try:
            if open_browser:
                webbrowser.open(self.url)
        except BaseException:
            self.close()
            raise

    @property
    def url(self) -> str:
        """The URL to use *on this computer* (loopback when bound to all interfaces)."""
        host = "127.0.0.1" if self._wildcard else self.host.strip()
        if ":" in host and not host.startswith("["):  # bare IPv6 literal
            host = f"[{host}]"
        return f"http://{host}:{self.port}/"

    @property
    def lan_urls(self) -> list[str]:
        """URLs a browser on another computer can use (empty on loopback)."""
        if not self._wildcard:
            return []
        return [f"http://{address}:{self.port}/" for address in lan_ipv4_addresses()]

    @property
    def is_wildcard(self) -> bool:
        return self._wildcard

    @property
    def is_loopback(self) -> bool:
        return self._loopback

    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        try:
            self._server.shutdown()
            self._thread.join()
        finally:
            self._server.server_close()
            self.logs.close()


def start_panel(station: PanelControl, host: str, port: int, *, open_browser: bool) -> PanelServer | None:
    """Start the listener or allow the CLI to fall back to one session."""
    try:
        return PanelServer(station, host, port, open_browser=open_browser)
    except OSError as exc:
        logger.warning("web panel not started on {}:{} ({})", host, port, exc)
        return None
