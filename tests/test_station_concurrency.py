"""Regressions for the station's coordination and SSE transport."""

import json
import threading

import pytest

from bci_mi_paradigm.panel import SessionView

from conftest import begin_run, make_station


def test_claim_is_busy_before_the_run_loop_can_proceed(monkeypatch):
    station = make_station()
    claimed, release = threading.Event(), threading.Event()
    original = type(station.paradigm).describe

    def describe(paradigm, config):
        claimed.set()
        assert release.wait(5)
        return original(paradigm, config)

    monkeypatch.setattr(type(station.paradigm), "describe", describe)
    station.start({})
    worker = threading.Thread(target=station._next_request)
    worker.start()
    try:
        assert claimed.wait(5)
        with pytest.raises(RuntimeError):
            station.start({})
        with pytest.raises(RuntimeError):
            station.reward_self_test({})
        assert station._run_counter == 1
    finally:
        release.set()
        worker.join(5)
        station.close()


def test_reward_self_test_reserves_the_station(monkeypatch):
    station = make_station()
    testing, release = threading.Event(), threading.Event()

    def test_reward(resolved):
        testing.set()
        assert release.wait(5)

    monkeypatch.setattr(station, "_test_reward", test_reward)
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

    monkeypatch.setattr("bci_mi_paradigm.panel.state.serial_ports", serial_ports)
    query = threading.Thread(target=station.config_payload)
    query.start()
    try:
        assert enumerating.wait(5)
        view = SessionView(station, begin_run(station))
        view.cursor(12, 34)
        assert station.snapshot()["state"]["cursor"] == (12, 34)
        assert station.request_stop()
        assert view.stop_requested
    finally:
        release.set()
        query.join(5)
        station.close()


def test_sse_resets_the_trial_offset_when_the_run_changes(monkeypatch):
    station = make_station()
    received = []
    monkeypatch.setattr(station, "PUSH_INTERVAL", 0)
    run_id = begin_run(station)
    view = SessionView(station, run_id)
    view.add_trial({"trial": 1})
    view.add_trial({"trial": 2})
    station.log("first")

    def write(message):
        frame = json.loads(message.removeprefix(b"data: "))
        received.append(frame)
        if len(received) == 1:
            station._end_run(run_id, "finished")
            next_view = SessionView(station, begin_run(station))
            next_view.add_trial({"trial": 1, "score": 8})
            station.log("second")
        else:
            station.close()

    try:
        station.stream(write)
        assert [frame["trial_offset"] for frame in received] == [0, 0]
        assert received[1]["trials"] == [{"trial": 1, "score": 8}]
        assert received[1]["logs"] == ["second"]
        assert received[1]["reset"] is False
    finally:
        station.close()
