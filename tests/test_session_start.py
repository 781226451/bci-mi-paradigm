"""The shared session start: refuse, allocate, snapshot, then run."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from loguru import logger

from bci_mi_paradigm.app import session as session_module
from bci_mi_paradigm.app.families import build_device_families
from bci_mi_paradigm.app.session import allocate_session, start_session
from bci_mi_paradigm.core.config_io import load_session_config, read_session_config
from bci_mi_paradigm.core.config_resolve import Layer, resolve
from bci_mi_paradigm.paradigms.web_grid.paradigm import WebGridParadigm

CLEAN = {"branch": "dev", "commit": "abc1234", "commit_short": "abc1234",
         "dirty": False, "changes": [], "git": True}


class RecordingParadigm(WebGridParadigm):
    """The web-grid paradigm with a fake run: records what it saw."""

    def __init__(self, fail: Exception | None = None) -> None:
        self.seen: dict[str, object] = {}
        self.fail = fail

    def run(self, config, recorder, monitor=None):
        self.seen["snapshot_exists"] = (recorder.dir / "session-config.toml").exists()
        self.seen["session_id"] = recorder.session_id
        self.seen["dir"] = recorder.dir
        if self.fail is not None:
            recorder.startup_failed("reward", self.fail)
            raise self.fail
        recorder.write_summary({"hits": 1})
        return {"hits": 1}


class Monitor:
    stop_requested = False

    def __init__(self) -> None:
        self.started_with = None

    def session_started(self, recorder) -> None:
        self.started_with = recorder
        self.clock_at_start = recorder.clock

    def update(self, **fields): ...
    def cursor(self, *args, **kwargs): ...
    def add_trial(self, row): ...
    def set_blocks(self, blocks): ...
    def close(self): ...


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


def test_snapshot_is_written_before_the_paradigm_runs(tmp_path: Path) -> None:
    paradigm = RecordingParadigm()
    monitor = Monitor()
    summary = start_session(resolved_for(paradigm, tmp_path, rows=5), monitor)
    assert summary == {"hits": 1}
    assert paradigm.seen["snapshot_exists"] is True
    assert monitor.started_with is not None
    # The stimulus clock is in place before the panel or the paradigm writes events.
    assert monitor.clock_at_start is session_module.stimulus_clock()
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
    start_session(resolved_for(first, tmp_path), Monitor())
    second = RecordingParadigm()
    start_session(resolved_for(second, tmp_path), Monitor())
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
        start_session(resolved_for(paradigm, tmp_path, require_clean_git=True))
    assert not any(tmp_path.iterdir())


def test_a_failed_start_keeps_the_snapshot_and_the_stage(tmp_path: Path) -> None:
    paradigm = RecordingParadigm(fail=OSError("COM9 busy"))
    with pytest.raises(OSError):
        start_session(resolved_for(paradigm, tmp_path))
    directory = paradigm.seen["dir"]
    assert (directory / "session-config.toml").exists()
    with (directory / "events.csv").open(encoding="utf-8-sig", newline="") as handle:
        events = list(csv.DictReader(handle))
    assert events[-1]["event"] == "startup_failed"
    assert json.loads(events[-1]["detail"])["stage"] == "reward"


def test_allocation_is_deterministic(tmp_path: Path) -> None:
    config = resolved_for(RecordingParadigm(), tmp_path).config
    assert allocate_session(config) == ("S1", tmp_path / config.subject / "ses-S1")
