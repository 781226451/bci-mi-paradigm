"""Record the video of one paradigm session through camera-service.

Recording is opt-in: it runs only when the session's ``record_video`` option
is on.  The recording is owned by the session that started it: it is stopped
when the paradigm reports its end screen (or when the session exits), while a
recording that was already running for someone else is never touched.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from typing import Any

from loguru import logger

from ..recording.recorder import SessionRecorder, startup_stage
from .client import (
    CameraService,
    CameraServiceError,
    CameraServiceIndeterminate,
    CameraServiceInvalidResponse,
)


def _recording_path(response: dict[str, Any]) -> Path:
    path = response.get("path")
    if not isinstance(path, str) or not Path(path).is_absolute():
        raise CameraServiceInvalidResponse(
            "camera-service did not return an absolute recording path"
        )
    return Path(path)


class _Camera:
    """The camera-service calls needed by one session recording."""

    def __init__(self, serial: str) -> None:
        self.endpoint = f"/api/cameras/{serial}"
        self.service = CameraService()

    def request(
        self, method: str, route: str = "", *, directory: Path | None = None
    ) -> dict[str, Any]:
        body = {"dir": str(directory)} if directory is not None else None
        return self.service.request(method, self.endpoint + route, body=body)

    def active_recording(self) -> Path | None:
        recording = self.request("GET").get("recording")
        return _recording_path(recording) if isinstance(recording, dict) else None


def _finish_recording(camera: _Camera, recorder: SessionRecorder, path: Path) -> None:
    detail: dict[str, Any] = {"path": str(path)}
    try:
        if camera.active_recording() != path:
            raise CameraServiceError("the session recording is no longer active")
        saved = camera.request("POST", "/recording/stop")
        if _recording_path(saved) != path:
            raise CameraServiceError("camera-service returned a different recording path")
    except CameraServiceError as exc:
        logger.error("could not confirm video was saved at {}: {}", path, exc)
        recorder.event(
            "video_recording_failed",
            recorder.now(),
            detail={**detail, "error": str(exc)},
        )
    else:
        logger.info("saved session video to {}", path)
        recorder.event("video_recording_finished", recorder.now(), detail=saved)


class SessionVideoRecording:
    """Handle for one running session video.

    ``finish`` is idempotent so the same video can be stopped both when the
    paradigm reaches its end screen and later when the session context exits.
    """

    def __init__(self, camera: _Camera, recorder: SessionRecorder, path: Path) -> None:
        self._camera = camera
        self._recorder = recorder
        self._path = path
        self._lock = Lock()
        self._finished = False

    def finish(self) -> None:
        with self._lock:
            if self._finished:
                return
            self._finished = True
        _finish_recording(self._camera, self._recorder, self._path)


@contextmanager
def record_session_video(recorder: SessionRecorder) -> Iterator[SessionVideoRecording | None]:
    """Start before the paradigm and finalize before the session files are closed.

    The yielded handle lets the caller stop the recording earlier, for example
    when the paradigm reports that its end screen has appeared.
    """
    config = recorder.config
    if not config.record_video:
        logger.debug("session video recording is disabled")
        yield None
        return
    serial = config.video_camera_serial
    if not serial:
        raise ValueError("开启「保存范式视频」前需要先选择摄像头")

    camera = _Camera(serial)
    path = None
    recording = None
    try:
        with startup_stage(recorder, "video"):
            directory = recorder.dir.resolve() / "video"
            if not camera.request("GET")["open"]:
                camera.request("POST", "/open")
            directory.mkdir()
            try:
                started = camera.request("POST", "/recording/start", directory=directory)
                path = _recording_path(started)
            except (CameraServiceIndeterminate, KeyboardInterrupt):
                # The reply can be lost after the service has started recording.
                try:
                    active = camera.active_recording()
                    if active is not None and active.parent == directory:
                        path = active
                except CameraServiceError as exc:
                    logger.error(
                        "could not check for an active recording in {}: {}", directory, exc
                    )
                raise
            if path.parent != directory:
                raise CameraServiceError(
                    f"camera-service saved to {path.parent}, expected {directory}"
                )
        recording = SessionVideoRecording(camera, recorder, path)
        logger.info("recording session video to {}", path)
        recorder.event("video_recording_started", recorder.now(), detail={"path": str(path)})
        yield recording
    finally:
        if recording is not None:
            recording.finish()
        elif path is not None:
            # Startup failed after the service had already begun recording.
            _finish_recording(camera, recorder, path)
