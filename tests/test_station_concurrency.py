"""Regressions for the station's coordination and SSE transport."""

import json
import threading

import pytest

from bci_mi_paradigm.app.run_state import SessionView
from bci_mi_paradigm.core.monitor import STREAMS
from bci_mi_paradigm.panel.log_buffer import LogBuffer
from bci_mi_paradigm.panel.sse import stream

from conftest import current_view, finish_run, begin_run, make_station


def test_claim_is_busy_before_the_run_loop_can_proceed():
    station = make_station()
    claimed, release = threading.Event(), threading.Event()
    def acquire():
        station.controller.acquire()
        claimed.set()
        assert release.wait(5)

    station.start({})
    worker = threading.Thread(target=acquire)
    worker.start()
    try:
        assert claimed.wait(5)
        with pytest.raises(RuntimeError):
            station.start({})
        with pytest.raises(RuntimeError):
            station.reward_self_test({})
        assert station.snapshot()["status"] == "starting"
    finally:
        release.set()
        worker.join(5)
        station.close()


def test_reward_self_test_reserves_the_station(monkeypatch):
    station = make_station()
    testing, release = threading.Event(), threading.Event()

    def test_reward(config, catalog):
        testing.set()
        assert release.wait(5)

    monkeypatch.setattr("bci_mi_paradigm.app.station.test_reward", test_reward)
    worker = threading.Thread(target=station.reward_self_test, args=({},))
    worker.start()
    try:
        assert testing.wait(5)
        with pytest.raises(RuntimeError):
            station.start({})
        with pytest.raises(RuntimeError):
            station.reward_self_test({})
        release.set()
        worker.join(5)
        station.start({})
    finally:
        release.set()
        worker.join(5)
        station.close()


def test_close_waits_for_reward_self_test_to_release_device(monkeypatch):
    station = make_station()
    testing, release = threading.Event(), threading.Event()

    def run_test(config, catalog):
        testing.set()
        assert release.wait(5)
        return {"ok": True}

    monkeypatch.setattr("bci_mi_paradigm.app.station.test_reward", run_test)
    worker = threading.Thread(target=station.reward_self_test, args=({},))
    worker.start()
    try:
        assert testing.wait(5)
        station.close()
        station.close()
        assert station.snapshot()["status"] == "testing"
        assert not station.controller.wait_closed(0)
        with pytest.raises(RuntimeError):
            station.start({})
        release.set()
        assert station.controller.wait_closed(5)
        assert station.snapshot()["status"] == "closed"
    finally:
        release.set()
        worker.join(5)
        station.close()


def test_slow_port_enumeration_does_not_hold_up_a_run(monkeypatch):
    station = make_station()
    enumerating, release = threading.Event(), threading.Event()

    def serial_ports():
        enumerating.set()
        assert release.wait(5)
        return []

    monkeypatch.setattr("bci_mi_paradigm.panel.schema.serial_ports", serial_ports)
    query = threading.Thread(target=station.config_payload)
    query.start()
    try:
        assert enumerating.wait(5)
        begin_run(station)
        view = current_view(station)
        view.enter()
        view.update(state={"cursor": (12, 34)})
        assert station.snapshot()["state"]["cursor"] == (12, 34)
        assert station.stop(view.run_id)
        assert view.stop_requested
    finally:
        release.set()
        query.join(5)
        station.close()


def test_sse_resets_the_trial_offset_when_the_run_changes(monkeypatch):
    station = make_station()
    received = []
    monkeypatch.setattr("bci_mi_paradigm.panel.sse.PUSH_INTERVAL", 0)
    logs = LogBuffer()
    closed = threading.Event()
    run_id = begin_run(station)
    view = current_view(station)
    view.enter()
    view.add_trial({"trial": 1})
    view.add_trial({"trial": 2})
    logs.append("first")

    def write(message):
        frame = json.loads(message.removeprefix(b"data: "))
        received.append(frame)
        if len(received) == 1:
            finish_run(station, run_id, "finished")
            begin_run(station)
            next_view = current_view(station)
            next_view.enter()
            next_view.add_trial({"trial": 1, "score": 8})
            logs.append("second")
        else:
            station.close()

    try:
        stream(station, logs, closed, write)
        assert [frame["trial_offset"] for frame in received] == [0, 0]
        assert received[1]["trials"] == [{"trial": 1, "score": 8}]
        assert received[1]["logs"][-1] == "second"
        assert "first" not in received[1]["logs"]
        assert received[1]["reset"] is False
    finally:
        station.close()
        logs.close()


def test_sse_encoding_recovers_without_losing_trials(monkeypatch):
    station = make_station()
    logs = LogBuffer()
    closed = threading.Event()
    frames = []
    monkeypatch.setattr("bci_mi_paradigm.panel.sse.PUSH_INTERVAL", 0)
    run_id = begin_run(station)
    view = current_view(station)
    view.enter()
    view.add_trial({"score": 0})
    view.update(state={"phase": "\ud800"})
    logs.append("starting")

    def write(message):
        frame = json.loads(message.removeprefix(b"data: "))
        frames.append(frame)
        if len(frames) == 1:
            view.update(state={"phase": "ready"})
            logs.append("recovered")
        else:
            closed.set()

    try:
        stream(station, logs, closed, write)
        error, recovered = frames
        assert error["sse_error"] and error["logs"][-1] == "starting"
        assert recovered["sse_error"] is None and recovered["reset"]
        assert recovered["run_id"] == run_id and recovered["trial_offset"] == 0
        assert recovered["trials"] == [{"score": 0}]
        assert recovered["logs"] == ["recovered"]
    finally:
        station.close()
        logs.close()


def test_pending_cancel_and_late_commands_are_bound_to_run_id():
    station = make_station()
    try:
        first = station.start({})["run_id"]
        assert station.snapshot()["status"] == "pending"
        assert station.stop(first)
        assert station.snapshot()["runs"][0]["status"] == "cancelled"
        assert not station.snapshot()["runs"][0]["data_dir"]
        second = station.start({})["run_id"]
        assert second != first
        with pytest.raises(RuntimeError):
            station.stop(first)
        with pytest.raises(RuntimeError):
            station.advance(first, "streams")
        assert station.snapshot()["run_id"] == second
        assert station.snapshot()["status"] == "pending"
    finally:
        station.close()


@pytest.mark.parametrize("paradigm", ["web_grid", "center_out"])
def test_stop_reaches_the_run_on_the_end_screen(paradigm):
    station = make_station(paradigm)
    try:
        run_id = station.start({}, manual=False)["run_id"]
        request, view = station.controller.acquire()
        assert not request.resolved.config.auto_exit
        assert view.enter()

        # The runner has reported completion and is still waiting on the end screen.
        view.complete(state={"phase": "done"})
        assert station.snapshot()["state"]["phase"] == "done"
        assert not view.stop_requested

        assert station.stop(run_id)
        assert view.stop_requested

        # Leaving the end screen keeps the outcome that was already sealed.
        finish_run(station, run_id, "finished")
        snapshot = station.snapshot()
        assert snapshot["status"] == "idle"
        assert snapshot["outcome"] == "finished"
        assert snapshot["runs"][0]["status"] == "finished"
        with pytest.raises(RuntimeError):
            station.stop(run_id)
    finally:
        station.close()


def test_late_producer_cannot_write_to_another_run():
    station = make_station()
    try:
        first = begin_run(station, source="cli")
        old = current_view(station)
        assert old.enter()
        old.complete({"score": 1})
        finish_run(station, first, "finished")
        second = begin_run(station, source="cli")
        current = current_view(station)
        assert current.enter()
        version = station.snapshot()["version"]
        old.update(state={"phase": "late"})
        old.add_trial({"score": 9})
        old.complete()
        finish_run(station, first, "failed")
        assert station.snapshot()["run_id"] == second
        assert station.snapshot()["version"] == version
        assert station.snapshot()["trials"] == []
        assert len(station.snapshot()["runs"]) == 1
    finally:
        station.close()


def test_confirmation_publishes_next_phase_before_the_waiter_resumes(monkeypatch):
    station = make_station()
    waiting, resume = threading.Event(), threading.Event()
    decision = []

    def pause_after_announcing(*args):
        waiting.set()
        assert resume.wait(5)

    monkeypatch.setattr("bci_mi_paradigm.app.run_controller.logger.info", pause_after_announcing)
    old_run_id = station.start({})["run_id"]
    station.stop(old_run_id)
    run_id = begin_run(station, station.resolve_edits({"values": {"lsl_state": True}}))
    view = current_view(station)
    worker = threading.Thread(target=lambda: decision.append(view.wait_step(STREAMS)))
    worker.start()
    try:
        assert waiting.wait(5)
        with pytest.raises(RuntimeError):
            station.advance(old_run_id, STREAMS)
        assert station.snapshot()["startup"]["await"] == STREAMS
        with pytest.raises(RuntimeError):
            station.advance(run_id, "paradigm")
        station.advance(run_id, STREAMS)
        snapshot = station.snapshot()
        assert snapshot["startup"]["await"] is None
        assert snapshot["startup"]["phase"] == "opening"
        assert snapshot["lsl"]["opening"]
        with pytest.raises(RuntimeError):
            station.advance(run_id, STREAMS)
        station.stop(run_id)
    finally:
        resume.set()
        worker.join(5)
        station.close()
    assert decision == [False]
