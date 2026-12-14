"""The shared session start: lock (refuse, allocate, snapshot), streams, then run."""

from __future__ import annotations

import csv
import inspect
import json
from pathlib import Path
from uuid import uuid4

import pytest
from loguru import logger

from bci_mi_paradigm.app import session as session_module
from bci_mi_paradigm.app.families import build_device_families
from bci_mi_paradigm.app.session import allocate_session, start_session
from bci_mi_paradigm.app.run_loop import RunLoop
from bci_mi_paradigm.app.station import Station
from bci_mi_paradigm.core.paradigm import ExperimentResult
from bci_mi_paradigm.core.config_io import load_session_config, read_session_config
from bci_mi_paradigm.core.config_resolve import Layer, resolve
from bci_mi_paradigm.core.monitor import NullMonitor
from bci_mi_paradigm.app.run_state import SessionView
from bci_mi_paradigm.paradigms.web_grid.paradigm import WebGridParadigm

CLEAN = {"branch": "dev", "commit": "abc1234", "commit_short": "abc1234",
         "dirty": False, "changes": [], "git": True}


class RecordingParadigm(WebGridParadigm):
    """The web-grid paradigm with a fake run: records what it saw."""

    def __init__(self, fail: Exception | None = None) -> None:
        self.seen: dict[str, object] = {}
        self.fail = fail

    def run(self, config, recorder, monitor=None):
        if monitor is not None and hasattr(monitor, "steps"):
            monitor.steps.append("run")
        self.seen["snapshot_exists"] = (recorder.dir / "session-config.toml").exists()
        self.seen["session_id"] = recorder.session_id
        self.seen["dir"] = recorder.dir
        self.seen["clock"] = recorder.clock
        if self.fail is not None:
            recorder.startup_failed("reward", self.fail)
            raise self.fail
        recorder.write_summary({"hits": 1})
        return ExperimentResult(metrics={"hits": 1})


class Monitor:
    """Records the startup steps; ``refuse`` names a wait that aborts."""

    stop_requested = False

    def __init__(self, refuse: str | None = None) -> None:
        self.run_id = str(uuid4())
        self.started_with = None
        self.refuse = refuse
        self.steps: list[str] = []

    def session_locked(self, session_id, data_dir) -> None:
        self.started_with = (session_id, data_dir)
        self.steps.append("locked")

    def wait_step(self, step: str) -> bool:
        self.steps.append(f"wait:{step}")
        return step != self.refuse

    def streams_opened(self, publisher):
        self.steps.append("streams")
        return True

    def update(self, **fields): ...
    def complete(self, row=None, **fields): ...
    def seal(self, outcome, error=None): ...
    def stream_failed(self, error): ...
    def lsl_snapshot(self): ...
    def enter(self): return True
    def add_trial(self, row, **fields): ...
    def set_blocks(self, blocks): ...
    def close(self): ...


@pytest.mark.parametrize("cls", [NullMonitor, SessionView, Monitor], ids=lambda cls: cls.__name__)
def test_monitors_accept_the_state_published_with_a_trial(cls) -> None:
    """``SessionMonitor`` is a Protocol and no type checker runs: check the
    signatures here, or a monitor whose ``add_trial`` takes only ``row`` fails
    with ``TypeError`` at the end of the first Web Grid trial."""
    inspect.signature(cls.add_trial).bind(
        object(),
        {"trial": 1},
        state={"phase": "iti", "dwell_progress": 0.0, "target": None},
        progress={"block": 1, "trials_done": 1, "block_elapsed": 1.0},
    )


@pytest.fixture(autouse=True)
def quiet_session(monkeypatch: pytest.MonkeyPatch) -> None:
    # The real session log uses an enqueued sink the sandbox cannot create.
    monkeypatch.setattr(
        session_module, "add_session_log",
        lambda directory: logger.add(lambda message: None, level="DEBUG", enqueue=False),
    )
    monkeypatch.setattr(session_module, "collect_code_version", lambda: dict(CLEAN))


def resolved_for(paradigm, tmp_path: Path, **values):
    layer = Layer("cli", {"output_dir": str(tmp_path), "session": "S1", **values}, "test")
    return resolve(paradigm, build_device_families(), [layer])


def run_session(resolved, monitor=None, *, publish_lsl=True):
    families = build_device_families()
    if monitor is not None:
        return start_session(resolved, monitor, families=families, publish_lsl=publish_lsl)
    station = Station(base=resolved, families=families)
    try:
        station.start({}, manual=False)
        return RunLoop(
            station.controller,
            lambda resolved, view: start_session(
                resolved, view, families=families, publish_lsl=publish_lsl,
            ),
        ).run_once()
    finally:
        station.close()


def test_snapshot_is_written_before_the_paradigm_runs(tmp_path: Path) -> None:
    paradigm = RecordingParadigm()
    monitor = Monitor()
    summary = run_session(resolved_for(paradigm, tmp_path, rows=5), monitor)
    assert summary.metrics == {"hits": 1}
    assert paradigm.seen["snapshot_exists"] is True
    assert monitor.started_with is not None
    # The stimulus clock is in place before the panel or the paradigm writes events.
    assert paradigm.seen["clock"] is session_module.stimulus_clock()
    directory = paradigm.seen["dir"]
    document = load_session_config(directory / "session-config.toml")
    assert document["session"]["id"] == "S1"
    assert document["session"]["kind"] == "session"
    assert document["session"]["code"]["commit"] == "abc1234"
    assert document["config"]["rows"] == 5
    assert "dashboard" not in document["config"]
    assert "sources" not in document
    assert not (directory / "config.json").exists()
    summary_file = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
    assert summary_file["config_file"] == "session-config.toml"
    assert summary_file["config_sha256"] == read_session_config(
        directory / "session-config.toml"
    ).sha256
    assert (directory / "code_version.json").exists()


def test_session_id_follows_the_directory_suffix(tmp_path: Path) -> None:
    first = RecordingParadigm()
    run_session(resolved_for(first, tmp_path), Monitor())
    second = RecordingParadigm()
    run_session(resolved_for(second, tmp_path), Monitor())
    assert second.seen["dir"].name == "ses-S1-2"
    assert second.seen["session_id"] == "S1-2"
    document = load_session_config(second.seen["dir"] / "session-config.toml")
    assert document["session"]["id"] == "S1-2"


def test_dirty_worktree_is_refused_before_any_directory_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        session_module, "collect_code_version", lambda: {**CLEAN, "dirty": True}
    )
    paradigm = RecordingParadigm()
    with pytest.raises(RuntimeError, match="require_clean_git"):
        run_session(resolved_for(paradigm, tmp_path, require_clean_git=True))
    assert not any(tmp_path.iterdir())


def test_a_failed_start_keeps_the_snapshot_and_the_stage(tmp_path: Path) -> None:
    paradigm = RecordingParadigm(fail=OSError("COM9 busy"))
    with pytest.raises(OSError):
        run_session(resolved_for(paradigm, tmp_path))
    directory = paradigm.seen["dir"]
    assert (directory / "session-config.toml").exists()
    with (directory / "events.csv").open(encoding="utf-8-sig", newline="") as handle:
        events = list(csv.DictReader(handle))
    assert events[-1]["event"] == "startup_failed"
    assert json.loads(events[-1]["detail"])["stage"] == "reward"


def test_allocation_is_deterministic(tmp_path: Path) -> None:
    config = resolved_for(RecordingParadigm(), tmp_path).config
    assert allocate_session(config) == ("S1", tmp_path / config.subject / "ses-S1")


def _events(directory: Path) -> list[dict[str, str]]:
    with (directory / "events.csv").open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def test_the_three_steps_run_in_order_and_are_recorded(tmp_path: Path) -> None:
    paradigm = RecordingParadigm()
    monitor = Monitor()
    run_session(resolved_for(paradigm, tmp_path), monitor)
    assert monitor.steps == ["locked", "wait:streams", "streams", "wait:paradigm", "run"]
    events = _events(paradigm.seen["dir"])
    names = [row["event"] for row in events]
    assert names[:3] == ["session_locked", "streams_opened", "paradigm_entered"]
    detail = json.loads(events[1]["detail"])
    assert detail == {"state": None}


@pytest.mark.parametrize("step", ["streams", "paradigm"])
def test_an_abort_at_a_wait_closes_the_session_without_running(
    tmp_path: Path, step: str
) -> None:
    paradigm = RecordingParadigm()
    monitor = Monitor(refuse=step)
    summary = run_session(resolved_for(paradigm, tmp_path), monitor)
    assert summary.aborted is True
    assert "run" not in monitor.steps
    assert ("streams" in monitor.steps) is (step == "paradigm")
    directory = tmp_path / "sub-01" / "ses-S1"
    assert (directory / "session-config.toml").exists()
    results = json.loads((directory / "summary.json").read_text(encoding="utf-8"))["results"]
    assert results["aborted_before"] == step
    names = [row["event"] for row in _events(directory)]
    assert names[0] == "session_locked"
    assert names[-1] == "aborted_before_paradigm"


def test_without_a_monitor_the_steps_pass_at_once(tmp_path: Path) -> None:
    paradigm = RecordingParadigm()
    assert run_session(resolved_for(paradigm, tmp_path)).metrics == {"hits": 1}
    names = [row["event"] for row in _events(paradigm.seen["dir"])]
    assert names[:3] == ["session_locked", "streams_opened", "paradigm_entered"]


def test_a_failed_lock_closes_the_recorder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When the stimulus clock cannot load, the CSV files opened so far are closed."""
    from bci_mi_paradigm.recording.recorder import SessionRecorder

    opened: list[SessionRecorder] = []
    original = SessionRecorder.__init__

    def tracking_init(self, *args, **kwargs) -> None:
        original(self, *args, **kwargs)
        opened.append(self)

    def broken_clock():
        raise ImportError("no psychopy")

    monkeypatch.setattr(SessionRecorder, "__init__", tracking_init)
    monkeypatch.setattr(session_module, "stimulus_clock", broken_clock)
    with pytest.raises(ImportError, match="no psychopy"):
        run_session(resolved_for(RecordingParadigm(), tmp_path), Monitor())
    assert len(opened) == 1
    recorder = opened[0]
    assert recorder._closed is True
    assert recorder._events_file.closed and recorder._trials_file.closed
    # Nothing holds the folder any more: it can be removed right away.
    for path in recorder.dir.iterdir():
        path.unlink()
    recorder.dir.rmdir()


class BrokenStreamMonitor(Monitor):
    def stream_failed(self, error):
        self.steps.append("failed")


class BrokenPublisher:
    def __init__(self, *args, **kwargs): ...
    def close(self): ...
    def join(self, timeout=None): return True
    def start(self):
        raise RuntimeError("LSL 状态流创建失败（OSError: no network interface）")


def test_a_state_stream_that_cannot_be_created_fails_the_run(tmp_path: Path, monkeypatch) -> None:
    """Fast fail: the paradigm never opens, and events.csv says which step failed."""
    paradigm = RecordingParadigm()
    monitor = BrokenStreamMonitor()
    monkeypatch.setattr("bci_mi_paradigm.recording.lsl_state.LslStatePublisher", BrokenPublisher)
    with pytest.raises(RuntimeError, match="LSL 状态流创建失败"):
        run_session(resolved_for(paradigm, tmp_path, lsl_state=True), monitor)
    assert monitor.steps == ["locked", "wait:streams", "failed"]
    assert paradigm.seen == {}  # the paradigm did not run
    directory = next((tmp_path / "sub-01").iterdir())
    events = _events(directory)
    assert [row["event"] for row in events][-1] == "startup_failed"
    detail = json.loads(events[-1]["detail"])
    assert detail["stage"] == "lsl_state" and "no network interface" in detail["error"]
    assert "streams_opened" not in [row["event"] for row in events]


def _warnings_while(action) -> list[str]:
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="WARNING")
    try:
        action()
    finally:
        logger.remove(sink)
    return lines


def test_a_run_without_the_panel_warns_that_no_state_stream_is_published(tmp_path: Path) -> None:
    """--no-dashboard: lsl_state is set, but only the panel publishes the stream."""
    resolved = resolved_for(RecordingParadigm(), tmp_path, lsl_state=True)
    lines = _warnings_while(lambda: run_session(resolved, publish_lsl=False))
    assert any("no LSL state stream is published" in line for line in lines)


def test_no_warning_when_the_panel_opened_the_state_stream(tmp_path: Path) -> None:
    resolved = resolved_for(RecordingParadigm(), tmp_path, lsl_state=True)
    lines = _warnings_while(lambda: run_session(resolved, Monitor()))  # opens "StateX"
    assert not any("no LSL state stream is published" in line for line in lines)
