from __future__ import annotations

import pytest

from bci_mi_paradigm.paradigms.web_grid.config import WebGridConfig
from bci_mi_paradigm.paradigms.web_grid.geometry import Layout
from bci_mi_paradigm.paradigms.web_grid.session import SessionEngine
from bci_mi_paradigm.velocity_inputs import (
    ButtonPress,
    DeviceContext,
    InitialPositionProvider,
    LslVelocityOptions,
    LslVelocitySource,
    MouseVelocityOptions,
    MouseVelocitySource,
    SerialJoystickVelocityOptions,
    SerialJoystickVelocitySource,
    VelocityFrame,
    VelocitySample,
    VelocitySource,
    VelocitySourceLost,
    VelocitySourceUnavailable,
    available_velocity_sources,
    build_velocity_source,
    get_velocity_source_class,
    register_velocity_source,
)
from bci_mi_paradigm.velocity_inputs.router import InputReader


class FakeMouse:
    """Stand-in for ``psychopy.event.Mouse`` (no window needed)."""

    def __init__(self, pos: tuple[float, float] = (0.0, 0.0)) -> None:
        self.pos = pos
        self.buttons = [False, False, False]

    def getPos(self) -> tuple[float, float]:
        return self.pos

    def setPos(self, pos: tuple[float, float]) -> None:
        self.pos = pos

    def getPressed(self) -> list[bool]:
        return list(self.buttons)


class FakeInlet:
    """Stand-in for ``pylsl.StreamInlet``."""

    def __init__(
        self,
        samples: list[list[float]] | None = None,
        *,
        timestamps: list[float] | None = None,
    ) -> None:
        self.samples = list(samples or [])
        self.timestamps = list(timestamps or [])
        self.closed = False

    def pull_sample(self, timeout: float = 0.0) -> tuple[list[float], float]:
        if not self.samples:
            return [], 0.0
        timestamp = self.timestamps.pop(0) if self.timestamps else 1.0
        return self.samples.pop(0), timestamp

    def close_stream(self) -> None:
        self.closed = True


def make_context() -> DeviceContext:
    return DeviceContext(layout=Layout.create(800, 600, 4, 4))


# ----------------------------------------------------------------------
# registry / factory
# ----------------------------------------------------------------------
def test_all_strategies_are_registered() -> None:
    # Registration order: the default source first, so every choice list
    # (CLI, web form) leads with it.
    assert available_velocity_sources() == ("mouse", "demo", "joystick", "lsl")


def test_factory_builds_the_selected_strategy_only() -> None:
    mouse = build_velocity_source(
        "mouse", options=MouseVelocityOptions(), context=make_context()
    )
    assert isinstance(mouse, MouseVelocitySource)
    assert mouse.name == "mouse"
    assert isinstance(mouse, VelocitySource)
    assert isinstance(mouse, InitialPositionProvider)
    assert mouse.status().connected is False  # factory never opens the device

    joystick = build_velocity_source(
        "joystick", options=SerialJoystickVelocityOptions(port="/dev/null")
    )
    assert isinstance(joystick, SerialJoystickVelocitySource)
    assert joystick.options.port == "/dev/null"

    lsl = build_velocity_source("lsl", options=LslVelocityOptions(stream_name="WT"))
    assert isinstance(lsl, LslVelocitySource)
    assert lsl.options.stream_name == "WT"


def test_unknown_source_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown input source"):
        build_velocity_source("gamepad")


def test_duplicate_registration_is_rejected() -> None:
    with pytest.raises(ValueError, match="already registered"):
        register_velocity_source("mouse")(type("Duplicate", (), {}))


def test_source_classes_are_looked_up_by_name() -> None:
    assert get_velocity_source_class("  MOUSE  ") is MouseVelocitySource


# ----------------------------------------------------------------------
# mouse strategy (absolute contract)
# ----------------------------------------------------------------------
def test_mouse_reports_the_absolute_pointer_position() -> None:
    context = make_context()
    device = FakeMouse(pos=(100.0, 60.0))
    mouse = MouseVelocitySource(context=context, device=device)
    mouse.open()
    frame = mouse.read(now=10.0)
    assert frame.samples == ()
    assert frame.position == pytest.approx((0.25, 0.20))


def test_mouse_position_follows_the_pointer_each_frame() -> None:
    device = FakeMouse(pos=(0.0, 0.0))
    mouse = MouseVelocitySource(context=make_context(), device=device)
    mouse.open()
    assert mouse.read(now=1.0).position == pytest.approx((0.0, 0.0))

    device.pos = (200.0, -150.0)
    assert mouse.read(now=1.1).position == pytest.approx((0.5, -0.5))

    device.pos = (-400.0, 300.0)
    assert mouse.read(now=1.2).position == pytest.approx((-1.0, 1.0))


def test_mouse_never_recenters_near_the_window_edge() -> None:
    device = FakeMouse(pos=(0.0, 0.0))
    mouse = MouseVelocitySource(context=make_context(), device=device)
    mouse.open()
    mouse.read(now=1.0)

    device.pos = (380.0, 0.0)  # inside the old 8% edge margin
    frame = mouse.read(now=1.1)
    assert device.pos == (380.0, 0.0)
    assert frame.position == pytest.approx((0.95, 0.0))
    mouse.read(now=1.2)
    assert device.pos == (380.0, 0.0)


def test_mouse_reset_keeps_the_absolute_position() -> None:
    device = FakeMouse(pos=(100.0, 60.0))
    mouse = MouseVelocitySource(context=make_context(), device=device)
    mouse.open()
    mouse.read(now=1.0)

    mouse.reset()
    frame = mouse.read(now=1.1)
    assert frame.position == pytest.approx((0.25, 0.20))
    assert frame.clicks == ()


def test_mouse_center_pointer_warps_the_pointer_once() -> None:
    device = FakeMouse(pos=(200.0, -150.0))
    mouse = MouseVelocitySource(context=make_context(), device=device)
    mouse.open()
    mouse.read(now=1.0)

    mouse.center_pointer()
    assert device.pos == (0.0, 0.0)
    assert mouse.read(now=1.1).position == pytest.approx((0.0, 0.0))


def test_mouse_initial_position_capability() -> None:
    device = FakeMouse(pos=(200.0, -150.0))
    mouse = MouseVelocitySource(context=make_context(), device=device)
    mouse.open()
    assert mouse.initial_position_norm() == pytest.approx((0.5, -0.5))


def test_mouse_status_snapshot() -> None:
    device = FakeMouse()
    mouse = MouseVelocitySource(context=make_context(), device=device)
    status = mouse.status()
    assert status.connected is False
    assert status.frames == 0

    mouse.open()
    device.pos = (10.0, 0.0)
    mouse.read(now=1.0)
    mouse.read(now=1.1)
    status = mouse.status()
    assert status.name == "mouse"
    assert status.category == "mouse"
    assert status.connected is True
    assert status.frames == 2
    assert status.last_rx == pytest.approx(1.1)


# ----------------------------------------------------------------------
# joystick / lsl
# ----------------------------------------------------------------------
def test_serial_joystick_defaults_match_the_hall_protocol() -> None:
    options = SerialJoystickVelocityOptions()
    assert (options.baud, options.protocol) == (9600, "hall_rs232")
    assert options.address is None  # universal 9-byte frame
    assert options.stale_after == 0.4


def test_lsl_strategy_reads_controls_and_button_edges() -> None:
    inlet = FakeInlet(
        [
            [0.0, 0.5, -0.25, 0.0],
            [0.0, 0.5, -0.25, 2.0],
            [0.0, 0.5, -0.25, 2.0],
        ],
        timestamps=[1.0, 1.0, 1.0],
    )
    lsl = LslVelocitySource(inlet=inlet)
    lsl.open()
    frame = lsl.read(now=1.0)
    assert len(frame.samples) == 3
    # control / feedback_duration (default 2 s)
    assert (frame.samples[0].vx, frame.samples[0].vy) == (0.25, -0.125)
    assert frame.samples[0].timestamp == 1.0
    assert frame.clicks == (ButtonPress(1.0, 2),)

    # Holding the button does not repeat the click.
    assert lsl.read(now=1.1).clicks == ()
    lsl.close()
    assert inlet.closed is True


def test_lsl_uses_inlet_times_for_each_command_and_press() -> None:
    inlet = FakeInlet(
        [[0.0, 0.0, 0.0, 1.0], [0.0, 1.0, 0.0, 0.0], [0.0, 1.0, 0.0, 1.0]],
        timestamps=[100.02, 100.04, 100.14],
    )
    lsl = LslVelocitySource(inlet=inlet, clock=lambda: 100.2)
    lsl.open()
    frame = lsl.read(now=1.2)
    assert [sample.timestamp for sample in frame.samples] == pytest.approx([1.02, 1.04, 1.14])
    assert [sample.vx for sample in frame.samples] == [0.0, 0.5, 0.5]
    assert [press.timestamp for press in frame.clicks] == pytest.approx([1.02, 1.14])
    assert [press.button for press in frame.clicks] == [1, 1]


def test_lsl_preserves_presses_read_between_frame_times() -> None:
    runner_times = iter([1.0, 1.012])
    context = DeviceContext(layout=make_context().layout, clock=lambda: next(runner_times))
    inlet = FakeInlet([[0.0, 0.5, 0.0, 1.0]], timestamps=[100.011])
    lsl = LslVelocitySource(context=context, inlet=inlet, clock=lambda: 100.0)
    lsl.open()
    try:
        frame = lsl.read(1.01)
        assert frame.samples[0].timestamp == pytest.approx(1.011)
        assert frame.clicks[0].timestamp == pytest.approx(1.011)
        assert frame.clicks[0].read_at == 1.012
    finally:
        lsl.close()


@pytest.mark.parametrize(
    ("stamp", "reason"),
    [
        (99.98, "outside_trial_window"),
        (100.01, "late_without_position"),
        (float("nan"), "invalid_timestamp"),
    ],
)
def test_lsl_discard_does_not_score_and_next_press_still_works(stamp: float, reason: str) -> None:
    layout = Layout.create(800, 600, 4, 4)
    config = WebGridConfig(rows=4, cols=4)
    inlet = FakeInlet()
    source = LslVelocitySource(inlet=inlet, clock=lambda: 100.0)
    engine = SessionEngine(config, layout)
    target = engine.begin(1.0)
    reader = InputReader(None, layout, config, source=source)
    try:
        reader.cursor_px = target.centre_px
        reader.read(1.0, target)  # align the clocks before the delayed sample arrives
        engine.update(1.02, *reader.read(1.02, target))
        inlet.samples.append([0.0, 0.0, 0.0, 1.0])
        inlet.timestamps.append(stamp)
        outcome = engine.update(1.04, *reader.read(1.04, target))

        assert outcome.trial is None and outcome.clicks == []
        assert engine.stats.hits == engine.stats.misclicks == 0
        assert [discard.reason for discard in outcome.discarded_clicks] == [reason]
        press = outcome.discarded_clicks[0].press
        if reason == "invalid_timestamp":
            assert press.timestamp is None
        else:
            assert press.timestamp == pytest.approx(stamp - 99.0)

        # A held button must not repeat the discard. Release/repress still works.
        inlet.samples.append([0.0, 0.0, 0.0, 1.0])
        inlet.timestamps.append(100.05)
        held = engine.update(1.055, *reader.read(1.055, target))
        assert held.clicks == held.discarded_clicks == []
        inlet.samples.extend([[0.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 1.0]])
        inlet.timestamps.extend([100.056, 100.06])
        clicked = engine.update(1.07, *reader.read(1.07, target))
        assert clicked.trial is not None and clicked.trial.correct
        assert clicked.trial.rt == pytest.approx(0.06)
    finally:
        reader.close()


def test_lsl_strategy_without_a_stream_fails_at_open(monkeypatch) -> None:
    import pylsl

    predicates: list[str] = []

    def resolve(predicate: str, **_kwargs):
        predicates.append(predicate)
        return []

    monkeypatch.setattr(pylsl, "resolve_bypred", resolve)
    lsl = build_velocity_source(
        "lsl", options=LslVelocityOptions(resolve_timeout=0.05)
    )
    with pytest.raises(VelocitySourceUnavailable, match="no LSL control stream"):
        lsl.open()
    assert predicates == ["name='BcimiVelocity' and type='Control'"]


@pytest.mark.parametrize("calibration_fails", [False, True])
def test_lsl_calibrates_before_render_reads(monkeypatch, calibration_fails: bool) -> None:
    import pylsl

    calls = []

    class NativeInlet(FakeInlet):
        def open_stream(self, timeout: float):
            calls.append(("connect", timeout))

        def time_correction(self, timeout: float):
            calls.append(("calibrate", timeout))
            if calibration_fails:
                raise TimeoutError("no clock reply")
            return 0.25

        def pull_sample(self, timeout: float):
            calls.append(("pull", timeout))
            return super().pull_sample(timeout)

    inlet = NativeInlet([[0.0, 1.0, 0.0, 1.0]], timestamps=[100.77])

    def stream_inlet(info, **options):
        assert info == "control"
        assert options["processing_flags"] == pylsl.proc_none
        assert options["recover"] is False
        return inlet

    monkeypatch.setattr(pylsl, "resolve_bypred", lambda *args, **kwargs: ["control"])
    monkeypatch.setattr(pylsl, "StreamInlet", stream_inlet)
    monkeypatch.setattr(pylsl, "local_clock", lambda: 101.0)
    runner_time = 1.0
    context = DeviceContext(layout=make_context().layout, clock=lambda: runner_time)
    source = LslVelocitySource(context=context)

    if calibration_fails:
        with pytest.raises(VelocitySourceUnavailable, match="clock calibration failed"):
            source.open()
        assert inlet.closed and not source.status().connected
        assert [name for name, _ in calls] == ["connect", "calibrate"]
        return

    source.open()
    try:
        assert [name for name, _ in calls] == ["connect", "calibrate"]
        assert all(0 < timeout <= 5.0 for _, timeout in calls)
        runner_time = 1.03
        frame = source.read(runner_time)
        assert frame.clicks[0].timestamp == pytest.approx(1.02)
        assert frame.samples[0].timestamp == pytest.approx(1.02)
        assert calls[2:] and all(call == ("pull", 0.0) for call in calls[2:])
    finally:
        source.close()


def test_lsl_options_require_both_name_and_type() -> None:
    with pytest.raises(ValueError, match="both"):
        LslVelocityOptions(stream_name="")
    with pytest.raises(ValueError, match="both"):
        LslVelocityOptions(stream_type="")


def test_lsl_options_require_a_positive_feedback_duration() -> None:
    for duration in (0.0, -1.0):
        with pytest.raises(ValueError, match="feedback_duration"):
            LslVelocityOptions(feedback_duration=duration)


@pytest.mark.parametrize("duration", [0.5, 2.0, 4.0])
def test_lsl_feedback_duration_sets_the_full_control_speed(duration: float) -> None:
    lsl = LslVelocitySource(
        options=LslVelocityOptions(feedback_duration=duration),
        inlet=FakeInlet([[0.0, 1.0, -1.0]]),
    )
    lsl.open()
    sample = lsl.read(now=1.0).samples[0]
    assert sample.vx == pytest.approx(1.0 / duration)
    assert sample.vy == pytest.approx(-1.0 / duration)
    assert lsl.status().device["feedback_duration"] == f"{duration:g}"


def test_lsl_controls_outside_the_unit_range_are_clamped() -> None:
    lsl = LslVelocitySource(inlet=FakeInlet([[0.0, 3.0, -7.5]]))
    lsl.open()
    sample = lsl.read(now=1.0).samples[0]
    assert (sample.vx, sample.vy) == (0.5, -0.5)
    lsl = LslVelocitySource(inlet=FakeInlet([[-2.0, 0.25]]))
    lsl.open()
    sample = lsl.read(now=1.0).samples[0]
    assert (sample.vx, sample.vy) == (-0.5, 0.125)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_lsl_non_finite_controls_are_counted_as_invalid(bad: float) -> None:
    lsl = LslVelocitySource(
        inlet=FakeInlet([[0.0, 0.5, 0.0], [0.0, bad, 0.0], [0.0, 0.0, bad]])
    )
    lsl.open()
    sample = lsl.read(now=1.0).samples[0]
    # The last valid control is kept; the bad samples do not move the cursor.
    assert (sample.vx, sample.vy) == (0.25, 0.0)
    assert lsl.status().invalid == 2


def test_lsl_holds_the_latest_control_between_samples() -> None:
    inlet = FakeInlet([[0.0, 0.5, 0.5]])
    lsl = LslVelocitySource(inlet=inlet)
    assert lsl.read(now=0.5).samples == ()  # not opened
    lsl.open()
    assert [s.vx for s in lsl.read(now=1.0).samples] == [0.25]
    # No new sample: the same control is re-emitted at the frame time, so a
    # decoder slower than the display still moves the cursor every frame.
    held = lsl.read(now=1.1).samples
    assert len(held) == 1 and held[0].timestamp == 1.1
    assert (held[0].vx, held[0].vy) == (0.25, 0.25)
    inlet.samples.append([0.0, 0.0, 0.0])
    inlet.timestamps.append(1.2)
    assert [(s.vx, s.vy) for s in lsl.read(now=1.2).samples] == [(0.0, 0.0)]
    assert [(s.vx, s.vy) for s in lsl.read(now=1.3).samples] == [(0.0, 0.0)]


def test_lsl_forgets_the_held_control_when_reopened() -> None:
    lsl = LslVelocitySource(inlet=FakeInlet([[0.0, 0.5, 0.5]]))
    lsl.open()
    assert lsl.read(now=1.0).samples
    lsl.close()
    lsl._inlet = FakeInlet()
    lsl.open()
    assert lsl.read(now=2.0).samples == ()


@pytest.mark.parametrize("fault", ["read_error", "stale"])
def test_lsl_input_fault_clears_motion_and_skips_pending_clicks(
    monkeypatch, fault: str
) -> None:
    layout = make_context().layout
    config = WebGridConfig(rows=4, cols=4)
    inlet = FakeInlet([[0.0, 1.0, 0.0]])
    source = LslVelocitySource(options=LslVelocityOptions(stale_after=0.1), inlet=inlet)
    reader = InputReader(None, layout, config, source=source)
    try:
        reader.read(1.0, None)
        before = reader.read(1.05, None)[:2]
        assert before[0] > 0.0
        inlet.samples.append([0.0, 1.0, 0.0, 1.0])
        inlet.timestamps.append(1.06)
        if fault == "read_error":
            pull_sample = inlet.pull_sample

            def fail_after_buffer(timeout):
                if not inlet.samples:
                    raise OSError("decoder lost")
                return pull_sample(timeout)

            monkeypatch.setattr(inlet, "pull_sample", fail_after_buffer)
        now = 1.08 if fault == "read_error" else 1.2
        with pytest.raises(VelocitySourceLost) as raised:
            reader.read(now, None)
        assert raised.value.reason == fault
        assert reader.cursor_px == before
        assert reader.integrator.update(VelocityFrame(), now + 0.1) == []
        assert reader.cursor_px == before
        assert not reader.any_pressed()
        assert source.status().stale is (fault == "stale")
        assert source.status().connected is (fault != "read_error")
        with pytest.raises(VelocitySourceLost):
            reader.read(now + 0.2, None)
    finally:
        reader.close()


def test_lsl_waits_for_initial_samples_until_the_trials_start() -> None:
    layout = make_context().layout
    config = WebGridConfig(rows=4, cols=4)
    source = LslVelocitySource(options=LslVelocityOptions(stale_after=0.1), inlet=FakeInlet())
    reader = InputReader(None, layout, config, source=source)
    try:
        assert not reader.start_requested(1.0, [])
        assert not reader.start_requested(2.0, [])
        reader.read(3.0, None)
        with pytest.raises(VelocitySourceLost, match="no fresh control samples"):
            reader.read(3.2, None)
    finally:
        reader.close()


def test_lsl_startup_does_not_forward_old_buffered_controls() -> None:
    inlet = FakeInlet(
        [[0.0, 1.0, 0.0, 1.0], [0.0, 0.0, 0.0, 1.0]],
        timestamps=[1.0, 2.0],
    )
    source = LslVelocitySource(options=LslVelocityOptions(stale_after=0.25), inlet=inlet)
    source.open()
    try:
        frame = source.read(2.0)
        assert frame.samples == (VelocitySample(2.0, 0.0, 0.0),)
        assert frame.clicks == ()
    finally:
        source.close()


def test_lsl_match_predicate_requires_and_trims_both() -> None:
    from bci_mi_paradigm.velocity_inputs.lsl import _match_predicate

    assert _match_predicate(" BcimiVelocity ", " Control ") == (
        "name='BcimiVelocity' and type='Control'"
    )


def test_data_model_defaults() -> None:
    read = VelocityFrame()
    assert read.samples == () and read.clicks == ()
    assert read.position is None
    sample = VelocitySample(timestamp=1.0, vx=0.5, vy=-0.25)
    assert (sample.timestamp, sample.vx, sample.vy) == (1.0, 0.5, -0.25)
    press = ButtonPress(timestamp=1.0, button=1)
    assert VelocityFrame(clicks=(press,)).clicks == (press,)
    assert VelocityFrame(position=(0.5, 0.5)).position == (0.5, 0.5)


def test_mouse_button_edges_are_reported_once() -> None:
    device = FakeMouse()
    mouse = MouseVelocitySource(context=make_context(), device=device)
    mouse.open()
    mouse.read(now=1.0)

    device.buttons[0] = True  # left -> button 1
    assert mouse.read(now=1.1).clicks == (ButtonPress(1.1, 1),)
    assert mouse.read(now=1.2).clicks == ()  # held is not a new edge
    device.buttons[0] = False
    mouse.read(now=1.3)
    device.buttons[1] = True  # PsychoPy middle -> paradigm button 3
    assert mouse.read(now=1.4).clicks == (ButtonPress(1.4, 3),)
    assert mouse.button_pressed() is True


def test_a_missing_joystick_port_names_the_setting_to_fill_in() -> None:
    from bci_mi_paradigm.velocity_inputs import (
        SerialJoystickVelocityOptions,
        SerialJoystickVelocitySource,
        VelocitySourceError,
    )

    source = SerialJoystickVelocitySource(
        options=SerialJoystickVelocityOptions(port=""),
        context=make_context(),
        auto_thread=False,
    )
    with pytest.raises(VelocitySourceError) as info:
        source.open()
    assert "input_devices.joystick.port" in str(info.value)
    assert "--input-joystick-port" in str(info.value)
