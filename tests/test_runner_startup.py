"""Input handling around the start and end of a paradigm run."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bci_mi_paradigm.paradigms.center_out.runner import CenterOutApp
from bci_mi_paradigm.core.monitor import NullMonitor
from bci_mi_paradigm.recording.coordinator import SessionCoordinator
from conftest import make_config
from bci_mi_paradigm.paradigms.web_grid import runner
from bci_mi_paradigm.paradigms.web_grid.config import WebGridConfig
from bci_mi_paradigm.paradigms.web_grid.geometry import Layout
from bci_mi_paradigm.velocity_inputs import DeviceContext, MouseVelocitySource, VelocitySourceLost
from bci_mi_paradigm.velocity_inputs.router import InputReader


@pytest.mark.parametrize("app_class", [runner.WebGridApp, CenterOutApp])
def test_end_screen_waits_for_a_new_press(app_class) -> None:
    app = object.__new__(app_class)
    app.cfg = WebGridConfig(auto_exit=False)
    app._done_at = 10.0
    layout = Layout.create(1280, 800, 2, 2)
    device = Mock()
    device.getPos.return_value = (0, 0)
    device.getPressed.return_value = (True, False, False)
    source = MouseVelocitySource(context=DeviceContext(layout=layout), device=device)
    app.input = InputReader(None, layout, app.cfg, source=source)
    try:
        assert app.input.read(10.0, None)[2]  # The last trial consumed this press.
        assert not app._exit_requested(10.1, [])
        assert not app._exit_requested(13.0, [])

        device.getPressed.return_value = (False, False, False)
        assert not app._exit_requested(13.1, [])

        device.getPressed.return_value = (True, False, False)
        assert app._exit_requested(13.2, [])
    finally:
        app.input.close()


@pytest.mark.parametrize("app_class", [runner.WebGridApp, CenterOutApp])
def test_input_loss_is_recorded_and_aborts_the_session(app_class) -> None:
    app = object.__new__(app_class)
    error = VelocitySourceLost("lsl", 1.5, "stale", "no fresh samples")
    app._loop = Mock(side_effect=error)
    app.rec = Mock(finalized=False)
    app.session = SessionCoordinator(make_config(reward="off"), app.rec, NullMonitor())
    app.block = 2
    app.engine = SimpleNamespace(target=SimpleNamespace(index=4))
    app._finalize = Mock()
    app._cleanup = Mock()

    with pytest.raises(VelocitySourceLost) as raised:
        app.run()

    assert raised.value is error
    fault = app.session.errors.handler.stop_cause
    assert (fault.source, fault.code, fault.block, fault.trial) == ("input", "sample_timeout", 2, 4)
    app.rec.record_error.assert_called_once_with(fault)
    app.session.close()
    app.rec.input_failed.assert_called_once_with(
        1.5, source="lsl", reason="stale", error="no fresh samples"
    )
    app._finalize.assert_called_once_with(1.5, status="failed", failure=error)
    app._cleanup.assert_called_once_with()


def make_startup(monkeypatch, *, ready_after=1, countdown=0.3):
    clock = SimpleNamespace(now=0.0, flips=0)
    rendered = []
    started = []

    class Mouse:
        pos = (-622.0, -200.0)  # WebUI start button from the reported session
        attempts = 0

        def setPos(self, position):
            self.attempts += 1
            if clock.flips < ready_after:
                raise OSError("window is not ready")
            self.pos = position

        def getPos(self):
            return self.pos

        def getPressed(self):
            return [False, False, False]

    def flip():
        clock.flips += 1
        clock.now += 0.1
        return clock.now

    app = object.__new__(runner.WebGridApp)
    app.cfg = WebGridConfig(countdown_seconds=countdown)
    app.session = Mock()
    layout = Layout.create(1440, 900, 12, 12)
    device = Mouse()
    source = MouseVelocitySource(context=DeviceContext(layout=layout), device=device)
    app.input = InputReader(None, layout, app.cfg, source=source)
    app.win = SimpleNamespace(flip=flip)
    app.renderer = SimpleNamespace(
        draw_countdown=lambda now, pos: rendered.append((clock.flips, pos)),
    )
    app.reporter = Mock()
    app.monitor = Mock(stop_requested=False)
    app.block = 1
    app._cursor_centered = False
    app._centering_started = 0.0
    app._exit = False
    app.countdown_start = 0.0
    app._publish_panel = lambda *args: None

    def begin_run(now):
        started.append((now, app.input.cursor_px))
        app.state = "run"

    app._begin_run = begin_run
    app._run_frame = lambda now: setattr(app, "_exit", True)
    monkeypatch.setattr(runner.core, "getTime", lambda: clock.now)
    monkeypatch.setattr(runner.event, "getKeys", lambda: [])
    app._begin_countdown(clock.now)
    return app, device, clock, rendered, started


@pytest.mark.parametrize("countdown", [0.0, 0.3])
@pytest.mark.parametrize("ready_after", [1, 3])
def test_startup_shows_centre_and_retries_before_starting_task(
    monkeypatch, countdown, ready_after
):
    app, device, clock, rendered, started = make_startup(
        monkeypatch, ready_after=ready_after, countdown=countdown
    )
    assert device.attempts == 0  # constructor must not warp an unshown window
    app._loop()
    assert rendered and all(pos == (0.0, 0.0) for _, pos in rendered)
    assert device.pos == (0.0, 0.0)
    assert device.attempts == ready_after
    assert app._cursor_centered is True
    assert app.countdown_start == pytest.approx(ready_after * 0.1)
    assert started[0][0] >= app.countdown_start + countdown
    assert started[0][1] == (0.0, 0.0)
    app.reporter.countdown_start.assert_called_once_with(app.countdown_start)


@pytest.mark.parametrize("countdown", [0.0, 0.3])
def test_every_block_starts_with_the_cursor_recentred(monkeypatch, countdown):
    app, device, clock, rendered, started = make_startup(
        monkeypatch, countdown=countdown
    )
    app._loop()
    attempts = device.attempts
    assert started[-1][1] == (0.0, 0.0)

    # The participant ends block 1 away from the centre.
    device.pos = (200.0, 150.0)
    app.input.poll_cursor(clock.now)
    assert app.input.cursor_px == (200.0, 150.0)

    app.block = 2
    app._exit = False
    app._begin_countdown(clock.now)
    assert app.state == "countdown" and app._cursor_centered is False
    rendered.clear()
    app._loop()
    # The pointer is warped again and block 2 starts from the centre.
    assert device.attempts == attempts + 1
    assert device.pos == (0.0, 0.0)
    assert rendered and rendered[0][1] == (0.0, 0.0)
    assert len(started) == 2 and started[-1][1] == (0.0, 0.0)
    assert app.reporter.countdown_start.call_count == 2


def test_the_cursor_does_not_move_before_the_block_starts(monkeypatch):
    app, device, clock, rendered, started = make_startup(monkeypatch, countdown=0.5)
    flip = app.win.flip

    def flip_and_move():
        # The participant pushes the mouse away on every countdown frame.
        device.pos = (150.0, -80.0)
        return flip()

    app.win = SimpleNamespace(flip=flip_and_move)
    app._loop()
    countdown_frames = [pos for _, pos in rendered]
    assert len(countdown_frames) >= 5
    assert all(pos == (0.0, 0.0) for pos in countdown_frames)
    samples = app.session.cursor.call_args_list
    assert samples and all(call.args[1] == (0.0, 0.0) for call in samples)
    # Block 1 starts from the centre, not where the pointer was pushed.
    assert started[0][1] == (0.0, 0.0)
    assert device.attempts > 1  # the pointer was warped back while held


def test_next_block_recentres_a_velocity_cursor(monkeypatch):
    app, device, clock, rendered, started = make_startup(monkeypatch, countdown=0.0)
    app._loop()
    # A velocity source (joystick, LSL, demo) has no pointer to warp: the
    # integrator alone is reset to the centre.
    app.input.source = SimpleNamespace(read=lambda now: None)
    app.input.integrator.set_position_px(-300.0, 120.0)
    app.block = 2
    app._exit = False
    app._begin_countdown(clock.now)
    app._loop()
    assert started[-1][1] == (0.0, 0.0)


def test_a_later_block_that_cannot_recentre_does_not_start(monkeypatch):
    app, device, clock, rendered, started = make_startup(monkeypatch, countdown=0.0)
    app._loop()
    device.pos = (200.0, 150.0)

    def refuse(position):
        raise OSError("pointer locked")

    device.setPos = refuse
    app.block = 2
    app._exit = False
    app._begin_countdown(clock.now)
    with pytest.raises(RuntimeError, match="centre"):
        app._loop()
    assert len(started) == 1


def test_startup_failure_cannot_silently_begin_trials(monkeypatch):
    app, device, clock, rendered, started = make_startup(
        monkeypatch, ready_after=10_000, countdown=0.0
    )
    with pytest.raises(RuntimeError, match="centre"):
        app._loop()
    assert started == []
    assert clock.now < 11.0
    app.reporter.countdown_start.assert_not_called()


def test_escape_still_works_while_waiting_for_center(monkeypatch):
    app, device, clock, rendered, started = make_startup(monkeypatch, ready_after=10_000)
    monkeypatch.setattr(runner.event, "getKeys", lambda: ["escape"] if clock.flips else [])
    app._handle_stop = Mock()
    app._loop()
    app._handle_stop.assert_called_once()
    assert started == []


def test_start_page_is_always_shown_before_countdown(monkeypatch):
    app = object.__new__(runner.WebGridApp)
    app.session = Mock()
    app.cfg = SimpleNamespace()
    app.state = "intro"
    app.monitor = SimpleNamespace(stop_requested=False)
    app._publish_panel = lambda *args: None
    app._last_frame = 0.0
    app._exit = False

    calls: list[str] = []

    class Renderer:
        def draw_intro(self):
            calls.append("draw_intro")

    class Input:
        cursor_px = (0.0, 0.0)

        def __init__(self):
            self.calls = 0

        def start_requested(self, now, keys):
            self.calls += 1
            return self.calls > 1

    app.renderer = Renderer()
    app.input = Input()
    app.win = SimpleNamespace(flip=lambda: 0.0)
    app._begin_countdown = lambda now: setattr(app, "_exit", True)
    monkeypatch.setattr(runner.event, "getKeys", lambda: [])
    monkeypatch.setattr(runner.core, "getTime", lambda: 0.0)

    app._loop()

    assert calls == ["draw_intro"]
