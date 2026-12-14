from __future__ import annotations

import json
import threading
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from bci_mi_paradigm.app.cli_args import build_parser, normalize_argv, resolve_run
from bci_mi_paradigm.app.families import build_device_families, resolve_defaults
from bci_mi_paradigm.core.config_io import (
    SESSION_CONFIG_NAME,
    device_file_layer,
    experiment_file_layer,
    parse_session_document,
)
from bci_mi_paradigm.core.config_resolve import resolve
from bci_mi_paradigm.core.monitor import NullMonitor
from bci_mi_paradigm.core.params import BOOTSTRAP, ConfigError, config_param_map
from bci_mi_paradigm.panel import form_schema, start_panel
from bci_mi_paradigm.app.run_controller import SessionView
from bci_mi_paradigm.app.run_loop import RunLoop
from bci_mi_paradigm.panel.sse import stream as stream_events
from bci_mi_paradigm.paradigms import get_paradigm
from conftest import queue_run, begin_run, make_resolved, make_station

WEB_GRID = get_paradigm("web_grid")
FAMILIES = build_device_families()


@pytest.fixture
def station():
    board = make_station()
    _ = board.panel
    yield board
    board.close()


class FakeRecorder:
    """Stands in for the session recorder: a directory, an id and events."""

    def __init__(self, directory: Path | str = "", session_id: str = "ses-fake") -> None:
        self.dir = Path(directory) if directory else ""
        self.session_id = session_id
        self.events: list[tuple[str, float, dict[str, Any] | None]] = []

    def now(self) -> float:
        return 0.0

    def event(self, name: str, t: float, detail: dict[str, Any] | None = None, **_: Any) -> None:
        self.events.append((name, t, detail))


class FakePublisher:
    """LslStatePublisher without a real LSL outlet or thread."""

    instances: list[FakePublisher] = []

    def __init__(
        self, snapshot, stream_name: str, rate: float, metadata=None, *, source_id="", **_: Any
    ) -> None:
        self.snapshot = snapshot
        self.stream_name = stream_name
        self.rate = float(rate)
        self.metadata = metadata
        self.source_id = source_id
        self.sent = 0
        self.consumers = 0
        self.error: str | None = None
        self.started = False
        self.closed = False
        self.final: dict | None = None
        FakePublisher.instances.append(self)

    def start(self) -> None:
        self.started = True
        self.sent += 1

    def close(self, final=None) -> None:
        self.closed = True
        self.final = final
        if final is not None:
            self.sent += 1

    def join(self, timeout=None) -> bool:
        return True


class ObservableStates:
    """Record what a periodic LSL sample could show, at every moment it could.

    The publisher builds a sample under the station's lock, so it can only
    see the state as it is when the outermost holder releases the lock.
    This wraps the lock and records the run's snapshot at each such release
    while the stream is still open (a closed stream sends no periodic sample).
    """

    def __init__(self, station, run_id: int) -> None:
        self.station = station
        self.run_id = run_id
        self.samples: list[dict] = []
        self._cond = station.controller._cond
        self._depth = 0
        self._probing = False
        station.controller._cond = self

    def __enter__(self):
        self._cond.__enter__()
        self._depth += 1
        return self

    def __exit__(self, *exc):
        self._depth -= 1
        try:
            if self._depth == 0 and not self._probing and self.station.controller._lsl_publisher is not None:
                self._probing = True
                try:
                    sample = self.station.controller.lsl_snapshot(run_id=self.run_id)
                finally:
                    self._probing = False
                if sample is not None:
                    self.samples.append(sample)
        finally:
            return self._cond.__exit__(*exc)

    def __getattr__(self, name):
        return getattr(self._cond, name)


def contradictions(samples: list[dict]) -> list[tuple[str, dict]]:
    """Samples whose fields disagree with each other (Web Grid semantics)."""
    found = []
    for s in samples:
        phase, target, last, trial = s["phase"], s["target"], s["last_trial"], s["trial"]
        same_block = last is not None and last.get("block") == s["block"]
        if phase == "done":
            found.append(("done before the final sample", s))
        if phase == "run" and target is not None:
            if trial != target["index"] - 1:
                found.append(("run: trial != target.index - 1", s))
            if same_block and last["trial"] >= target["index"]:
                found.append(("run: the target already has a result", s))
        if phase == "iti" and (not same_block or trial != last["trial"]):
            found.append(("iti: trial != last_trial.trial", s))
        if same_block and trial is not None and trial < last["trial"]:
            found.append(("trial behind last_trial", s))
    return found


@pytest.fixture
def fake_lsl(monkeypatch):
    FakePublisher.instances = []
    monkeypatch.setattr("bci_mi_paradigm.app.run_controller.LslStatePublisher", FakePublisher)
    return FakePublisher


def _url(station, path: str) -> str:
    return f"http://127.0.0.1:{station.panel.port}{path}"


def _get(station, path: str) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(_url(station, path), timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def _get_bytes(station, path: str) -> tuple[int, bytes, str]:
    try:
        with urllib.request.urlopen(_url(station, path), timeout=5) as response:
            return response.status, response.read(), response.headers.get("Content-Disposition", "")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), ""


def _post_raw(station, path: str, payload: dict | None = None) -> tuple[int, bytes, Any]:
    data = json.dumps(payload or {}).encode()
    request = urllib.request.Request(
        _url(station, path), data=data, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers


def _post(station, path: str, payload: dict | None = None) -> tuple[int, dict]:
    status, body, _ = _post_raw(station, path, payload)
    return status, json.loads(body)


def _fake_run(station, resolved, recorder: FakeRecorder | None = None) -> int:
    """Begin a run without hardware and take it through the streams step."""
    run_id = begin_run(station, resolved, "test")
    view = SessionView(station.controller, run_id)
    view.session_locked(recorder or FakeRecorder())
    view.streams_opened()
    return run_id


def _start_and_run(station, payload: dict) -> Any:
    """Start through the panel, run the queued config and finish it."""
    station.start(payload)
    request = station.controller.acquire()
    assert request is not None
    resolved, source, run_id = request
    assert source == "web"
    view = SessionView(station.controller, run_id)
    view.session_locked(FakeRecorder())
    view.streams_opened()
    station.controller.finish(run_id, "finished", summary={})
    return resolved


def _sources(resolved) -> dict[str, str]:
    return {path: source.text() for path, source in resolved.sources.items()}


def _device_file(tmp_path: Path, port: str = "COM4") -> Path:
    path = tmp_path / "velocity_input.toml"
    path.write_text(f'[input_devices.joystick]\nport = "{port}"\n', encoding="utf-8")
    return path


def _base_with_device_file(tmp_path: Path):
    layer = device_file_layer(_device_file(tmp_path))
    return resolve_defaults("web_grid", {"input": "joystick"}, families=FAMILIES, layers=[layer])


# ---------------------------------------------------------------- form schema
def test_form_schema_matches_config_fields() -> None:
    schema = form_schema(WEB_GRID, FAMILIES)
    fields = [field for group in schema["groups"] for field in group["fields"]]
    names = {field["name"] for field in fields}
    params = config_param_map(WEB_GRID.config_class)
    assert names <= set(params), names - set(params)
    for field in fields:
        assert params[field["name"]].scope != BOOTSTRAP
        assert field["group"]
    for required in (
        "blocks", "trials", "rows", "cols", "iti",
        "lsl_state", "lsl_state_stream", "lsl_state_rate",
    ):
        assert required in names
    titles = [group["title"] for group in schema["groups"]]
    assert titles[:3] == ["会话", "实验设计", "任务"]
    # Device-family selectors carry their options; dialogs are described.
    by_name = {field["name"]: field for field in fields}
    assert by_name["input"]["family"] == "input"
    assert "joystick" in by_name["input"]["options"]
    assert set(schema["devices"]) >= {"input", "reward"}


def test_resolve_edits_validates_and_keeps_the_draft(station) -> None:
    resolved = station.resolve_edits(
        {
            "values": {
                "blocks": 3,
                "trials": 20,
                "rows": 8,
                "cols": 10,
                "fullscreen": False,
                "clamp_cursor_to_grid": True,
            },
            "devices": {"input": {"demo": {"speed": 3.5}}},
        }
    )
    config = resolved.config
    assert (config.blocks, config.trials, config.rows, config.cols) == (3, 20, 8, 10)
    assert config.fullscreen is False and config.clamp_cursor_to_grid is True
    assert config.input_devices["demo"]["speed"] == 3.5
    assert config.subject == station.base.config.subject  # untouched field
    assert station.draft is station.base  # nothing is stored

    with pytest.raises(ConfigError) as info:
        station.resolve_edits({"values": {"nope": 1}})
    assert info.value.field == "nope"
    with pytest.raises(ConfigError) as info:
        station.resolve_edits({"values": {"rows": 1}})
    assert info.value.field == "rows"
    with pytest.raises(ConfigError) as info:
        station.resolve_edits({"values": {"selection": "telepathy"}})
    assert info.value.field == "selection"
    with pytest.raises(ConfigError) as info:
        station.resolve_edits({"values": {"blocks": "3"}})  # no string coercion
    assert info.value.field == "blocks"
    with pytest.raises(ValueError, match="未知请求字段"):
        station.resolve_edits({"rows": 8})
    with pytest.raises(ConfigError):
        station.resolve_edits({"devices": {"telepathy": {}}})


# ---------------------------------------------------------------- HTTP API
def test_config_endpoint_returns_schema_and_values(station) -> None:
    status, payload = _get(station, "/api/config")
    assert status == 200
    assert payload["control"] is True
    assert payload["locked"] is False
    assert payload["busy"] is False
    assert payload["replay_of"] is None
    assert payload["values"]["blocks"] == station.base.config.blocks
    assert "input_devices" not in payload["values"]
    assert payload["devices"]["reward"]["serial"]["port"] == "COM3"
    assert payload["devices"]["input"] == {"mouse": {}}
    fields = {
        field["name"]: field
        for group in payload["schema"]["groups"]
        for field in group["fields"]
    }
    assert fields["trials"]["scope"] == "experiment"
    assert fields["lsl_state"]["scope"] == "device"
    assert "reward" in payload["schema"]["devices"]
    assert payload["sources"]["blocks"] == "default"
    assert payload["sources"]["reward_devices.serial.port"] == "device_default"
    assert payload["files"] == {}
    assert payload["editable"]["blocks"] is True
    assert "dashboard_port" not in payload["editable"]
    assert "serial_ports" in payload["options"]


def test_snapshot_reports_the_running_paradigm(station) -> None:
    payload = station.snapshot()
    assert payload["paradigm"]["name"] == "web_grid"
    assert payload["paradigm"]["title"] == "BCI Web-Grid"
    assert payload["paradigm"]["description"]
    assert payload["locked"] is False
    assert payload["reward_device"]["kind"] == "serial"
    assert payload["reward_device"]["params"]["port"] == "COM3"


def test_config_endpoint_reports_startup_source() -> None:
    board = make_station(base=make_resolved(rows=8))
    try:
        _, payload = _get(board, "/api/config")
        assert payload["values"]["rows"] == 8
        assert payload["sources"]["rows"] == "cli"
        assert payload["sources"]["cols"] == "default"
    finally:
        board.close()


def test_config_endpoint_reports_source_files(tmp_path) -> None:
    board = make_station(base=_base_with_device_file(tmp_path))
    try:
        _, payload = _get(board, "/api/config")
        source = payload["sources"]["input_devices.joystick.port"]
        kind, _, key = source.partition(":")
        assert kind == "device"
        assert Path(payload["files"][key]["path"]).name == "velocity_input.toml"
        assert len(payload["files"][key]["sha256"]) == 64
        assert payload["devices"]["input"]["joystick"]["port"] == "COM4"
        assert payload["sources"]["rows"] == "default"
    finally:
        board.close()


def test_page_is_served(station) -> None:
    with urllib.request.urlopen(_url(station, "/"), timeout=5) as response:
        body = response.read().decode("utf-8")
    assert response.status == 200
    assert "BCI MI" in body
    assert "/assets/" in body


def test_start_rejects_bad_parameters(station) -> None:
    status, payload = _post(station, "/api/start", {"values": {"rows": 1}})
    assert status == 400
    assert payload["field"] == "rows"
    assert "rows" in payload["error"]
    status, payload = _post(station, "/api/start", {"values": {"bogus": True}})
    assert status == 400 and payload["field"] == "bogus"
    status, payload = _post(
        station, "/api/start", {"devices": {"input": {"joystick": {"bogus": 1}}}}
    )
    assert status == 400 and payload["field"] == "input_devices.joystick.bogus"
    # A body must hold only `values` and `devices` (400 without a field).
    status, payload = _post(station, "/api/start", {"rows": 8})
    assert status == 400 and "未知请求字段" in payload["error"]
    assert "field" not in payload
    assert not station.controller._pending


def test_start_rejects_bootstrap_fields(station) -> None:
    status, payload = _post(station, "/api/start", {"values": {"dashboard_port": 9000}})
    assert status == 400
    assert payload["field"] == "dashboard_port"
    assert "startup" in payload["error"]
    with pytest.raises(ConfigError):
        station.start({"values": {"dashboard": False}})


def test_start_queues_a_validated_run(station) -> None:
    status, payload = _post(
        station,
        "/api/start",
        {"values": {"blocks": 2, "trials": 5, "rows": 6, "cols": 6}},
    )
    assert status == 200 and payload["ok"] is True
    assert payload["config"]["blocks"] == 2
    # The queued request is what serve() will pick up first.
    request = station.controller.acquire()
    assert request is not None
    resolved, source, run_id = request
    assert (resolved.config.blocks, resolved.config.trials, source) == (2, 5, "web")
    assert resolved.sources["blocks"].text() == "webui"
    assert resolved.sources["dashboard_host"].text() == "default"
    assert resolved.files == {}
    # A second start while one is queued/running is refused.
    status, payload = _post(station, "/api/start", {})
    assert status == 409
    station.controller.finish(station.controller._current["run_id"], "finished")


def test_webui_source_marks_only_changed_fields() -> None:
    board = make_station(base=make_resolved(rows=8))
    try:
        status, _ = _post(board, "/api/start", {"values": {"cols": 9}})
        assert status == 200
        request = board.controller.acquire()
        assert request is not None
        resolved, _, _ = request
        assert resolved.config.rows == 8
        assert resolved.sources["rows"].text() == "cli"
        assert resolved.sources["cols"].text() == "webui"
    finally:
        board.close()


def test_webui_device_edit_drops_file_provenance(tmp_path) -> None:
    board = make_station(base=_base_with_device_file(tmp_path))
    try:
        status, _ = _post(
            board, "/api/start", {"devices": {"input": {"joystick": {"port": "COM9"}}}}
        )
        assert status == 200
        request = board.controller.acquire()
        assert request is not None
        resolved, _, _ = request
        assert resolved.config.device("input")["port"] == "COM9"
        assert resolved.sources["input_devices.joystick.port"].text() == "webui"
        assert resolved.files == {}
    finally:
        board.close()


def test_webui_unchanged_device_field_keeps_file_provenance(tmp_path) -> None:
    board = make_station(base=_base_with_device_file(tmp_path))
    try:
        status, _ = _post(board, "/api/start", {})
        assert status == 200
        request = board.controller.acquire()
        assert request is not None
        resolved, _, _ = request
        source = resolved.sources["input_devices.joystick.port"]
        assert source.kind == "device"
        assert resolved.file_for("input_devices.joystick.port") is not None
        assert resolved.files == board.base.files
    finally:
        board.close()


def test_stop_before_start_does_nothing(station) -> None:
    status, _ = _post(station, "/api/stop", {})
    assert status == 400
    status, _ = _post(station, "/api/stop", {"run_id": "00000000-0000-4000-8000-000000000001"})
    assert status == 409


# ---------------------------------------------------------------- the draft
def test_draft_carries_over_between_runs(station) -> None:
    first = _start_and_run(
        station,
        {
            "values": {"rows": 6, "subject": "s2"},
            "devices": {"reward": {"serial": {"port": "COM5"}}},
        },
    )
    assert station.draft is first
    payload = station.config_payload()
    assert payload["values"]["rows"] == 6
    assert payload["sources"]["rows"] == "webui"
    assert payload["devices"]["reward"]["serial"]["port"] == "COM5"
    assert payload["sources"]["reward_devices.serial.port"] == "webui"

    # An unchanged form starts the next run with the same values and sources.
    second = _start_and_run(station, {})
    assert second.config.to_dict() == first.config.to_dict()
    assert _sources(second) == _sources(first)
    # The run did not revert to the process configuration.
    assert second.config.rows == 6 and station.base.config.rows != 6


def test_import_then_edit_then_start(station, tmp_path) -> None:
    # Build a session snapshot on another panel and import it here.
    other = make_station()
    try:
        name, text = other.export_config({"values": {"rows": 7, "trials": 3}}, "session")
    finally:
        other.close()
    assert name == SESSION_CONFIG_NAME

    result = station.import_config(name, text.encode("utf-8"))
    assert result["ok"] is True and result["kind"] == "session"
    # Session snapshots carry no start-up settings, so nothing is ignored.
    assert result["ignored"] == []
    config = result["config"]
    assert config["values"]["rows"] == 7
    source = config["sources"]["rows"]
    assert source.startswith("import:")
    key = source.split(":", 1)[1]
    assert config["files"][key]["path"] == SESSION_CONFIG_NAME
    assert len(config["files"][key]["sha256"]) == 64
    assert config["sources"]["dashboard_port"] == "default"

    resolved = _start_and_run(station, {"values": {"cols": 5}})
    assert (resolved.config.rows, resolved.config.trials, resolved.config.cols) == (7, 3, 5)
    assert resolved.sources["rows"].text() == source
    assert resolved.sources["trials"].kind == "import"
    assert resolved.sources["cols"].text() == "webui"
    assert resolved.sources["dashboard_port"].text() == "default"
    assert key in resolved.files


def test_import_experiment_and_device_files(station) -> None:
    result = station.import_config(
        "exp.toml", b"rows = 9\ncols = 4\ndashboard_port = 9999\n"
    )
    assert result["kind"] == "experiment"
    assert result["ignored"] == ["dashboard_port"]
    draft = station.draft
    assert (draft.config.rows, draft.config.cols) == (9, 4)
    assert draft.config.dashboard_port == station.base.config.dashboard_port
    assert draft.sources["rows"].text() == "import:exp"
    assert draft.sources["blocks"].text() == "default"

    result = station.import_config(
        "dev.toml", b'lsl_state = true\n[reward_devices.serial]\nport = "COM8"\n'
    )
    assert result["kind"] == "device"
    draft = station.draft
    assert draft.config.lsl_state is True
    assert draft.config.device("reward")["port"] == "COM8"
    assert draft.sources["reward_devices.serial.port"].text() == "import:dev"
    assert draft.config.rows == 9  # the earlier import stays
    assert set(draft.files) == {"exp", "dev"}


def test_import_rejects_bad_files(station) -> None:
    with pytest.raises(ConfigError, match="mixes"):
        station.import_config("mixed.toml", b"rows = 9\nlsl_state = true\n")
    with pytest.raises(ConfigError, match="unknown"):
        station.import_config("unknown.toml", b"no_such_field = 9\n")
    with pytest.raises(ConfigError):
        station.import_config("bad.toml", b"rows = [")
    with pytest.raises(ValueError, match="文件过大"):
        station.import_config("big.toml", b"#" * (300 * 1024))
    center = make_station("center_out")
    try:
        _, text = center.export_config({}, "session")
    finally:
        center.close()
    with pytest.raises(ValueError, match="center_out"):
        station.import_config("co.toml", text.encode("utf-8"))
    assert station.draft is station.base

    status, payload = _post(
        station, "/api/config/import", {"filename": "mixed.toml", "content": "rows = 9\nlsl_state = true\n"}
    )
    assert status == 400 and "mixes" in payload["error"]
    status, payload = _post(station, "/api/config/import", {"filename": "x.toml"})
    assert status == 400


def test_import_and_reset_over_http(station) -> None:
    status, payload = _post(
        station, "/api/config/import", {"filename": "exp.toml", "content": "rows = 5\n"}
    )
    assert status == 200 and payload["kind"] == "experiment"
    _, config = _get(station, "/api/config")
    assert config["values"]["rows"] == 5
    assert config["sources"]["rows"] == "import:exp"

    status, payload = _post(station, "/api/config/reset")
    assert status == 200
    assert payload["values"]["rows"] == station.base.config.rows
    assert payload["sources"]["rows"] == "default"
    assert station.draft is station.base


def test_reset_restores_the_base_after_a_run(station) -> None:
    _start_and_run(station, {"values": {"rows": 6}})
    assert station.draft.config.rows == 6
    payload = station.reset_draft()
    assert payload["values"]["rows"] == station.base.config.rows
    assert station.draft is station.base


def test_export_formats_round_trip(station, tmp_path) -> None:
    edits = {
        "values": {"rows": 6, "lsl_state": True},
        "devices": {"reward": {"serial": {"port": "COM5"}}},
    }
    name, text = station.export_config(edits, "experiment")
    assert name == "experiment.toml"
    experiment = tomllib.loads(text)
    assert experiment["rows"] == 6
    assert experiment["dashboard_port"] == 8765  # startup settings belong here
    assert "lsl_state" not in experiment and "reward_devices" not in experiment

    name, text = station.export_config(edits, "device")
    assert name == "devices.toml"
    devices = tomllib.loads(text)
    assert devices["lsl_state"] is True
    assert devices["reward_devices"]["serial"]["port"] == "COM5"
    assert "rows" not in devices

    name, text = station.export_config(edits, "session")
    assert name == SESSION_CONFIG_NAME
    document = tomllib.loads(text)
    assert document["session"]["kind"] == "export"
    assert document["session"]["paradigm"] == "web_grid"
    assert "created_utc" in document["session"]
    assert document["config"]["rows"] == 6
    assert "sources" not in document
    assert parse_session_document(text.encode("utf-8"), name).paradigm == "web_grid"

    # Exporting stores nothing.
    assert station.draft is station.base
    with pytest.raises(ValueError, match="format"):
        station.export_config(edits, "yaml")

    # The two plain files resolve back to the same configuration.
    (tmp_path / "experiment.toml").write_text(
        station.export_config(edits, "experiment")[1], encoding="utf-8"
    )
    (tmp_path / "devices.toml").write_text(
        station.export_config(edits, "device")[1], encoding="utf-8"
    )
    reloaded = resolve(
        WEB_GRID,
        FAMILIES,
        [
            experiment_file_layer(tmp_path / "experiment.toml"),
            device_file_layer(tmp_path / "devices.toml"),
        ],
    )
    assert reloaded.config.to_dict() == station.resolve_edits(edits).config.to_dict()


def test_export_over_http(station) -> None:
    status, body, headers = _post_raw(
        station, "/api/config/export?format=device", {"values": {"lsl_state": True}}
    )
    assert status == 200
    assert 'filename="devices.toml"' in headers["Content-Disposition"]
    assert tomllib.loads(body.decode("utf-8"))["lsl_state"] is True
    status, body, _ = _post_raw(station, "/api/config/export?format=nope")
    assert status == 400
    status, body, _ = _post_raw(station, "/api/config/export", {"values": {"rows": 1}})
    assert status == 400 and json.loads(body)["field"] == "rows"


def test_validate_devices_checks_without_storing(station) -> None:
    result = station.validate_devices(
        {
            "values": {"input": "joystick"},
            "devices": {"input": {"joystick": {"port": "COM7", "invert_x": True}}},
        }
    )
    assert result["input"]["kind"] == "joystick"
    assert result["input"]["params"]["port"] == "COM7"
    assert result["input"]["params"]["invert_x"] is True
    assert result["reward"]["kind"] == "serial"
    assert station.draft is station.base

    status, payload = _post(
        station,
        "/api/devices/validate",
        {"devices": {"input": {"joystick": {"stale_after": "soon"}}}},
    )
    assert status == 400
    assert payload["field"] == "input_devices.joystick.stale_after"


def test_reward_self_test_uses_the_edits(station) -> None:
    result = station.reward_self_test({"values": {"reward": "test"}})
    assert result["ok"] is True
    assert result["status"] == "simulated"
    result = station.reward_self_test({"values": {"reward": "off"}})
    assert result["ok"] is True and result["backend"] == "off"
    assert station.draft is station.base
    status, payload = _post(station, "/api/reward/test", {"values": {"reward": "test"}})
    assert status == 200 and payload["status"] == "simulated"


def test_reward_status_follows_the_run_then_the_draft(station) -> None:
    assert station.controller.reward_status()["params"]["port"] == "COM3"
    resolved = station.resolve_edits({"devices": {"reward": {"serial": {"port": "COM6"}}}})
    run_id = _fake_run(station, resolved)
    status = station.controller.reward_status()
    assert status["kind"] == "serial"
    assert status["params"]["port"] == "COM6"
    station.controller.finish(run_id, "finished")
    # The run became the draft.
    assert station.controller.reward_status()["params"]["port"] == "COM6"


# ---------------------------------------------------------------- locked panel
def test_locked_panel_only_starts_and_stops() -> None:
    board = make_station(locked=True)
    try:
        payload = board.config_payload()
        assert payload["locked"] is True
        assert not any(payload["editable"].values())
        assert board.snapshot()["locked"] is True

        with pytest.raises(RuntimeError, match="锁定"):
            board.start({"values": {"rows": 6}})
        with pytest.raises(RuntimeError, match="锁定"):
            board.start({"devices": {"reward": {"serial": {"port": "COM5"}}}})
        with pytest.raises(RuntimeError, match="锁定"):
            board.import_config("exp.toml", b"rows = 6\n")
        with pytest.raises(RuntimeError, match="锁定"):
            board.reset_draft()
        status, _ = _post(board, "/api/start", {"values": {"rows": 6}})
        assert status == 409
        status, _ = _post(board, "/api/config/import", {"content": "rows = 6\n"})
        assert status == 409

        board.start({})
        resolved, _, run_id = board.controller.acquire()
        assert resolved is board.base
        board.controller.finish(run_id, "finished")
        assert board.draft is board.base
        status, _ = _post(board, "/api/start", {"values": {}})
        assert status == 200
    finally:
        board.close()


def test_readonly_station_refuses_start() -> None:
    board = make_station(control=False)
    try:
        status, payload = _post(board, "/api/start", {"values": {"blocks": 1}})
        assert status == 409 and "只读" in payload["error"]
        status, payload = _post(board, "/api/config/import", {"content": "rows = 6\n"})
        assert status == 409
        assert board.config_payload()["control"] is False
    finally:
        board.close()


# ---------------------------------------------------------------- run loop
def test_serve_runs_a_session_and_records_it(station) -> None:
    seen: dict[str, object] = {}

    def fake_run(resolved, view):
        seen["resolved"] = resolved
        assert isinstance(view, SessionView)
        view.update(phase="run", block=1, trials_done=1)
        view.add_trial({"block": 1, "trial": 1, "outcome": "hit", "rt": 0.5,
                        "misclicks": 0, "cell": "r2c2", "path_efficiency": 1.0})
        view.cursor(10.0, 20.0, fps=60.0)
        view.set_blocks([{"block": 1, "attempts": 1, "hits": 1, "misclicks": 0,
                          "bps": 1.0, "mean_rt_s": 0.5, "aborted": False}])
        assert view.stop_requested is False
        return {"attempts": 1, "hits": 1, "misclicks": 0, "timeouts": 0,
                "bps": 1.0, "duration_s": 5.0}

    queue_run(
        station,
        make_resolved(subject="s1", blocks=1, trials=1, rows=4, cols=4), "test"
    )

    thread = threading.Thread(target=RunLoop(station.controller, fake_run, station.reward_catalog).serve, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while time.time() < deadline and not station.controller._runs:
        time.sleep(0.02)
    # serve() keeps waiting for the next run by design; the thread is a daemon.

    assert seen["resolved"].config.subject == "s1"
    _, payload = _get(station, "/api/state")
    assert payload["status"] == "idle"
    assert payload["state"]["phase"] == "done"
    assert payload["state"]["config"]["rows"] == 4
    assert payload["trials"][0]["outcome"] == "hit"
    assert payload["runs"][0]["status"] == "finished"
    assert payload["runs"][0]["hits"] == 1
    assert payload["runs"][0]["bps"] == 1.0
    assert payload["runs"][0]["trials_per_block"] == 1


def test_failure_is_recorded_and_the_panel_survives(station) -> None:
    def boom(resolved, view):
        raise RuntimeError("psychopy exploded")

    queue_run(station, make_resolved(blocks=1, trials=1), "test")
    thread = threading.Thread(target=RunLoop(station.controller, boom, station.reward_catalog).serve, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while time.time() < deadline and not station.controller._runs:
        time.sleep(0.02)
    # serve() keeps waiting for the next run by design; the thread is a daemon.

    _, payload = _get(station, "/api/state")
    assert payload["runs"][0]["status"] == "failed"
    assert "psychopy exploded" in payload["runs"][0]["error"]
    assert payload["status"] == "idle"  # ready for the next run


def test_stop_request_reaches_the_view(station) -> None:
    stop_seen = threading.Event()

    def long_run(resolved, view):
        for _ in range(500):
            if view.stop_requested:
                stop_seen.set()
                return {"attempts": 0, "hits": 0, "misclicks": 0, "timeouts": 0,
                        "bps": 0.0, "duration_s": 0.0}
            time.sleep(0.01)
        return {}

    queue_run(station, make_resolved(), "test")
    thread = threading.Thread(target=RunLoop(station.controller, long_run, station.reward_catalog).serve, daemon=True)
    thread.start()
    for _ in range(100):
        if station.snapshot()["status"] in ("starting", "running"):
            break
        time.sleep(0.02)
    assert _post(station, "/api/stop", {"run_id": station.snapshot()["run_id"]})[1]["stopping"] is True
    assert stop_seen.wait(5)
    deadline = time.time() + 5
    while time.time() < deadline and not station.controller._runs:
        time.sleep(0.02)
    assert station.controller._runs[0]["status"] == "aborted"
    # serve() keeps waiting for the next run by design; the thread is a daemon.


def test_session_config_download(station, tmp_path) -> None:
    session_dir = tmp_path / "sub-01" / "ses-x"
    session_dir.mkdir(parents=True)
    content = b'[session]\nkind = "session"\n'
    (session_dir / SESSION_CONFIG_NAME).write_bytes(content)

    run_id = _fake_run(station, station.draft, FakeRecorder(session_dir, "x"))
    # Available while the run is going ...
    status, body, disposition = _get_bytes(station, f"/api/runs/{run_id}/session-config")
    assert status == 200 and body == content
    assert SESSION_CONFIG_NAME in disposition
    station.controller.finish(run_id, "finished", summary={})
    # ... and from the run history afterwards.
    assert station.controller._runs[-1]["data_dir"] == str(session_dir)
    assert station.controller._runs[-1]["session_id"] == "x"
    status, body, _ = _get_bytes(station, f"/api/runs/{run_id}/session-config")
    assert status == 200 and body == content

    status, _, _ = _get_bytes(station, "/api/runs/99/session-config")
    assert status == 404
    status, _, _ = _get_bytes(station, "/api/runs/abc/session-config")
    assert status == 404


def test_session_config_download_without_data_dir(station) -> None:
    run_id = _fake_run(station, station.draft)
    station.controller.finish(run_id, "failed", error="window failed")
    status, _, _ = _get_bytes(station, f"/api/runs/{run_id}/session-config")
    assert status == 404


def test_port_in_use_falls_back(station) -> None:
    assert (
        start_panel(station, "127.0.0.1", station.panel.port, open_browser=False)
        is None
    )


def test_null_monitor_is_inert() -> None:
    view = NullMonitor()
    view.update(phase="run")
    view.cursor(1.0, 2.0, fps=60)
    view.add_trial({})
    view.set_blocks([])
    view.close()
    assert view.stop_requested is False


# ---------------------------------------------------------------- CLI wiring
def test_cli_defaults_to_the_web_panel() -> None:
    parser = build_parser(WEB_GRID, FAMILIES)

    def load(*argv: str):
        args = parser.parse_args(normalize_argv(list(argv)))
        return args, resolve_run(args, WEB_GRID, FAMILIES).config

    args, config = load()
    assert args.command == "run" and args.run_now is False
    assert config.dashboard is True
    assert config.dashboard_port == 8765
    assert config.dashboard_open is True
    assert load("--no-dashboard")[1].dashboard is False
    assert load("--no-dashboard-open")[1].dashboard_open is False
    args, config = load("--run-now")
    assert args.run_now is True and config.dashboard is True
    args, config = load("run", "--trials", "7", "--no-fullscreen")
    assert (config.trials, config.fullscreen) == (7, False)


# ---------------------------------------------------------------- LSL state
def test_the_state_stream_cannot_be_switched_during_a_run(station) -> None:
    """The stream follows the locked configuration: there is no live switch."""
    status, _ = _post(station, "/api/lsl", {"enabled": True})
    assert status == 404
    assert not hasattr(station, "set_lsl_live")


def test_a_stream_that_cannot_be_created_fails_step_2(station, monkeypatch) -> None:
    """Fast fail: a run that asked for the state stream never goes on without it."""

    class Broken:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            raise OSError("no network interface")

    monkeypatch.setattr("bci_mi_paradigm.app.run_controller.LslStatePublisher", Broken)
    resolved = station.resolve_edits({"values": {"lsl_state": True}})
    run_id = begin_run(station, resolved, "test")
    view = SessionView(station.controller, run_id)
    view.session_locked(FakeRecorder())
    with pytest.raises(RuntimeError, match="LSL 状态流创建失败.*no network interface"):
        view.streams_opened()
    status = station.controller.lsl_status()
    assert status["live"] is False and status["streams_open"] is False
    assert "no network interface" in status["error"]
    station.controller.finish(run_id, "failed", error="RuntimeError: LSL 状态流创建失败")
    assert station.snapshot()["runs"][-1]["status"] == "failed"
    # The reason stays visible on the LSL card after the run ended.
    assert "no network interface" in station.controller.lsl_status()["error"]


def test_a_publisher_that_cannot_start_fails_step_2(station, monkeypatch, fake_lsl) -> None:
    def broken_start(self) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(fake_lsl, "start", broken_start)
    resolved = station.resolve_edits({"values": {"lsl_state": True}})
    run_id = begin_run(station, resolved, "test")
    view = SessionView(station.controller, run_id)
    view.session_locked(FakeRecorder())
    with pytest.raises(RuntimeError, match="can't start new thread"):
        view.streams_opened()
    assert station.controller.lsl_status()["live"] is False
    station.controller.finish(run_id, "failed")


def test_lsl_state_follows_the_run_config(station, fake_lsl) -> None:
    resolved = station.resolve_edits(
        {"values": {"lsl_state": True, "lsl_state_stream": "MyState", "lsl_state_rate": 5.0}}
    )
    run_id = begin_run(station, resolved, "test")
    view = SessionView(station.controller, run_id)
    view.session_locked(FakeRecorder())
    assert station.controller.lsl_status()["live"] is False  # opens in the streams step
    view.streams_opened()
    status = station.controller.lsl_status()
    assert status["live"] is True
    assert (status["stream"], status["rate"]) == ("MyState", 5.0)
    # The run's fixed facts go into the outlet metadata, built from the run config.
    meta = fake_lsl.instances[0].metadata
    assert meta["schema"] == "bcimi.state/2"
    assert meta["session"] == {
        "paradigm": "web_grid",
        "subject": resolved.config.subject,
        "session_id": "ses-fake",
    }
    assert meta["condition"]["selection"] == resolved.config.selection
    assert meta["state_rate"] == 5.0
    station.controller.finish(run_id, "finished")
    status = station.controller.lsl_status()
    assert status["live"] is False and status["running"] is False
    assert status["enabled"] is True  # the next run (the draft) has it on
    assert fake_lsl.instances[0].closed is True


def test_lsl_state_rejects_bad_rate(station) -> None:
    status, payload = _post(station, "/api/start", {"values": {"lsl_state_rate": 0.1}})
    assert status == 400
    assert payload["field"] == "lsl_state_rate"
    status, payload = _post(station, "/api/start", {"values": {"lsl_state_stream": " "}})
    assert status == 400 and payload["field"] == "lsl_state_stream"


def test_lsl_state_defaults_come_from_config() -> None:
    board = make_station(base=make_resolved(lsl_state_stream="MyState", lsl_state_rate=5.0))
    try:
        status = board.controller.lsl_status()
        assert status["enabled"] is False and status["live"] is False
        assert status["stream"] == "MyState"
        assert status["rate"] == 5.0
    finally:
        board.close()


def test_lsl_state_closes_when_the_end_screen_appears(station, fake_lsl) -> None:
    """The renderer publishes phase=done at the end screen; the stream must go
    away at that moment, not when the run teardown finishes."""
    resolved = station.resolve_edits({"values": {"lsl_state": True}})
    run_id = _fake_run(station, resolved)
    assert station.controller.lsl_status()["live"] is True

    station.controller._view_update(run_id, phase="run", trials_done=1)
    assert station.controller.lsl_status()["live"] is True

    station.controller._view_update(run_id, phase="done", target=None)
    status = station.controller.lsl_status()
    assert status["live"] is False, "stream should close when the end screen shows"
    assert status["sent"] >= 1
    assert fake_lsl.instances[0].closed is True

    # The later teardown is harmless (the outlet is already gone).
    station.controller.finish(run_id, "finished")
    assert station.controller.lsl_status()["live"] is False
    assert len(fake_lsl.instances) == 1


def test_lsl_state_stream_lives_only_during_a_run(station) -> None:
    """Real outlet: nothing while idle; the run opens it, its end closes it."""
    import pylsl

    name = f"BcimiStateTest-{time.time_ns()}"
    resolved = station.resolve_edits(
        {"values": {"lsl_state": True, "lsl_state_stream": name, "lsl_state_rate": 20.0}}
    )
    assert pylsl.resolve_byprop("name", name, timeout=1) == []

    run_id = _fake_run(station, resolved)
    try:
        streams = pylsl.resolve_byprop("name", name, timeout=15)
        assert streams, "state stream was not opened with the run"
        assert [info.source_id() for info in streams] == ["bcimi-state-ses-fake"]
        inlet = pylsl.StreamInlet(streams[0])
        inlet.open_stream(timeout=5)
        try:
            sample, _ts = inlet.pull_sample(timeout=10)
            assert sample is not None
            doc = json.loads(sample[0])
            assert doc["schema"] == "bcimi.state/2"
            assert doc["status"] == "running"
            assert "hits" in doc and "phase" in doc and "session_id" in doc
            assert "blocks" not in doc  # now in the stream metadata

            desc = inlet.info(timeout=5).desc()
            assert desc.child_value("schema") == "bcimi.state/2"
            assert desc.child("session").child_value("paradigm") == "web_grid"
            assert desc.child("condition").child_value("blocks") == str(resolved.config.blocks)
        finally:
            inlet.close_stream()

        _, state = _get(station, "/api/state")
        assert state["lsl"]["enabled"] is True
        assert state["lsl"]["live"] is True
        assert state["lsl"]["sent"] > 0
    finally:
        station.controller.finish(run_id, "finished")

    # After the run the outlet is gone, and no more samples are produced.
    assert pylsl.resolve_byprop("name", name, timeout=3) == []
    assert station.controller.lsl_status()["live"] is False


def test_lsl_snapshot_tracks_the_run(station) -> None:
    begin_run(station, make_resolved(blocks=2, trials=3, rows=5, cols=5), "test")
    station.controller._view_update(
        station.controller._current["run_id"],
        phase="run",
        block=2,
        trials_done=2,
        subject="s9",
        session_id="abc",
        target={"index": 3, "row": 1, "col": 4, "label": "r2c5", "button": 1},
    )
    station.controller._view_trial(station.controller._current["run_id"], {"outcome": "hit", "misclicks": 2})
    station.controller._view_trial(station.controller._current["run_id"], {"outcome": "timeout", "misclicks": 0})
    doc = station.controller.lsl_snapshot()
    assert doc["schema"] == "bcimi.state/2"
    assert doc["status"] == "running"
    assert doc["phase"] == "run"
    assert (doc["block"], doc["trial"]) == (2, 2)
    assert doc["target"]["label"] == "r2c5"
    assert (doc["hits"], doc["timeouts"], doc["misclicks"]) == (1, 1, 2)
    assert doc["session_id"] == "abc"
    # The run's fixed facts live in the stream metadata, not in every sample;
    # the sample's time is its LSL timestamp, so no wall-clock "utc" either.
    for key in ("paradigm", "subject", "blocks", "trials_per_block", "event_markers", "utc"):
        assert key not in doc
    station.controller.finish(station.controller._current["run_id"], "aborted")
    assert station.controller.lsl_snapshot()["status"] == "idle"


def test_final_sample_is_marked(station) -> None:
    begin_run(station, make_resolved(blocks=1, trials=1), "test")
    station.controller._view_update(station.controller._current["run_id"], phase="done")
    assert station.controller.lsl_snapshot()["final"] is False
    assert station.controller.lsl_snapshot(final=True)["final"] is True
    station.controller.finish(station.controller._current["run_id"], "finished")


def test_web_grid_publishes_flipped_targets_and_complete_trial_progress(station, fake_lsl) -> None:
    import random
    from unittest.mock import Mock

    from bci_mi_paradigm.paradigms.web_grid.geometry import Layout
    from bci_mi_paradigm.paradigms.web_grid.reporting import Reporter
    from bci_mi_paradigm.paradigms.web_grid.runner import WebGridApp
    from bci_mi_paradigm.paradigms.web_grid.session import SessionEngine

    resolved = make_resolved(
        blocks=2, trials=2, countdown_seconds=0.0, iti=0.0,
        selection="click", reward="off", lsl_state=True, lsl_state_rate=50.0,
    )
    run_id = _fake_run(station, resolved)
    publisher = fake_lsl.instances[-1]
    app = object.__new__(WebGridApp)
    app.cfg = resolved.config
    app.rec = None
    app.monitor = SessionView(station.controller, run_id)
    app.layout = Layout.create(800, 600, app.cfg.rows, app.cfg.cols)
    app._rng = random.Random(app.cfg.seed)
    app.engine = SessionEngine(app.cfg, app.layout, app._rng)
    app.reporter = Reporter(app.cfg, app.layout, monitor=app.monitor)
    app.renderer = Mock(cursor_flash_until=0.0)
    app.input = Mock(cursor_px=(0.0, 0.0))
    app.win = Mock()
    app.block = 1
    app._block_results = []
    app._block_stats = []
    app._finalized = False
    app._next_publish = 0.0
    app._fps = 0.0
    app._lsl_clock_start = None
    observable = ObservableStates(station, run_id)

    app._begin_countdown(10.0)
    for block in (1, 2):
        start = 10.0 * block
        if block == 2:
            app._next_block(start)
        app._start_countdown(start)
        app._publish_panel(start, 0.02)
        pending = publisher.snapshot()
        assert pending["phase"] == "countdown"
        assert pending["block"] == block and pending["trial"] == 0
        assert pending["target"] is None

        for index in (1, 2):
            onset = start + (index - 1) + 0.125
            offset = onset + 0.125
            app.win.flip.return_value = onset
            app._run_frame(onset - 0.025)
            active = publisher.snapshot()
            assert active["phase"] == "run"
            assert active["block"] == block and active["trial"] == index - 1
            assert active["target"]["index"] == index
            assert active["target"]["onset_s"] == onset
            target = app.engine.target
            app.input.read.return_value = (*target.centre_px, [target.required_button])
            app._run_frame(offset)

            finished = (block, index) == (2, 2)
            result = publisher.final if finished else publisher.snapshot()
            assert result["phase"] == ("done" if finished else "rest" if index == 2 else "iti")
            assert result["final"] is finished
            assert result["trial"] == result["last_trial"]["trial"] == index
            assert result["block"] == result["last_trial"]["block"] == block
            assert result["last_trial"]["offset_s"] == offset
            assert result["hits"] == (block - 1) * 2 + index
            assert result["target"] == (active["target"] if index == 1 else None)

    # No moment a periodic sample could be taken shows contradicting fields,
    # including between a block's last result and its rest/done; the last
    # result reaches the stream only with the final sample.
    assert observable.samples
    assert contradictions(observable.samples) == []
    assert not any(
        (s["last_trial"] or {}).get("block") == 2 and (s["last_trial"] or {}).get("trial") == 2
        for s in observable.samples
    )
    assert publisher.rate == 50.0
    station.controller.finish(run_id, "finished")


def test_done_is_only_ever_in_the_final_sample(station, fake_lsl) -> None:
    """``phase=done`` and the close request share one locked section."""
    run_id = _fake_run(station, make_resolved(lsl_state=True))
    publisher = fake_lsl.instances[-1]
    observable = ObservableStates(station, run_id)
    view = SessionView(station.controller, run_id)
    view.update(phase="run", block=1, trials_done=0)
    view.update(phase="done", aborted=True, target=None)
    assert [s["phase"] for s in observable.samples] == ["run"]
    assert publisher.closed and publisher.final["phase"] == "done"
    assert publisher.final["final"] is True
    station.controller.finish(run_id, "aborted")


def test_a_result_published_with_done_is_in_the_final_sample(station, fake_lsl) -> None:
    run_id = _fake_run(station, make_resolved(lsl_state=True))
    publisher = fake_lsl.instances[-1]
    observable = ObservableStates(station, run_id)
    view = SessionView(station.controller, run_id)
    view.update(phase="run", block=1, trials_done=0)
    view.add_trial(
        {"block": 1, "trial": 1, "outcome": "hit", "misclicks": 0},
        phase="done", block=1, trials_done=1, target=None,
    )
    assert [s["phase"] for s in observable.samples] == ["run"]
    assert publisher.closed
    assert publisher.final["phase"] == "done" and publisher.final["final"] is True
    assert publisher.final["trial"] == publisher.final["last_trial"]["trial"] == 1
    assert publisher.final["hits"] == 1
    station.controller.finish(run_id, "finished")


def test_web_grid_publishes_a_held_last_result_when_the_session_aborts() -> None:
    """A failure after the session's last trial still publishes its result."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    from bci_mi_paradigm.paradigms.web_grid.geometry import Cell
    from bci_mi_paradigm.paradigms.web_grid.reporting import Reporter
    from bci_mi_paradigm.paradigms.web_grid.session import TrialResult

    calls = Mock()  # records the order of calls across the monitor and the reward system
    reporter = object.__new__(Reporter)
    reporter.cfg = SimpleNamespace(trials=1)
    reporter.rec = None
    reporter.monitor = calls.monitor
    reporter._held_trial = None
    reporter.reward_system = calls.reward
    reporter.reward_system.state.return_value.as_dict.return_value = {}
    reporter._event = Mock()
    trial = TrialResult(
        index=1, cell=Cell(0, 0), required_button=1, onset=2.5, offset=3.0,
        outcome="hit", reason="click", correct=True, rt=0.5, misclicks=0,
        button=1, path_px=0.0, straight_px=0.0, path_efficiency=None, dwell=False,
    )
    reporter.trial(trial, block=1, next_phase="done", block_elapsed=3.0)
    reporter.monitor.add_trial.assert_not_called()

    summary = {"attempts": 1, "hits": 1, "misclicks": 0, "timeouts": 0, "bps": 1.0, "duration_s": 3.0}
    reporter.session_end(4.0, summary, aborted=True, block=1, trials_done=1, block_elapsed=3.0)
    (row,), fields = reporter.monitor.add_trial.call_args
    assert row["trial"] == 1 and row["offset_s"] == 3.0
    assert fields["phase"] == "done" and fields["aborted"] is True
    assert fields["trials_done"] == 1 and fields["target"] is None
    reporter.monitor.update.assert_not_called()
    # Published before the reward backend is drained.
    order = [name for name, *_ in calls.mock_calls]
    assert order.index("monitor.add_trial") < order.index("reward.close")


def test_sse_delivers_runs_and_trials(station) -> None:
    messages: list[dict] = []
    ready = threading.Event()

    def reader() -> None:
        with urllib.request.urlopen(_url(station, "/events"), timeout=5) as stream:
            for raw in stream:
                line = raw.decode("utf-8").strip()
                if line.startswith("data: "):
                    messages.append(json.loads(line[6:]))
                    if messages[-1]["runs"]:
                        ready.set()
                        return

    threading.Thread(target=reader, daemon=True).start()
    for _ in range(100):
        if messages:
            break
        time.sleep(0.02)
    queue_run(station, make_resolved(blocks=1, trials=1), "test")

    def fake_run(resolved, view):
        view.add_trial({"trial": 1, "outcome": "hit", "rt": 0.2, "misclicks": 0})
        return {"hits": 1, "attempts": 1, "bps": 0.0, "duration_s": 1.0}

    thread = threading.Thread(target=RunLoop(station.controller, fake_run, station.reward_catalog).serve, daemon=True)
    thread.start()
    assert ready.wait(8)
    # serve() keeps waiting for the next run by design; the thread is a daemon.

    assert messages[0]["reset"] is True
    assert any(m["trials"] for m in messages)
    assert all("schema" not in m for m in messages)  # form comes from /api/config
    assert messages[-1]["runs"] and messages[-1]["runs"][0]["hits"] == 1
    assert "reward_device" in messages[-1]


def test_a_second_start_before_the_run_begins_is_refused() -> None:
    station = make_station()
    try:
        station.start({})
        with pytest.raises(RuntimeError, match="等待启动"):
            station.start({})
        assert station.controller._pending  # noqa: SLF001
    finally:
        station.close()


def _race(monkeypatch, during) -> None:
    """Run ``during()`` once, right after the next resolve() of the panel finishes."""
    import bci_mi_paradigm.app.station as state_module

    original = state_module.resolve
    pending = [during]

    def racing(*args, **kwargs):
        result = original(*args, **kwargs)
        if pending:
            pending.pop()()
        return result

    monkeypatch.setattr(state_module, "resolve", racing)


def test_an_import_racing_a_start_does_not_overwrite_the_run(monkeypatch) -> None:
    station = make_station()
    try:
        started = {}
        _race(monkeypatch, lambda: started.update(config=station.start({"values": {"rows": 5}})))
        with pytest.raises(RuntimeError, match="刷新后重试"):
            station.import_config("exp.toml", b"cols = 4\n")
        # The draft is the queued run, not the import layered over the old draft.
        assert station.draft.config.rows == 5
        assert station.draft.config.cols == station.base.config.cols
    finally:
        station.close()


def test_a_start_racing_an_import_does_not_overwrite_it(monkeypatch) -> None:
    station = make_station()
    try:
        _race(monkeypatch, lambda: station.import_config("exp.toml", b"cols = 4\n"))
        with pytest.raises(RuntimeError, match="刷新后重试"):
            station.start({"values": {"rows": 5}})
        assert not station.controller._pending  # noqa: SLF001
        assert station.draft.config.cols == 4
        assert station.draft.config.rows == station.base.config.rows
    finally:
        station.close()


def test_an_import_between_queueing_and_running_is_kept() -> None:
    station = make_station()
    try:
        station.start({"values": {"rows": 5}})
        station.import_config("exp.toml", b"cols = 4\n")
        request = station.controller.acquire()  # noqa: SLF001
        assert request is not None
        assert (station.draft.config.rows, station.draft.config.cols) == (5, 4)
    finally:
        station.close()


# ---------------------------------------------------------------------------
# startup steps: locked -> (open LSL) -> ready -> (enter the paradigm)
# ---------------------------------------------------------------------------
class _Waiter:
    """Runs ``SessionView.wait_step`` in a thread, as the session start does."""

    def __init__(self, view: SessionView, step: str) -> None:
        self.result: bool | None = None
        self._thread = threading.Thread(target=self._run, args=(view, step), daemon=True)
        self._thread.start()

    def _run(self, view: SessionView, step: str) -> None:
        self.result = view.wait_step(step)

    def join(self) -> bool | None:
        self._thread.join(timeout=5)
        assert not self._thread.is_alive(), "wait_step did not return"
        return self.result


def _wait_for(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.01)


def _locked_run(station, **values) -> tuple[int, SessionView]:
    resolved = station.resolve_edits({"values": values}) if values else station.draft
    run_id = begin_run(station, resolved, "web")
    view = SessionView(station.controller, run_id)
    view.session_locked(FakeRecorder(session_id="ses-gate"))
    return run_id, view


def test_both_steps_wait_for_the_experimenter(station, fake_lsl) -> None:
    run_id, view = _locked_run(station, lsl_state=True)
    assert station.snapshot()["state"]["phase"] == "locked"

    waiter = _Waiter(view, "streams")
    _wait_for(lambda: station.snapshot()["state"].get("await") == "streams")
    # The other step cannot be skipped ahead, and LSL cannot be switched yet.
    status, payload = _post(station, "/api/run/enter", {"run_id": station.snapshot()["run_id"]})
    assert status == 409 and "进入范式" in payload["error"]

    status, payload = _post(station, "/api/run/streams", {"run_id": station.snapshot()["run_id"]})
    assert status == 200 and payload == {"ok": True, "step": "streams"}
    assert waiter.join() is True
    assert station.snapshot()["state"].get("await") is None

    # Step 2: the state stream opens with the locked session id in its metadata.
    assert view.streams_opened() == {"state": "BcimiState"}
    assert fake_lsl.instances[0].metadata["session"]["session_id"] == "ses-gate"
    assert fake_lsl.instances[0].source_id == "bcimi-state-ses-gate"
    status = station.controller.lsl_status()
    assert status["streams_open"] is True and status["live"] is True

    waiter = _Waiter(view, "paradigm")
    _wait_for(lambda: station.snapshot()["state"].get("await") == "paradigm")
    assert station.snapshot()["state"]["phase"] == "ready"
    status, _ = _post(station, "/api/run/enter", {"run_id": station.snapshot()["run_id"]})
    assert status == 200
    assert waiter.join() is True
    # Entered: no longer "ready" while the paradigm opens its window and
    # devices, on the panel and on the state stream alike.
    assert station.snapshot()["state"]["phase"] == "entering"
    assert station.controller.lsl_snapshot()["phase"] == "entering"
    station.controller.finish(run_id, "finished")
    assert station.snapshot()["state"].get("await") is None


def test_the_streams_step_is_skipped_without_the_state_stream(station) -> None:
    run_id, view = _locked_run(station)  # lsl_state is off by default
    assert view.wait_step("streams") is True
    status, _ = _post(station, "/api/run/streams", {"run_id": station.snapshot()["run_id"]})
    assert status == 409  # nothing to allow
    station.controller.finish(run_id, "finished")


def test_a_command_line_run_passes_the_steps(station) -> None:
    resolved = station.resolve_edits({"values": {"lsl_state": True}})
    run_id = begin_run(station, resolved, "cli")
    view = SessionView(station.controller, run_id)
    view.session_locked(FakeRecorder())
    assert view.wait_step("streams") is True
    assert view.wait_step("paradigm") is True
    assert station.snapshot()["state"]["phase"] == "entering"
    station.controller.finish(run_id, "finished")


def test_abort_releases_a_waiting_step(station) -> None:
    run_id, view = _locked_run(station)
    waiter = _Waiter(view, "paradigm")
    _wait_for(lambda: station.snapshot()["state"].get("await") == "paradigm")
    status, payload = _post(station, "/api/stop", {"run_id": station.snapshot()["run_id"]})
    assert status == 200 and payload["stopping"] is True
    assert waiter.join() is False
    assert station.snapshot()["state"]["phase"] == "ready"  # never entered
    station.controller.finish(run_id, "aborted")


def test_closing_the_panel_releases_a_waiting_step() -> None:
    board = make_station()
    run_id = begin_run(board, board.draft, "web")
    view = SessionView(board.controller, run_id)
    view.session_locked(FakeRecorder())
    waiter = _Waiter(view, "paradigm")
    _wait_for(lambda: board.snapshot()["state"].get("await") == "paradigm")
    board.close()
    assert waiter.join() is False


def test_a_read_only_panel_cannot_allow_a_step() -> None:
    board = make_station(control=False)
    try:
        status, payload = _post(board, "/api/run/enter", {"run_id": "00000000-0000-4000-8000-000000000001"})
        assert status == 409 and "只读" in payload["error"]
    finally:
        board.close()


# ---------------------------------------------------------------------------
# the outlet belongs to its publisher thread
# ---------------------------------------------------------------------------
class RecordingOutlet:
    """An outlet that records which thread created and used it; closing is slow."""

    instances: list[RecordingOutlet] = []

    def __init__(self, stream_name, metadata=None, *, source_id="") -> None:
        self.stream_name, self.source_id, self.sent = stream_name, source_id, 0
        self.pushed: list[dict] = []
        self.threads: set[str] = {threading.current_thread().name}  # who created it
        self.closed = False
        RecordingOutlet.instances.append(self)

    def _used(self) -> None:
        self.threads.add(threading.current_thread().name)

    def push(self, payload) -> None:
        self._used()
        self.pushed.append(payload)
        self.sent += 1

    def consumers(self) -> int:
        self._used()
        return 1

    def close(self) -> None:
        self._used()
        time.sleep(0.5)  # liblsl can take a while to tear an outlet down
        self.closed = True


@pytest.fixture
def recording_outlets(monkeypatch):
    import functools

    from bci_mi_paradigm.recording.lsl_state import LslStatePublisher

    RecordingOutlet.instances = []
    monkeypatch.setattr(
        "bci_mi_paradigm.app.run_controller.LslStatePublisher",
        functools.partial(LslStatePublisher, outlet_factory=RecordingOutlet),
    )
    return RecordingOutlet


def test_only_the_publisher_thread_uses_the_outlet(station, recording_outlets) -> None:
    resolved = station.resolve_edits({"values": {"lsl_state": True, "lsl_state_rate": 50.0}})
    run_id = _fake_run(station, resolved)
    _wait_for(lambda: recording_outlets.instances and recording_outlets.instances[0].pushed)
    _wait_for(lambda: station.controller.lsl_status()["consumers"] == 1)  # cached, not queried here

    started = time.monotonic()
    station.controller._view_update(run_id, phase="done")  # the render loop shows the end screen
    assert time.monotonic() - started < 0.3, "the end screen must not wait for liblsl"
    station.controller.finish(run_id, "finished")

    outlet = recording_outlets.instances[0]
    _wait_for(lambda: outlet.closed)
    assert outlet.threads == {"bcimi-lsl-state"}
    assert outlet.pushed[-1]["final"] is True and outlet.pushed[-1]["phase"] == "done"
    assert station.controller.lsl_status()["sent"] == outlet.sent


def test_a_publisher_never_pushes_another_runs_state(station, recording_outlets) -> None:
    resolved = station.resolve_edits({"values": {"lsl_state": True, "lsl_state_rate": 50.0}})
    first = _fake_run(station, resolved)
    publisher = station.controller._lsl_publisher
    station.controller._lsl_publisher = None  # as if it had been lost, still running
    station.controller.finish(first, "finished")
    second = _fake_run(station, resolved, FakeRecorder(session_id="ses-second"))
    _wait_for(lambda: len(recording_outlets.instances) == 2 and recording_outlets.instances[1].pushed)
    time.sleep(0.1)
    lost = recording_outlets.instances[0]
    assert all(doc["session_id"] != "ses-second" for doc in lost.pushed)
    assert recording_outlets.instances[1].source_id == "bcimi-state-ses-second"
    publisher.close()
    station.controller.finish(second, "finished")


def test_closing_the_station_waits_for_a_just_closed_stream(station, recording_outlets) -> None:
    """Ctrl+C: the run ends, then the station closes and the process exits."""
    resolved = station.resolve_edits({"values": {"lsl_state": True, "lsl_state_rate": 50.0}})
    run_id = _fake_run(station, resolved)
    _wait_for(lambda: recording_outlets.instances and recording_outlets.instances[0].pushed)
    station.controller.finish(run_id, "stopped")  # asks the publisher to close, returns at once
    station.close()
    outlet = recording_outlets.instances[0]
    assert outlet.closed, "close() must wait for the final sample and the outlet"
    assert outlet.pushed[-1]["final"] is True


# ---------------------------------------------------------------------------
# fast fail: a state-stream description that cannot be written stops the start
# ---------------------------------------------------------------------------
def _broken_extras(station, monkeypatch, extras) -> None:
    monkeypatch.setattr(station.paradigm, "stream_extras", extras, raising=False)


def test_a_bad_stream_description_refuses_the_start(station, monkeypatch, tmp_path) -> None:
    _broken_extras(station, monkeypatch, lambda config: {"order": [1, 2]})
    status, payload = _post(
        station, "/api/start", {"values": {"lsl_state": True, "output_dir": str(tmp_path)}}
    )
    assert status == 400
    assert payload["field"] == "lsl_state"
    assert "paradigm.order" in payload["error"] and "关闭“发布 LSL 状态流”" in payload["error"]
    # Nothing was queued and no session directory exists.
    assert not station.controller._pending and station.snapshot()["status"] == "idle"
    assert list(tmp_path.iterdir()) == []


def test_a_failing_stream_extras_refuses_the_start(station, monkeypatch) -> None:
    def extras(config):
        raise KeyError("grid")

    _broken_extras(station, monkeypatch, extras)
    status, payload = _post(station, "/api/start", {"values": {"lsl_state": True}})
    assert status == 400 and payload["field"] == "lsl_state"
    assert "KeyError" in payload["error"]


def test_without_the_state_stream_its_description_is_not_checked(station, monkeypatch) -> None:
    _broken_extras(station, monkeypatch, lambda config: {"order": [1, 2]})
    status, _ = _post(station, "/api/start", {"values": {"lsl_state": False}})
    assert status == 200
    assert station.controller.acquire() is not None  # queued as usual


def test_a_bad_stream_description_stops_a_run_now_start(station, monkeypatch) -> None:
    from bci_mi_paradigm.core.params import ConfigError

    _broken_extras(station, monkeypatch, lambda config: {"a b": 1})
    resolved = station.resolve_edits({"values": {"lsl_state": True}})
    with pytest.raises(ConfigError, match=r"paradigm\.'a b'"):
        queue_run(station, resolved, source="cli")
    assert not station.controller._pending


# ---------------------------------------------------------------------------
# the publisher thread creates its own outlet: no outlet without an owner
# ---------------------------------------------------------------------------
def _publisher(factory, **kwargs):
    from bci_mi_paradigm.recording.lsl_state import LslStatePublisher

    return LslStatePublisher(
        lambda: {"phase": "ready"}, "T", 50.0, outlet_factory=factory, **kwargs
    )


def test_no_outlet_exists_when_the_publisher_thread_cannot_start(monkeypatch) -> None:
    RecordingOutlet.instances = []
    publisher = _publisher(RecordingOutlet)

    def no_thread() -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(publisher._thread, "start", no_thread)
    with pytest.raises(RuntimeError, match="can't start new thread"):
        publisher.start()
    assert RecordingOutlet.instances == []  # nothing was ever advertised
    assert publisher.join(timeout=0) is True  # and nothing to wait for


def test_start_raises_what_kept_the_outlet_from_being_created() -> None:
    def broken(*args: Any, **kwargs: Any):
        raise OSError("no network interface")

    publisher = _publisher(broken)
    with pytest.raises(OSError, match="no network interface"):
        publisher.start()
    assert publisher.join(timeout=1) is True


def test_an_outlet_created_after_the_timeout_is_closed_at_once() -> None:
    RecordingOutlet.instances = []

    def slow(*args: Any, **kwargs: Any) -> RecordingOutlet:
        time.sleep(0.3)  # liblsl took too long
        return RecordingOutlet(*args, **kwargs)

    publisher = _publisher(slow, open_timeout=0.05)
    with pytest.raises(TimeoutError):
        publisher.start()
    assert publisher.join(timeout=3) is True
    outlet = RecordingOutlet.instances[0]
    assert outlet.closed and outlet.pushed == []  # abandoned: never published
    assert outlet.threads == {"bcimi-lsl-state"}


def test_a_real_publisher_whose_outlet_fails_fails_step_2(station, monkeypatch) -> None:
    import functools

    from bci_mi_paradigm.recording.lsl_state import LslStatePublisher

    def broken(*args: Any, **kwargs: Any):
        raise OSError("no network interface")

    monkeypatch.setattr(
        "bci_mi_paradigm.app.run_controller.LslStatePublisher",
        functools.partial(LslStatePublisher, outlet_factory=broken),
    )
    resolved = station.resolve_edits({"values": {"lsl_state": True}})
    run_id = begin_run(station, resolved, "test")
    view = SessionView(station.controller, run_id)
    view.session_locked(FakeRecorder())
    with pytest.raises(RuntimeError, match=r"LSL 状态流创建失败（OSError: no network interface）"):
        view.streams_opened()
    assert station.controller.lsl_status()["live"] is False
    station.controller.finish(run_id, "failed")


# ---------------------------------------------------------------------------
# the page's log never waits for the Station lock
# ---------------------------------------------------------------------------
def test_logging_never_waits_for_the_station_lock(station) -> None:
    """A thread may log while another one holds the Station lock.

    The panel's log sink runs inside loguru's handler lock; when it took the
    Station lock, a session thread logging under the Station lock and any
    other thread logging at the same time deadlocked each other.
    """
    from loguru import logger

    logged = threading.Event()

    def other_thread() -> None:
        logger.info("logged while the Station lock is held")
        logged.set()

    with station.controller._cond:  # e.g. the session thread inside a startup wait
        threading.Thread(target=other_thread, daemon=True).start()
        assert logged.wait(2), "logging waited for the Station lock"
    assert any(
        "logged while the Station lock is held" in line for line in station.panel.logs.since(0)[0]
    )


def test_a_new_log_line_reaches_an_idle_page(station) -> None:
    """Logging does not wake the SSE streams; they still pick it up within LOG_POLL."""
    messages: list[bytes] = []
    threading.Thread(
        target=stream_events, args=(station, station.panel.logs, threading.Event(), messages.append),
        daemon=True,
    ).start()
    _wait_for(lambda: messages)  # the first, full message
    first = len(messages)
    station.panel.logs.append("a line while nothing else changes")
    started = time.monotonic()
    _wait_for(lambda: any(b"a line while nothing else changes" in m for m in messages[first:]))
    assert time.monotonic() - started < 1.0


# ---------------------------------------------------------------------------
# between "开启 LSL" and an open stream, the card says it is being created
# ---------------------------------------------------------------------------
def _gated_publishers(monkeypatch, *, fail: bool = False):
    """Publishers whose outlet creation waits for ``release`` (and may fail)."""
    import functools

    from bci_mi_paradigm.recording.lsl_state import LslStatePublisher

    release = threading.Event()

    def gated(*args: Any, **kwargs: Any):
        assert release.wait(5)
        if fail:
            raise OSError("no network interface")
        return RecordingOutlet(*args, **kwargs)

    monkeypatch.setattr(
        "bci_mi_paradigm.app.run_controller.LslStatePublisher",
        functools.partial(LslStatePublisher, outlet_factory=gated),
    )
    return release


def test_the_lsl_card_knows_the_stream_is_being_created(station, monkeypatch) -> None:
    release = _gated_publishers(monkeypatch)
    run_id, view = _locked_run(station, lsl_state=True)
    waiter = _Waiter(view, "streams")
    _wait_for(lambda: station.snapshot()["state"].get("await") == "streams")
    assert station.controller.lsl_status()["opening"] is False  # still waiting for the click

    _post(station, "/api/run/streams", {"run_id": station.snapshot()["run_id"]})
    assert waiter.join() is True
    # Allowed, not open yet: the same locked section that cleared "await" set it.
    status = station.controller.lsl_status()
    assert status["opening"] is True and status["streams_open"] is False
    assert station.snapshot()["state"].get("await") is None

    opener = threading.Thread(target=view.streams_opened, daemon=True)
    opener.start()
    time.sleep(0.1)
    assert station.controller.lsl_status()["opening"] is True  # creating, held by the gate
    release.set()
    opener.join(5)
    status = station.controller.lsl_status()
    assert status["opening"] is False and status["streams_open"] is True and status["live"] is True
    station.controller.finish(run_id, "finished")
    assert station.controller.lsl_status()["opening"] is False


def test_a_failed_creation_ends_the_opening_state(station, monkeypatch) -> None:
    release = _gated_publishers(monkeypatch, fail=True)
    release.set()
    run_id, view = _locked_run(station, lsl_state=True)
    waiter = _Waiter(view, "streams")
    _wait_for(lambda: station.snapshot()["state"].get("await") == "streams")
    _post(station, "/api/run/streams", {"run_id": station.snapshot()["run_id"]})
    assert waiter.join() is True
    with pytest.raises(RuntimeError, match="LSL 状态流创建失败"):
        view.streams_opened()
    status = station.controller.lsl_status()
    assert status["opening"] is False and status["streams_open"] is False
    assert "no network interface" in status["error"]
    station.controller.finish(run_id, "failed")


def test_no_opening_state_without_a_state_stream(station) -> None:
    run_id, view = _locked_run(station)  # lsl_state off: step 2 is skipped
    assert view.wait_step("streams") is True
    assert station.controller.lsl_status()["opening"] is False
    view.streams_opened()
    assert station.controller.lsl_status()["opening"] is False
    station.controller.finish(run_id, "finished")


def test_ctrl_c_right_after_the_publisher_started_closes_it(station, monkeypatch) -> None:
    """Interrupted between start() and the station taking the publisher over."""
    import functools

    from bci_mi_paradigm.recording.lsl_state import LslStatePublisher

    RecordingOutlet.instances = []

    class InterruptedAfterStart(LslStatePublisher):
        def start(self) -> None:
            super().start()
            raise KeyboardInterrupt

    monkeypatch.setattr(
        "bci_mi_paradigm.app.run_controller.LslStatePublisher",
        functools.partial(InterruptedAfterStart, outlet_factory=RecordingOutlet),
    )
    resolved = station.resolve_edits({"values": {"lsl_state": True}})
    run_id = begin_run(station, resolved, "test")
    view = SessionView(station.controller, run_id)
    view.session_locked(FakeRecorder())
    with pytest.raises(KeyboardInterrupt):
        view.streams_opened()
    assert station.controller._lsl_publisher is None  # never taken over...
    station.controller.finish(run_id, "stopped")  # what serve() does on Ctrl+C
    station.close()  # ...but close() still waits for its outlet
    outlet = RecordingOutlet.instances[0]
    assert outlet.closed and outlet.threads == {"bcimi-lsl-state"}


# ---------------------------------------------------------------------------
# the page follows the publisher's counts while a startup step waits
# ---------------------------------------------------------------------------
def test_the_page_sees_a_recorder_connect_while_step_3_waits(station, fake_lsl) -> None:
    """Nothing else changes at the step-3 gate; the card must still update."""
    run_id, view = _locked_run(station, lsl_state=True)
    waiter = _Waiter(view, "streams")
    _wait_for(lambda: station.snapshot()["state"].get("await") == "streams")
    _post(station, "/api/run/streams", {"run_id": station.snapshot()["run_id"]})
    assert waiter.join() is True
    view.streams_opened()
    waiter = _Waiter(view, "paradigm")
    _wait_for(lambda: station.snapshot()["state"].get("await") == "paradigm")
    publisher = fake_lsl.instances[0]

    messages: list[bytes] = []
    threading.Thread(
        target=stream_events, args=(station, station.panel.logs, threading.Event(), messages.append),
        daemon=True,
    ).start()

    def lsl_seen() -> list[dict]:
        return [json.loads(m[len(b"data: "):])["lsl"] for m in messages if m.startswith(b"data:")]

    _wait_for(lambda: lsl_seen())
    assert lsl_seen()[-1]["consumers"] == 0
    publisher.consumers = 1  # LabRecorder connects; no state change, no log line
    _wait_for(lambda: lsl_seen()[-1]["consumers"] == 1, timeout=2)
    publisher.sent = 25  # 2.5 s of samples at 10 Hz
    _wait_for(lambda: lsl_seen()[-1]["sent"] == 25, timeout=2)
    count = len(messages)
    publisher.sent = 26  # still within the same second of samples: no new message
    time.sleep(0.6)
    assert len(messages) == count

    _post(station, "/api/stop", {"run_id": station.snapshot()["run_id"]})
    assert waiter.join() is False
    station.controller.finish(run_id, "aborted")


def test_the_end_screen_asks_the_publisher_to_close_under_the_lock(station, fake_lsl) -> None:
    """The close request is made while the final sample is built under the lock.

    A sample the publisher builds afterwards needs the lock too, so it always
    sees the request (and is dropped) - nothing newer precedes the final one.
    """
    resolved = station.resolve_edits({"values": {"lsl_state": True}})
    run_id = _fake_run(station, resolved)
    publisher = fake_lsl.instances[0]
    closed_under_lock: list[bool] = []
    original_close = publisher.close

    def close(final=None) -> None:
        closed_under_lock.append(station.controller._cond._is_owned())
        original_close(final)

    publisher.close = close
    station.controller._view_update(run_id, phase="done")  # the end screen appears
    assert closed_under_lock == [True]
    assert publisher.final is not None and publisher.final["final"] is True
    station.controller.finish(run_id, "finished")


def test_a_step_after_an_abort_is_not_announced(station, monkeypatch) -> None:
    """中止 while step 2 creates the stream: step 3 must not be announced.

    The session still calls wait_step("paradigm") once the stream is open; it
    must return False without setting "await", changing the phase or logging
    "waiting for the experimenter".
    """
    release = _gated_publishers(monkeypatch)  # outlet creation waits for release
    run_id, view = _locked_run(station, lsl_state=True)
    waiter = _Waiter(view, "streams")
    _wait_for(lambda: station.snapshot()["state"].get("await") == "streams")
    _post(station, "/api/run/streams", {"run_id": station.snapshot()["run_id"]})
    assert waiter.join() is True
    opener = threading.Thread(target=view.streams_opened, daemon=True)
    opener.start()
    _wait_for(lambda: station.controller.lsl_status()["opening"])
    assert station.stop(station.snapshot()["run_id"]) is True  # 中止 while the stream is being created
    release.set()
    opener.join(5)

    before = station.snapshot()["state"]["phase"]
    assert view.wait_step("paradigm") is False
    state = station.snapshot()["state"]
    assert state.get("await") is None and state["phase"] == before
    assert not any(
        "waiting for the experimenter: paradigm" in line for line in station.panel.logs.since(0)[0]
    )
    station.controller.finish(run_id, "aborted")
