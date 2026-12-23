"""The run lifecycle: a sealed outcome moves the run to ``finishing`` and stays fixed."""

from __future__ import annotations

from typing import Any, Mapping

import pytest

from bci_mi_paradigm.app.run_loop import RunLoop
from bci_mi_paradigm.core.monitor import PARADIGM, STREAMS

from conftest import begin_run, current_view, finish_run, make_station, queue_run


class FakeStateStream:
    sent = 0
    consumers = 0
    error = None

    def __init__(self) -> None:
        self.finals: list[Mapping[str, Any] | None] = []

    def close(self, final: Mapping[str, Any] | None = None) -> None:
        self.finals.append(final)


def enter_with_stream(station):
    run_id = begin_run(station, source="cli")
    view = current_view(station)
    stream = FakeStateStream()
    assert view.wait_step(STREAMS)
    assert view.streams_opened(stream)
    assert view.wait_step(PARADIGM)
    assert view.enter()
    return run_id, view, stream


@pytest.mark.parametrize("outcome", ["finished", "aborted", "failed", "stopped"])
def test_complete_seals_the_run_into_finishing(outcome):
    station = make_station()
    try:
        run_id, view, stream = enter_with_stream(station)
        assert view.lsl_snapshot() is not None
        view.add_trial({"score": 1})
        assert station.snapshot()["outcome"] is None

        view.complete(state={"phase": "done"}, status=outcome)
        snapshot = station.snapshot()
        assert snapshot["status"] == "finishing"
        assert snapshot["outcome"] == outcome
        assert not snapshot["lsl"]["live"] and snapshot["lsl"]["running"]
        assert [final["status"] for final in stream.finals] == [outcome]
        assert view.lsl_snapshot() is None

        # A sealed run accepts no more writes and cannot be sealed again.
        version = snapshot["version"]
        view.update(state={"phase": "late"})
        view.add_trial({"score": 9})
        view.set_blocks([{"block": 1}])
        view.complete()
        view.seal("failed", "late")
        snapshot = station.snapshot()
        assert snapshot["version"] == version
        assert snapshot["outcome"] == outcome and snapshot["error"] is None
        assert snapshot["state"]["phase"] == "done" and len(snapshot["trials"]) == 1
        assert len(stream.finals) == 1

        finish_run(station, run_id, "finished")
        snapshot = station.snapshot()
        assert snapshot["status"] == "idle"
        assert snapshot["outcome"] == snapshot["runs"][0]["status"] == outcome
    finally:
        station.close()


def test_stop_while_writing_the_summary_does_not_change_the_reserved_outcome():
    station = make_station()
    try:
        run_id, view, stream = enter_with_stream(station)
        assert view.resolve_outcome("finished") == "finished"
        assert station.stop(run_id) and view.stop_requested
        view.complete(status="finished")
        finish_run(station, run_id, "finished")
        assert station.snapshot()["runs"][0]["status"] == "finished"
        assert [final["status"] for final in stream.finals] == ["finished"]
    finally:
        station.close()


def test_stop_on_the_end_screen_keeps_the_run_finishing():
    station = make_station()
    try:
        run_id, view, stream = enter_with_stream(station)
        view.complete(state={"phase": "done"})
        version = station.snapshot()["version"]

        assert station.stop(run_id)
        assert view.stop_requested
        snapshot = station.snapshot()
        assert snapshot["status"] == "finishing"  # not "stopping": nothing is left to abort
        assert snapshot["version"] > version
        assert station.stop(run_id)  # repeating it is harmless
        assert station.snapshot()["status"] == "finishing"

        finish_run(station, run_id, "finished")
        snapshot = station.snapshot()
        assert snapshot["outcome"] == snapshot["runs"][0]["status"] == "finished"
        assert [final["status"] for final in stream.finals] == ["finished"]
    finally:
        station.close()


def test_a_stop_before_the_seal_aborts_and_then_finishes():
    station = make_station()
    try:
        run_id, view, stream = enter_with_stream(station)
        assert station.stop(run_id)
        assert station.snapshot()["status"] == "stopping"
        assert station.snapshot()["outcome"] is None

        # The runner reacts to the stop: its completion is recorded as an abort.
        view.complete(state={"phase": "done"})
        snapshot = station.snapshot()
        assert snapshot["status"] == "finishing"
        assert snapshot["outcome"] == "aborted"
        assert [final["status"] for final in stream.finals] == ["aborted"]

        finish_run(station, run_id, "finished")
        assert station.snapshot()["runs"][0]["status"] == "aborted"
    finally:
        station.close()


def test_a_startup_failure_seals_the_run_and_closes_the_gate():
    station = make_station()
    try:
        run_id = begin_run(station, source="cli")
        view = current_view(station)
        view.seal("failed", "RuntimeError: boom")
        snapshot = station.snapshot()
        assert snapshot["status"] == "finishing"
        assert snapshot["outcome"] == "failed" and snapshot["error"] == "RuntimeError: boom"

        assert not view.wait_step(STREAMS)
        assert not view.streams_opened(FakeStateStream())
        assert not view.enter()
        with pytest.raises(RuntimeError):
            station.advance(run_id, STREAMS)

        finish_run(station, run_id, "failed", error="RuntimeError: boom")
        snapshot = station.snapshot()
        assert snapshot["status"] == "idle"
        assert snapshot["runs"][0]["status"] == "failed"
        assert snapshot["runs"][0]["error"] == snapshot["error"] == "RuntimeError: boom"  # not twice
    finally:
        station.close()


def test_a_cleanup_error_after_the_seal_keeps_the_outcome_and_records_the_error():
    station = make_station()
    stream = FakeStateStream()

    def run(resolved, view):
        assert view.wait_step(STREAMS) and view.streams_opened(stream)
        assert view.wait_step(PARADIGM) and view.enter()
        view.complete(state={"phase": "done"})
        raise OSError("reward port closed")  # e.g. while draining the reward device

    try:
        run_id = queue_run(station, source="cli")
        with pytest.raises(OSError):
            RunLoop(station.controller, run).run_once()
        snapshot = station.snapshot()
        assert snapshot["status"] == "idle"
        assert snapshot["outcome"] == "finished"
        assert snapshot["error"] == "OSError: reward port closed"
        record = snapshot["runs"][0]
        assert record["run_id"] == run_id
        assert record["status"] == "finished"
        assert record["error"] == "OSError: reward port closed"
        # History agrees with what LSL consumers were told.
        assert [final["status"] for final in stream.finals] == ["finished"]
    finally:
        station.close()


def test_closing_during_finishing_releases_the_end_screen_and_waits_for_finish():
    station = make_station()
    try:
        run_id, view, _ = enter_with_stream(station)
        view.complete(state={"phase": "done"})

        station.controller.close()
        assert view.stop_requested
        assert station.snapshot()["status"] == "finishing"
        assert not station.controller.wait_closed(0.05)

        finish_run(station, run_id, "finished")
        assert station.controller.wait_closed(1)
        assert station.snapshot()["runs"][0]["status"] == "finished"
    finally:
        station.close()


def test_diagnostics_reach_panel_and_history_without_changing_outcome():
    station = make_station()
    try:
        run_id, view, stream = enter_with_stream(station)
        view.complete(status="finished")
        view.report_errors({"total": 1, "latest": {"code": "session_end_failed"}})
        finish_run(station, run_id, "finished")
        view.report_errors({"total": 2})
        snapshot = station.snapshot()
        assert snapshot["metrics"]["errors"]["total"] == 1
        assert snapshot["runs"][-1]["metrics"]["errors"] == snapshot["metrics"]["errors"]
        assert snapshot["outcome"] == "finished" and len(stream.finals) == 1
    finally:
        station.close()


def test_manual_gate_checks_worker_errors_without_operator_confirmation():
    station = make_station()
    try:
        run_id = begin_run(station, source="panel")
        view = current_view(station)
        assert view.streams_opened(None)

        def failed():
            raise RuntimeError("worker stopped")

        with pytest.raises(RuntimeError, match="worker stopped"):
            view.wait_step(PARADIGM, checkpoint=failed)
        finish_run(station, run_id, "failed")
    finally:
        station.close()


def test_finishing_counts_as_busy():
    station = make_station()
    try:
        begin_run(station, source="cli")
        view = current_view(station)
        assert view.enter()
        view.complete()
        _, _, busy = station.controller.draft_state()
        assert busy
        with pytest.raises(RuntimeError):
            station.start({})
    finally:
        station.close()
