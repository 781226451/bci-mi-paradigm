"""Start the live preview of the camera selected in the Web UI.

The control panel owns the WHEP proxy at ``/media/.../whep``.  This module
opens the selected camera and starts its WebRTC stream, then remembers the
WHEP path the panel should serve.  The path is derived from camera-service's
own ``whep_url``, so the browser and MediaMTX always agree on the stream.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from http import HTTPStatus
from threading import Lock
from typing import Any
from urllib.parse import urlparse

from loguru import logger

from ..core.params import SAFE_LABEL
from .client import CameraService, CameraServiceInvalidResponse, CameraServiceRejected

# camera-service escapes non-alphanumeric camera serials with ``~XX`` in
# MediaMTX paths; keep ``~`` as part of a valid upstream path segment.
WHEP_PROXY_PATH = re.compile(r"/media/(?:[A-Za-z0-9_~-]+/)+whep")


def preview_proxy_path(webrtc: Mapping[str, Any]) -> str:
    """Turn camera-service's ``whep_url`` into the panel's same-origin path."""
    url = webrtc.get("whep_url")
    if not isinstance(url, str):
        raise CameraServiceInvalidResponse(
            "camera-service did not return a WebRTC preview URL"
        )
    path = f"/media{urlparse(url).path}"
    if not WHEP_PROXY_PATH.fullmatch(path):
        raise CameraServiceInvalidResponse(
            f"camera-service returned an invalid WebRTC preview URL: {url!r}"
        )
    return path


class CameraPreview:
    """The one camera preview the current control panel session exposes.

    ``CameraPreview`` serializes open requests and remembers the WHEP path of
    the most recently opened camera.  A failed request leaves the previous
    preview untouched, so the panel never points at a half-started stream.
    """

    def __init__(self, service_factory: Callable[[], CameraService] | None = None) -> None:
        self._service_factory = service_factory
        self._active_lock = Lock()
        self._open_lock = Lock()
        self._whep_path: str | None = None

    @property
    def whep_path(self) -> str | None:
        with self._active_lock:
            return self._whep_path

    def _service(self) -> CameraService:
        # Resolve the class at call time so tests can replace the transport.
        factory = self._service_factory or CameraService
        return factory()

    def open(self, serial: str) -> dict[str, str]:
        """Open ``serial`` (if needed) and make its WebRTC stream the preview."""
        if not isinstance(serial, str) or not re.fullmatch(SAFE_LABEL, serial):
            raise ValueError("摄像头序列号格式无效")

        with self._open_lock:
            service = self._service()
            state = service.camera(serial)
            if not state.get("open"):
                service.open_camera(serial)
            webrtc = state.get("webrtc")
            if not isinstance(webrtc, dict):
                try:
                    webrtc = service.start_webrtc(serial)
                except CameraServiceRejected as exc:
                    if exc.status != HTTPStatus.CONFLICT:
                        raise
                    # Another request may have started the stream between our
                    # GET and POST; reuse that stream instead of failing.
                    state = service.camera(serial)
                    webrtc = state.get("webrtc")
                    if not isinstance(webrtc, dict):
                        raise
            path = preview_proxy_path(webrtc)
            with self._active_lock:
                self._whep_path = path

        logger.info("camera {} is open for preview at {}", serial, path)
        return {"serial": serial, "whep_path": path}
