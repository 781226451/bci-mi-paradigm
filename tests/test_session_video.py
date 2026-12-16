"""Exercise the session video lifecycle against a local camera-service double."""

import csv
import json
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest

from bci_mi_paradigm.app.run_loop import RunLoop
from bci_mi_paradigm.app.run_state import SessionView
from bci_mi_paradigm.app.session import start_session
from bci_mi_paradigm.core.monitor import PARADIGM
from bci_mi_paradigm.core.paradigm import ExperimentResult
from bci_mi_paradigm.core.params import ConfigError
from bci_mi_paradigm.video import client as camera_api
from conftest import make_resolved, make_station


CAMERA = "/api/cameras/40159941"


@pytest.fixture
def camera_service(monkeypatch):
    state = SimpleNamespace(
        opened=False, recording=None, cameras=[], calls=[], lose_start_reply=False, webrtc=None
    )

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, data):
            body = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def handle_request(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            body = json.loads(raw) if raw else None
            state.calls.append((self.command, self.path, body))
            if self.headers.get("Authorization") != "Bearer test-camera-token":
                self.reply(401, {"error": "invalid token"})
            elif self.command == "GET" and self.path == "/api/cameras":
                self.reply(200, {"cameras": state.cameras})
            elif self.command == "GET" and self.path == CAMERA:
                recording = {"path": str(state.recording)} if state.recording else None
                self.reply(
                    200, {"open": state.opened, "recording": recording, "webrtc": state.webrtc}
                )
            elif self.command == "POST" and self.path == CAMERA + "/open":
                state.opened = True
                self.reply(200, {"open": True})
            elif self.command == "POST" and self.path == CAMERA + "/webrtc/start":
                if not state.opened:
                    self.reply(409, {"error": "相机未打开"})
                    return
                if state.webrtc is not None:
                    self.reply(409, {"error": "推流已开启"})
                    return
                state.webrtc = {
                    "viewer_url": "http://127.0.0.1:8889/camera-local/40159941/",
                    "whep_url": "http://127.0.0.1:8889/camera-local/40159941/whep",
                }
                self.reply(200, state.webrtc)
            elif self.command == "POST" and self.path == CAMERA + "/recording/start":
                if not state.opened or state.recording is not None:
                    self.reply(409, {"error": "camera unavailable for recording"})
                    return
                directory = Path(body["dir"])
                assert directory.is_absolute() and directory.is_dir()
                state.recording = directory / "40159941_session.mp4"
                if not state.lose_start_reply:
                    self.reply(200, {"path": str(state.recording), "encoder": "test"})
            elif self.command == "POST" and self.path == CAMERA + "/recording/stop":
                path = state.recording
                path.write_bytes(b"finished by camera-service")
                state.recording = None
                self.reply(200, {"path": str(path), "duration_s": 1.5, "frames": 30})
            else:
                self.reply(404, {"error": "no such endpoint"})

        do_GET = do_POST = handle_request

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        monkeypatch.setattr(camera_api, "CAMERA_SERVICE_PORT", server.server_port)
        monkeypatch.setenv("BCIMI_CAMERA_SERVICE_TOKEN", "test-camera-token")
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield state
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def video_session(tmp_path, monkeypatch):
    def run(stub, *, serial="40159941", record_video=True):
        base = make_resolved(
            output_dir=str(tmp_path / "视频实验"),
            video_camera_serial=serial,
            record_video=record_video,
        )
        monkeypatch.setattr(type(base.paradigm), "run", stub)
        station = make_station(base=base)
        try:
            station.start({}, manual=False)
            loop = RunLoop(
                station.controller,
                lambda resolved, view: start_session(resolved, view, families=station.families),
            )
            loop.run_once()
            return Path(station.snapshot()["data_dir"])
        finally:
            station.close()

    return run


def read_events(directory):
    with (directory / "events.csv").open(encoding="utf-8-sig", newline="") as file:
        return {row["event"]: row["detail"] for row in csv.DictReader(file)}


def test_camera_list_uses_the_service_and_its_token(camera_service):
    cameras = [
        {"serial": "40159941", "name": "Basler acA720-520uc · USB3", "connected": True},
        {"serial": "40159942", "name": "Basler acA720-520uc · USB3", "connected": False},
    ]
    camera_service.cameras = cameras
    assert camera_api.list_cameras() == cameras
    assert camera_service.calls == [("GET", "/api/cameras", None)]


def _panel_json(station, path, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{station.panel.port}{path}",
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_panel_opens_the_selected_camera_and_exposes_its_preview(camera_service, monkeypatch):
    monkeypatch.delenv("BCIMI_WEBGRID_WHEP_PATH", raising=False)
    station = make_station()
    try:
        status, opened = _panel_json(station, "/api/video/open", {"serial": "40159941"})
        assert status == 200
        assert opened == {
            "serial": "40159941",
            "whep_path": "/media/camera-local/40159941/whep",
        }
        _, monitor = _panel_json(station, "/api/monitor")
        assert monitor == {"whep_path": "/media/camera-local/40159941/whep"}
        assert camera_service.opened and camera_service.webrtc is not None
        assert ("POST", CAMERA + "/webrtc/start", None) in camera_service.calls
    finally:
        station.close()


@pytest.mark.parametrize("outcome", ["finished", "aborted", "failed"])
def test_paradigm_owns_one_video_in_its_session(camera_service, video_session, tmp_path, outcome):
    def run(_paradigm, _config, recorder, *, monitor):
        assert camera_service.recording.parent == recorder.dir.resolve() / "video"
        if outcome == "failed":
            raise RuntimeError("paradigm failed")
        return ExperimentResult(aborted=outcome == "aborted")

    if outcome == "failed":
        with pytest.raises(RuntimeError, match="paradigm failed"):
            video_session(run)
        directory, = tmp_path.glob("*/*/ses-*")
    else:
        directory = video_session(run)
    path, = (directory / "video").glob("*.mp4")
    assert path.read_bytes() == b"finished by camera-service"
    assert (directory / "session.log").is_file()
    assert [route for _, route, _ in camera_service.calls] == [
        CAMERA, CAMERA + "/open", CAMERA + "/recording/start", CAMERA, CAMERA + "/recording/stop",
    ]
    events = read_events(directory)
    assert json.loads(events["video_recording_started"])["path"] == str(path)
    assert json.loads(events["video_recording_finished"])["frames"] == 30
    assert list(events).index("video_recording_started") < list(events).index("paradigm_entered")


@pytest.mark.parametrize("serial", ["", "40159941"])
def test_recording_is_off_when_record_video_is_false(camera_service, video_session, serial):
    called = []

    def run(*_args, **_kwargs):
        called.append(True)
        return ExperimentResult()

    directory = video_session(run, serial=serial, record_video=False)
    assert called == [True]
    assert camera_service.calls == []
    assert not (directory / "video").exists()
    assert "video_recording_started" not in read_events(directory)


@pytest.mark.parametrize("aborted", [False, True])
def test_recording_stops_when_the_end_screen_is_reported(
    camera_service, video_session, aborted,
):
    stopped = []

    def run(_paradigm, _config, recorder, *, monitor):
        monitor.complete(state={"phase": "done"}, aborted=aborted)
        stopped.append(camera_service.recording)
        assert (recorder.dir / "video" / "40159941_session.mp4").is_file()
        return ExperimentResult(aborted=aborted)

    directory = video_session(run)
    assert stopped == [None]
    stop_route = CAMERA + "/recording/stop"
    assert [route for _, route, _ in camera_service.calls].count(stop_route) == 1
    assert "video_recording_finished" in read_events(directory)


def test_recording_waits_until_entering_paradigm(camera_service, video_session, monkeypatch):
    called = []

    def run(*_args, **_kwargs):
        called.append(True)
        return ExperimentResult()

    wait_step = SessionView.wait_step
    monkeypatch.setattr(
        SessionView, "wait_step", lambda self, step: step != PARADIGM and wait_step(self, step),
    )
    directory = video_session(run)
    assert called == []
    assert camera_service.calls == []
    assert not (directory / "video").exists()


def test_recording_requires_a_camera():
    with pytest.raises(ConfigError, match="保存范式视频") as info:
        make_resolved(record_video=True)
    assert info.value.field == "video_camera_serial"


def test_busy_camera_keeps_its_existing_recording(camera_service, video_session, tmp_path):
    camera_service.opened = True
    camera_service.recording = tmp_path / "manual.mp4"

    def run(*_args, **_kwargs):
        pytest.fail("the paradigm must not start without its requested recorder")

    with pytest.raises(RuntimeError, match="HTTP 409"):
        video_session(run)
    assert camera_service.recording == tmp_path / "manual.mp4"
    assert [route for _, route, _ in camera_service.calls] == [CAMERA, CAMERA + "/recording/start"]
    directory, = tmp_path.glob("*/*/ses-*")
    assert json.loads(read_events(directory)["startup_failed"])["stage"] == "video"


def test_lost_start_reply_finalizes_the_recording_it_started(
    camera_service, video_session, tmp_path,
):
    camera_service.lose_start_reply = True

    def run(*_args, **_kwargs):
        pytest.fail("the paradigm must not start when recording could not be confirmed")

    with pytest.raises(RuntimeError, match="recording/start"):
        video_session(run)
    assert camera_service.recording is None
    directory, = tmp_path.glob("*/*/ses-*")
    assert json.loads(read_events(directory)["startup_failed"])["stage"] == "video"
    assert (directory / "video" / "40159941_session.mp4").is_file()


def test_session_does_not_stop_a_replacement_recording(camera_service, video_session, tmp_path):
    replacement = tmp_path / "other.mp4"

    def run(*_args, **_kwargs):
        camera_service.recording = replacement
        return ExperimentResult()

    directory = video_session(run)
    assert camera_service.recording == replacement
    assert all(route != CAMERA + "/recording/stop" for _, route, _ in camera_service.calls)
    assert "video_recording_failed" in read_events(directory)
