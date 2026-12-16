"""Open a camera through the video module and expose its WebRTC preview."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from bci_mi_paradigm.video import CameraPreview
from bci_mi_paradigm.video.client import (
    CameraServiceInvalidResponse,
    CameraServiceRejected,
)

SERIAL = "40159941"
WHEP_URL = f"http://127.0.0.1:8889/camera-local/{SERIAL}/whep"
PROXY_PATH = f"/media/camera-local/{SERIAL}/whep"


class FakeService:
    def __init__(
        self, *, opened: bool = False, webrtc: dict[str, Any] | None = None
    ) -> None:
        self.state = {"open": opened, "webrtc": copy.deepcopy(webrtc)}
        self.calls: list[tuple[str, str]] = []
        self.conflict_once = False

    def camera(self, serial: str) -> dict[str, Any]:
        self.calls.append(("camera", serial))
        return copy.deepcopy(self.state)

    def open_camera(self, serial: str) -> dict[str, Any]:
        self.calls.append(("open", serial))
        self.state["open"] = True
        return {"open": True}

    def start_webrtc(self, serial: str) -> dict[str, Any]:
        self.calls.append(("webrtc/start", serial))
        self.state["webrtc"] = {"whep_url": WHEP_URL}
        if self.conflict_once:
            raise CameraServiceRejected(
                "POST", f"/api/cameras/{serial}/webrtc/start", 409, "推流已开启"
            )
        return self.state["webrtc"]


def preview_for(service: FakeService) -> CameraPreview:
    return CameraPreview(service_factory=lambda: service)


def test_preview_opens_camera_and_starts_webrtc() -> None:
    service = FakeService()
    preview = preview_for(service)

    assert preview.open(SERIAL) == {"serial": SERIAL, "whep_path": PROXY_PATH}
    assert preview.whep_path == PROXY_PATH
    assert service.calls == [
        ("camera", SERIAL),
        ("open", SERIAL),
        ("webrtc/start", SERIAL),
    ]


def test_preview_reuses_an_open_camera_and_running_stream() -> None:
    service = FakeService(opened=True, webrtc={"whep_url": WHEP_URL})
    preview = preview_for(service)

    assert preview.open(SERIAL)["whep_path"] == PROXY_PATH
    assert service.calls == [("camera", SERIAL)]


def test_preview_starts_the_stream_when_the_camera_is_already_open() -> None:
    service = FakeService(opened=True)
    preview = preview_for(service)

    preview.open(SERIAL)
    assert service.calls == [("camera", SERIAL), ("webrtc/start", SERIAL)]


def test_preview_adopts_a_stream_started_by_a_competing_request() -> None:
    service = FakeService(opened=True)
    service.conflict_once = True
    preview = preview_for(service)

    assert preview.open(SERIAL)["whep_path"] == PROXY_PATH
    assert service.calls == [
        ("camera", SERIAL),
        ("webrtc/start", SERIAL),
        ("camera", SERIAL),
    ]


def test_preview_keeps_escaped_serial_paths() -> None:
    escaped = "4015~2E9941"
    service = FakeService(
        opened=True,
        webrtc={"whep_url": f"http://127.0.0.1:8889/camera-local/{escaped}/whep"},
    )
    preview = preview_for(service)

    assert preview.open("4015.9941")["whep_path"] == f"/media/camera-local/{escaped}/whep"


def test_preview_rejects_an_invalid_serial_before_calling_the_service() -> None:
    service = FakeService()
    preview = preview_for(service)

    with pytest.raises(ValueError, match="序列号"):
        preview.open("../40159941")
    assert service.calls == []


def test_preview_rejects_an_unusable_whep_url_without_replacing_the_old_one() -> None:
    service = FakeService(opened=True, webrtc={"whep_url": WHEP_URL})
    preview = preview_for(service)
    preview.open(SERIAL)
    service.state["webrtc"] = {"whep_url": "http://127.0.0.1:8889/not-a-preview"}
    service.calls.clear()

    with pytest.raises(CameraServiceInvalidResponse, match="preview URL"):
        preview.open(SERIAL)
    assert preview.whep_path == PROXY_PATH
    assert service.calls == [("camera", SERIAL)]
