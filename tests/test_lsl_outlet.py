"""Closing the LSL state outlet: explicitly, and without losing the final sample."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from typing import Any

import pytest

import bci_mi_paradigm.recording.lsl as lsl
from bci_mi_paradigm.recording.lsl_state import LslStatePublisher
from bci_mi_paradigm.recording.lsl import LslStateOutlet, pylsl


def _name(tag: str) -> str:
    return f"BcimiOutletTest-{tag}-{time.time_ns()}"


# ---------------------------------------------------------------------------
# close first, then delete
# ---------------------------------------------------------------------------
def test_close_destroys_the_outlet_at_once_and_disarms_pylsl() -> None:
    name = _name("close")
    outlet = LslStateOutlet(name, source_id=name)
    assert pylsl.resolve_byprop("name", name, timeout=5)
    inner = outlet._outlet
    outlet.close()
    assert not inner.obj  # destroyed by close(); pylsl's __del__ now destroys nothing
    del inner  # must not destroy it a second time
    assert pylsl.resolve_byprop("name", name, timeout=1) == []
    outlet.close()  # a second close does nothing
    assert outlet.consumers() == 0


def test_close_still_works_without_the_liblsl_entry_point(monkeypatch) -> None:
    """Another pylsl version: dropping the last reference destroys the outlet."""
    monkeypatch.setattr(lsl, "_LIB", None)
    name = _name("fallback")
    outlet = LslStateOutlet(name, source_id=name)
    assert pylsl.resolve_byprop("name", name, timeout=5)
    outlet.close()
    assert outlet._outlet is None
    assert pylsl.resolve_byprop("name", name, timeout=1) == []


# ---------------------------------------------------------------------------
# the final sample reaches a connected inlet
# ---------------------------------------------------------------------------
def _receive_until_closed(inlet: Any) -> list[dict]:
    received: list[dict] = []
    while True:
        try:
            sample, _ = inlet.pull_sample(timeout=1.0)
        except pylsl.LostError:
            return received
        if sample is None:
            return received
        received.append(json.loads(sample[0]))


@pytest.mark.parametrize("trial", range(5))
def test_a_connected_inlet_receives_the_final_sample(trial: int) -> None:
    # Without the linger this lost the final sample about 4 times in 10.
    name = _name(f"final{trial}")
    publisher = LslStatePublisher(
        lambda: {"final": False}, name, 50.0, source_id=name
    )
    publisher.start()
    try:
        inlet = pylsl.StreamInlet(pylsl.resolve_byprop("name", name, timeout=5)[0])
        inlet.open_stream(timeout=5)
        first, _ = inlet.pull_sample(timeout=5)
        assert first is not None
        deadline = time.monotonic() + 5  # liblsl reports the inlet a little later
        while not publisher.consumers and time.monotonic() < deadline:
            time.sleep(0.02)
        publisher.close({"final": True})
        received = _receive_until_closed(inlet)
    finally:
        publisher.close()
        assert publisher.join(timeout=5)
    assert received and received[-1] == {"final": True}


# ---------------------------------------------------------------------------
# the linger is only for a connected inlet, and only on the publisher thread
# ---------------------------------------------------------------------------
class _TimedOutlet:
    def __init__(self, consumers: int) -> None:
        self._consumers = consumers
        self.sent = 0
        self.final_at: float | None = None
        self.closed_at: float | None = None

    def push(self, payload) -> None:
        self.sent += 1
        if payload.get("final"):
            self.final_at = time.monotonic()

    def consumers(self) -> int:
        return self._consumers

    def close(self) -> None:
        self.closed_at = time.monotonic()


@pytest.mark.parametrize(("consumers", "lingers"), [(1, True), (0, False)])
def test_the_outlet_lingers_after_the_final_sample_only_for_an_inlet(
    consumers: int, lingers: bool
) -> None:
    outlet = _TimedOutlet(consumers)
    publisher = LslStatePublisher(
        lambda: None,
        "T",
        50.0,
        outlet_factory=lambda *args, **kwargs: outlet,
        final_linger=0.3,
    )
    publisher.start()
    started = time.monotonic()
    publisher.close({"final": True})
    assert time.monotonic() - started < 0.05  # the caller never waits for it
    assert publisher.join(timeout=3)
    gap = outlet.closed_at - outlet.final_at
    # Windows timers are coarse: a 0.3 s sleep can measure a few ms short.
    assert (gap >= 0.25) if lingers else (gap < 0.1)


def test_ctrl_c_while_start_waits_leaves_no_outlet_publishing() -> None:
    """Ctrl+C at step 2: start() is interrupted while the thread creates the outlet."""
    outlet = _TimedOutlet(consumers=1)
    created = []

    def slow(*args: Any, **kwargs: Any) -> _TimedOutlet:
        time.sleep(0.2)  # still being created when Ctrl+C arrives
        created.append(outlet)
        return outlet

    publisher = LslStatePublisher(lambda: {"final": False}, "T", 50.0, outlet_factory=slow)

    def interrupted(timeout=None) -> bool:
        raise KeyboardInterrupt

    publisher._opened.wait = interrupted  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        publisher.start()
    assert publisher.join(timeout=3)  # the thread closed it on its own
    assert created and outlet.closed_at is not None
    assert outlet.sent == 0  # never published


# ---------------------------------------------------------------------------
# liblsl's log settings are in place before pylsl loads, on every path
# ---------------------------------------------------------------------------
def _fresh_python(code: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Run ``code`` in a new interpreter without LSLAPICFG (unless given)."""
    clean = {key: value for key, value in os.environ.items() if key != "LSLAPICFG"}
    clean.update(env)
    return subprocess.run(
        [sys.executable, "-c", code], env=clean, capture_output=True, text=True, timeout=60
    )


def test_liblsl_stays_quiet_without_the_panel() -> None:
    """The import path of a --no-dashboard run with the LSL velocity input.

    It never imports recording.lsl (velocity_inputs may not), so the settings
    must come from the package root.
    """
    result = _fresh_python(
        "import os, sys\n"
        "import bci_mi_paradigm.app.cli, bci_mi_paradigm.velocity_inputs.lsl\n"
        "assert 'bci_mi_paradigm.recording.lsl' not in sys.modules\n"
        "print(os.environ['LSLAPICFG'])\n"
        "from pylsl import resolve_bypred\n"
        "resolve_bypred(\"name='NoSuchStream'\", 1, 0.5)\n"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().endswith("lsl_api.cfg")
    assert " INFO|" not in result.stderr  # without the settings liblsl prints netif lines


def test_an_lslapicfg_from_the_environment_is_kept() -> None:
    result = _fresh_python(
        "import os, bci_mi_paradigm\nprint(os.environ['LSLAPICFG'])\n",
        LSLAPICFG="C:/somewhere/else.cfg",
    )
    assert result.stdout.strip() == "C:/somewhere/else.cfg"


# ---------------------------------------------------------------------------
# nothing newer than the final sample is pushed before it
# ---------------------------------------------------------------------------
class _ListOutlet:
    def __init__(self) -> None:
        self.sent = 0
        self.pushed: list[dict] = []

    def push(self, payload) -> None:
        self.pushed.append(payload)
        self.sent += 1

    def consumers(self) -> int:
        return 0

    def close(self) -> None:
        pass


def test_a_sample_built_after_the_close_request_is_not_pushed() -> None:
    """The race at the end screen, made deterministic.

    The closing thread builds the final sample and asks to close while the
    publisher is building its own, later sample.  That later sample must not
    be pushed before the final one.
    """
    outlet = _ListOutlet()
    calls = 0
    publisher: LslStatePublisher | None = None

    def snapshot() -> dict:
        nonlocal calls
        calls += 1
        if calls == 3:
            assert publisher is not None
            publisher.close({"seq": "final", "final": True})  # built first...
            return {"seq": "built after the final", "final": False}  # ...this one later
        return {"seq": calls, "final": False}

    publisher = LslStatePublisher(
        snapshot, "T", 100.0, outlet_factory=lambda *args, **kwargs: outlet
    )
    publisher.start()
    assert publisher.join(timeout=3)
    assert [doc["seq"] for doc in outlet.pushed] == [1, 2, "final"]
    assert publisher.sent == 3

class RecordingOutlet:
    instances = []

    def __init__(self, name, metadata, **kwargs):
        self.sent = 0
        self.closed = False
        self.pushed = []
        self.threads = {threading.current_thread().name}
        type(self).instances.append(self)

    def push(self, sample):
        self.sent += 1
        self.pushed.append(sample)
        self.threads.add(threading.current_thread().name)

    def close(self):
        self.closed = True
        self.threads.add(threading.current_thread().name)

    def consumers(self):
        return 0


def _publisher(factory, **kwargs):
    return LslStatePublisher(lambda: {"phase": "ready"}, "T", 50.0, outlet_factory=factory, **kwargs)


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




# ---------------------------------------------------------------------------
# the page's log never waits for the Station lock
