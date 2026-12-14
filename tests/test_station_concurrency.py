"""Regressions for the station's coordination and SSE transport."""

import json
import threading

import pytest

from bci_mi_paradigm.app.run_state import SessionView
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
