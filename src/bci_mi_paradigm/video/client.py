"""HTTP client for the local camera-service.

The service exposes a small JSON API over loopback HTTP.  This module is the
only place that knows its port, token header, timeout and error payloads, so
the rest of the application deals in typed errors instead of HTTP details.
"""

from __future__ import annotations

import json
import os
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException
from typing import Any

from loguru import logger

CAMERA_SERVICE_HOST = "127.0.0.1"
CAMERA_SERVICE_PORT = 8090
# The first camera lookup may take around 13 seconds on a cold service.
REQUEST_TIMEOUT = 20.0
MAX_RESPONSE_BYTES = 64 * 1024


class CameraServiceError(RuntimeError):
    """A camera-service request failed."""


class CameraServiceIndeterminate(CameraServiceError):
    """The request may have been processed, but its response is missing or unusable."""


class CameraServiceUnavailable(CameraServiceIndeterminate):
    """Could not connect to camera-service or get a response from it."""


class CameraServiceInvalidResponse(CameraServiceIndeterminate):
    """camera-service answered HTTP 200 but with an unusable payload."""


class CameraServiceRejected(CameraServiceError):
    """camera-service answered with a non-success HTTP status."""

    def __init__(
        self, method: str, path: str, status: int, detail: str | None = None
    ) -> None:
        self.status = status
        self.detail = detail
        message = f"camera-service {method} {path} returned HTTP {status}"
        if detail:
            message += f": {detail}"
        super().__init__(message)


class CameraService:
    """One client for the HTTP API of camera-service on this computer."""

    def __init__(self, *, port: int | None = None, timeout: float | None = None) -> None:
        self.port = CAMERA_SERVICE_PORT if port is None else port
        self.timeout = REQUEST_TIMEOUT if timeout is None else timeout
        token = os.environ.get("BCIMI_CAMERA_SERVICE_TOKEN", "").strip()
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}

    def request(
        self, method: str, path: str, *, body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Send one JSON request, or raise a :class:`CameraServiceError`."""
        headers = dict(self.headers)
        encoded = None
        if body is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
            encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
        connection = HTTPConnection(CAMERA_SERVICE_HOST, self.port, timeout=self.timeout)
        try:
            connection.request(method, path, body=encoded, headers=headers)
            with connection.getresponse() as response:
                status = response.status
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except (HTTPException, OSError) as exc:
            raise CameraServiceUnavailable(f"camera-service {method} {path}: {exc}") from exc
        finally:
            connection.close()

        logger.debug("camera-service {} {} -> HTTP {}", method, path, status)
        payload = None
        if len(raw) <= MAX_RESPONSE_BYTES:
            try:
                payload = json.loads(raw)
            except ValueError:
                pass
        if status != HTTPStatus.OK:
            detail = payload.get("error") if isinstance(payload, dict) else None
            raise CameraServiceRejected(
                method, path, status, detail if isinstance(detail, str) else None
            )
        if not isinstance(payload, dict):
            raise CameraServiceInvalidResponse(
                f"camera-service {method} {path} returned invalid JSON"
            )
        return payload

    def cameras(self) -> list[dict[str, Any]]:
        """Every camera the service reported, including its live status fields."""
        payload = self.request("GET", "/api/cameras")
        cameras = payload.get("cameras")
        if not isinstance(cameras, list) or any(not isinstance(item, dict) for item in cameras):
            raise CameraServiceInvalidResponse(
                "camera-service GET /api/cameras returned an invalid camera list"
            )
        return cameras

    def camera(self, serial: str) -> dict[str, Any]:
        """The current state of one camera (open, recording and WebRTC fields)."""
        return self.request("GET", f"/api/cameras/{serial}")

    def open_camera(self, serial: str) -> dict[str, Any]:
        """Open a camera so it can be used for recording or WebRTC preview."""
        return self.request("POST", f"/api/cameras/{serial}/open")

    def start_webrtc(self, serial: str) -> dict[str, Any]:
        """Start the camera's WebRTC stream and return its viewer URLs."""
        return self.request("POST", f"/api/cameras/{serial}/webrtc/start")


def list_cameras() -> list[dict[str, Any]]:
    """Cameras currently visible to the local camera-service."""
    return CameraService().cameras()
