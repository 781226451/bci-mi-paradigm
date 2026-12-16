"""HTTP plumbing for the control panel: routes, SSE stream and page asset."""

from __future__ import annotations

import json
import mimetypes
import os
import re
import socket
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from ipaddress import IPv4Network, ip_address
from typing import Any
from urllib.parse import parse_qs
from uuid import UUID

from loguru import logger

from ..core.control import PanelControl
from ..core.monitor import PARADIGM, STREAMS
from ..core.params import ConfigError
from ..video import (
    CameraPreview,
    CameraServiceError,
    CameraServiceRejected,
    CameraServiceUnavailable,
    list_cameras,
)
from .log_buffer import LogBuffer
from .schema import config_payload
from .sse import stream

MAX_REQUEST_BYTES = 1024 * 1024
MEDIA_MTX_PORT = 8889
WHEP_REQUEST_HEADERS = ("Content-Type", "If-Match", "Authorization")
WHEP_RESPONSE_HEADERS = {
    "accept-patch", "accept-post", "content-type", "etag", "link", "retry-after", "www-authenticate",
}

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


def _whep_path(variable: str) -> str:
    path = os.environ.get(variable, "").strip()
    if path and not re.fullmatch(r"/media/(?:[A-Za-z0-9_~-]+/)+whep", path):
        logger.warning("{} must be a path such as /media/webgrid/whep", variable)
        return ""
    return path


def _camera_service_error(exc: CameraServiceError) -> tuple[HTTPStatus, str]:
    """A browser-facing message for a failed camera-service request."""
    if isinstance(exc, CameraServiceRejected):
        if exc.status == HTTPStatus.UNAUTHORIZED:
            return (
                HTTPStatus.BAD_GATEWAY,
                "camera-service 需要访问令牌：请设置 BCIMI_CAMERA_SERVICE_TOKEN 后重启控制台",
            )
        detail = f"：{exc.detail}" if exc.detail else ""
        return HTTPStatus.BAD_GATEWAY, f"camera-service 返回 HTTP {exc.status}{detail}"
    if isinstance(exc, CameraServiceUnavailable):
        return (
            HTTPStatus.SERVICE_UNAVAILABLE,
            "无法连接 camera-service：请确认服务正在运行（默认地址 127.0.0.1:8090）",
        )
    return HTTPStatus.BAD_GATEWAY, f"camera-service 调用失败：{exc}"


def _make_handler(station: PanelControl, logs: LogBuffer, closed: threading.Event) -> type[BaseHTTPRequestHandler]:
    is_web_grid = station.paradigm.name == "web_grid"
    monitor_path = _whep_path("BCIMI_WEBGRID_WHEP_PATH") if is_web_grid else ""
    lan_monitor_path = _whep_path("BCIMI_WEBGRID_LAN_WHEP_PATH") if is_web_grid else ""

    lan_subnet = os.environ.get("BCIMI_WEBGRID_LAN_NETWORK", "").strip() if is_web_grid else ""
    lan_control = os.environ.get("BCIMI_WEBGRID_LAN_CONTROL", "").strip() == "1"
    preview = CameraPreview()
    lan_network = None
    if lan_subnet:
        try:
            lan_network = IPv4Network(lan_subnet)
        except ValueError:
            logger.warning("BCIMI_WEBGRID_LAN_NETWORK 必须填写 IPv4 网段，局域网访问已锁定")

    class Handler(BaseHTTPRequestHandler):
        server_version = "bcimi-station"

        def parse_request(self) -> bool:
            self._lan_authorized = False
            if not super().parse_request():
                return False
            peer = ip_address(self.client_address[0])
            if not lan_subnet or peer.is_loopback:
                return True

            host, port = self.connection.getsockname()[:2]
            allowed_hosts = {f"{host}:{port}", host} if port == 80 else {f"{host}:{port}"}
            request_host = self.headers.get("Host", "")
            if (
                lan_network is None
                or peer not in lan_network
                or request_host not in allowed_hosts
                or not self._direct_same_origin(request_host)
            ):
                self.close_connection = True
                self._json(HTTPStatus.FORBIDDEN, {"error": "此 WebGrid 入口仅供获准的局域网访问"})
                return False

            self._lan_authorized = True
            return True

        def _direct_same_origin(self, host: str) -> bool:
            origin = self.headers.get("Origin")
            forwarded = any(name in self.headers for name in ("Forwarded", "X-Forwarded-For", "X-Real-IP"))
            cross_origin_write = self.command not in ("GET", "HEAD") and self.headers.get(
                "Sec-Fetch-Site"
            ) in ("cross-site", "same-site")
            return not forwarded and not cross_origin_write and (origin is None or origin == f"http://{host}")

        def _monitor_path(self) -> str:
            return preview.whep_path or (
                (lan_monitor_path if self._lan_authorized else "") or monitor_path
            )

        @property
        def _lan_read_only(self) -> bool:
            return self._lan_authorized and not lan_control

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
                    snapshot = {**station.snapshot(), "logs": logs.since(0)[0]}
                    if self._lan_read_only:
                        snapshot["control"] = False
                    self._json(HTTPStatus.OK, snapshot)
                elif path == "/api/config":
                    self._json(HTTPStatus.OK, config_payload(station, read_only=self._lan_read_only))
                elif path == "/api/cameras":
                    try:
                        cameras = list_cameras()
                    except CameraServiceError as exc:
                        logger.warning("camera lookup failed: {}", exc)
                        status, error = _camera_service_error(exc)
                        self._json(status, {"error": error})
                    else:
                        self._json(HTTPStatus.OK, {"cameras": cameras})
                elif path == "/api/monitor" and is_web_grid:
                    self._json(HTTPStatus.OK, {"whep_path": self._monitor_path() or None})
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
                if is_web_grid and path.startswith("/media/"):
                    self._whep()
                elif self._lan_read_only:
                    self._json(HTTPStatus.FORBIDDEN, {"error": "局域网入口仅供观看与监控"})
                elif path == "/api/video/open" and is_web_grid:
                    payload = self._read_json()
                    serial = payload.get("serial")
                    if not isinstance(serial, str):
                        raise ValueError("serial 必须是摄像头序列号字符串")
                    self._json(HTTPStatus.OK, preview.open(serial))
                elif path == "/api/start":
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
                        station.advance(run_id, step)
                        self._json(HTTPStatus.OK, {"ok": True, "step": step})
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
            except CameraServiceError as exc:
                logger.warning("camera preview request failed: {}", exc)
                status, error = _camera_service_error(exc)
                self._json(status, {"error": error})
            except (TypeError, ValueError) as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except RuntimeError as exc:
                self._json(HTTPStatus.CONFLICT, {"error": str(exc)})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                return

        def do_OPTIONS(self) -> None:
            try:
                if is_web_grid and self.path.startswith("/media/"):
                    self._whep()
                else:
                    self.send_error(HTTPStatus.NOT_IMPLEMENTED)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return

        do_PATCH = do_DELETE = do_OPTIONS

        def _whep(self) -> None:
            endpoint = self._monitor_path()
            session_prefix = f"{endpoint}/"
            if self.command in ("OPTIONS", "POST"):
                matches = self.path == endpoint
            else:
                matches = self.path.startswith(session_prefix) and re.fullmatch(
                    r"[A-Za-z0-9_-]+", self.path[len(session_prefix):]
                ) is not None
            if not endpoint or not matches:
                self._json(HTTPStatus.NOT_FOUND, {"error": "未配置此监控流"})
                return

            # MediaMTX sees the relay as localhost. Only the configured LAN may share this access.
            host = self.headers.get("Host", "")
            local = (
                ip_address(self.client_address[0]).is_loopback
                and re.fullmatch(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]+)?", host, re.IGNORECASE)
                and self._direct_same_origin(host)
            )
            if not local and not self._lan_authorized:
                self._json(HTTPStatus.FORBIDDEN, {"error": "监控仅供本机及已配置网段的浏览器观看"})
                return

            length = self.headers.get("Content-Length", "0")
            if "Transfer-Encoding" in self.headers or not re.fullmatch(r"[0-9]{1,9}", length):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "无效的 WHEP 请求长度"})
                return
            size = int(length)
            if size > MAX_REQUEST_BYTES:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "WHEP 请求体过大"})
                return
            body = self.rfile.read(size) if size else None
            headers = {name: self.headers[name] for name in WHEP_REQUEST_HEADERS if name in self.headers}
            upstream_path = self.path.removeprefix("/media")
            connection = HTTPConnection("127.0.0.1", MEDIA_MTX_PORT, timeout=12)
            try:
                connection.request(self.command, upstream_path, body, headers)
                with connection.getresponse() as remote:
                    status = remote.status
                    response_body = remote.read(MAX_REQUEST_BYTES + 1)
                    response_headers = [(key, value) for key, value in remote.getheaders()
                                        if key.lower() in WHEP_RESPONSE_HEADERS]
                    location = remote.getheader("Location")
            except (OSError, HTTPException):
                self._json(HTTPStatus.BAD_GATEWAY, {"error": "无法连接 MediaMTX"})
                return
            finally:
                connection.close()

            if len(response_body) > MAX_REQUEST_BYTES:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": "MediaMTX 响应体过大"})
                return
            if status == HTTPStatus.CREATED:
                prefix = session_prefix.removeprefix("/media")
                if not location or not location.startswith(prefix) or not re.fullmatch(
                    r"[A-Za-z0-9_-]+", location[len(prefix):]
                ):
                    self._json(HTTPStatus.BAD_GATEWAY, {"error": "MediaMTX 返回了无效的 WHEP 会话地址"})
                    return
                response_headers.append(("Location", f"/media{location}"))

            self.send_response(status)
            for key, value in response_headers:
                self.send_header(key, value)
            if status not in (HTTPStatus.NO_CONTENT, HTTPStatus.NOT_MODIFIED):
                self.send_header("Content-Length", str(len(response_body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if response_body:
                self.wfile.write(response_body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 <= length <= MAX_REQUEST_BYTES:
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
            stream(station, logs, closed, write, read_only=self._lan_read_only)

        def _json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
            try:
                body = json.dumps(
                    payload, ensure_ascii=False, allow_nan=False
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
