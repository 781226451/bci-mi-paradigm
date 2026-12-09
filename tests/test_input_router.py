"""Tests for the input facade: strategy + integrator + runner-facing API."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from conftest import make_config
from bci_mi_paradigm.core.clicks import UnresolvedClick
from bci_mi_paradigm.core.protocols import CursorClick
from bci_mi_paradigm.paradigms.web_grid.config import WebGridConfig
from bci_mi_paradigm.paradigms.web_grid.geometry import Cell, Layout
from bci_mi_paradigm.paradigms.web_grid.session import Target
from bci_mi_paradigm.velocity_inputs import (
    ButtonPress,
    VelocityCapabilities,
    VelocityFrame,
    VelocitySample,
    VelocitySourceStatus,
)
from bci_mi_paradigm.velocity_inputs.router import InputReader

LAYOUT = Layout.create(800, 600, 4, 4)


class FakeSource:
    """Minimal VelocitySource double with a fixed frame sequence."""

    name = "fake"
    capabilities = VelocityCapabilities(category="fake", clicks=True)

    def __init__(self, frames: list[VelocityFrame] | None = None) -> None:
        self.frames = list(frames or [])
        self.opened = False
        self.closed = False
        self.resets = 0
        self.initial: tuple[float, float] | None = None
        self.pressed = False

    def open(self) -> None:
        self.opened = True

    def close(self) -> None:
        self.closed = True

    def reset(self) -> None:
        self.resets += 1

    def read(self, now: float) -> VelocityFrame:
        return self.frames.pop(0) if self.frames else VelocityFrame()

    def status(self) -> VelocitySourceStatus:
        return VelocitySourceStatus(
            name=self.name, category=self.capabilities.category, connected=self.opened
        )

    def initial_position_norm(self) -> tuple[float, float] | None:
        return self.initial

    def button_pressed(self) -> bool:
        return self.pressed


def make_reader(
    source: FakeSource,
    config: WebGridConfig | None = None,
    *,
    clamp_px: Callable[[float, float], tuple[float, float]] | None = None,
) -> InputReader:
    return InputReader(
        None,
        LAYOUT,
        config or WebGridConfig(),
        source=source,
        clamp_px=clamp_px,
    )


def test_facade_integrates_samples_and_returns_clicks() -> None:
    source = FakeSource(
        [
            VelocityFrame((VelocitySample(1.0, 1.0, 0.0),)),
            VelocityFrame(clicks=(ButtonPress(1.1, 2),)),
        ]
    )
    reader = make_reader(source)
    assert source.opened is True

    assert reader.read(1.0, None) == (0.0, 0.0, [])
    x, y, clicks = reader.read(1.1, None)
    assert (x, y) == pytest.approx((40.0, 0.0))
    assert len(clicks) == 1
    assert (clicks[0].timestamp, clicks[0].button) == (1.1, 2)
    assert (clicks[0].x_px, clicks[0].y_px) == pytest.approx((40.0, 0.0))
    reader.close()
    assert source.closed is True


@pytest.mark.parametrize("batch", [False, True])
def test_clicks_use_event_positions_across_velocity_changes(batch: bool) -> None:
    first = VelocityFrame((VelocitySample(1.0, 0.0, 0.0),))
    moving = VelocityFrame(
        samples=(VelocitySample(1.075, 1.0, 0.0),),
        clicks=(ButtonPress(1.05, 1),),
    )
    reversing = VelocityFrame(
        samples=(VelocitySample(1.15, -1.0, 0.0),),
        clicks=(ButtonPress(1.15, 1),),
    )
    if batch:
        combined = VelocityFrame(moving.samples + reversing.samples, moving.clicks + reversing.clicks)
        reads = [(1.2, combined)]
    else:
        reads = [(1.1, moving), (1.2, reversing)]

    reader = make_reader(FakeSource([first, *(frame for _, frame in reads)]))
    reader.read(1.0, None)
    clicks = []
    for now, _ in reads:
        clicks.extend(reader.read(now, None)[2])

    assert [click.timestamp for click in clicks] == [1.05, 1.15]
    assert [click.x_px for click in clicks] == pytest.approx([0.0, 30.0])
    assert reader.cursor_px == pytest.approx((10.0, 0.0))


def test_long_frame_marks_click_position_unavailable() -> None:
    source = FakeSource(
        [
            VelocityFrame(samples=(VelocitySample(1.0, 1.0, 0.0),)),
            VelocityFrame(clicks=(ButtonPress(1.3, 1), ButtonPress(1.55, 1))),
        ]
    )
    reader = make_reader(source)
    reader.read(1.0, None)
    x, y, clicks = reader.read(1.6, None)

    # Both positions depend on a skipped interval. Motion still has its catch-up bound.
    assert clicks == [
        UnresolvedClick(1.3, 1, "integration_gap", 1.6, 1.0),
        UnresolvedClick(1.55, 1, "integration_gap", 1.6, 1.0),
    ]
    assert (x, y) == pytest.approx((100.0, 0.0))


def test_press_read_after_the_frame_snapshot_is_resolved_next_frame() -> None:
    source = FakeSource(
        [
            VelocityFrame(),
            VelocityFrame(
                samples=(VelocitySample(1.11, 1.0, 0.0),),
                clicks=(ButtonPress(1.11, 1, read_at=1.12),),
            ),
        ]
    )
    reader = make_reader(source)
    reader.read(1.0, None)
    assert reader.read(1.1, None)[2] == []
    x, y, clicks = reader.read(1.2, None)
    assert clicks == [CursorClick(1.11, 1, 0.0, 0.0, read_at=1.12)]
    assert (x, y) == pytest.approx((36.0, 0.0))
    assert reader.read(1.3, None)[2] == []


def test_facade_applies_an_absolute_position_frame() -> None:
    source = FakeSource([VelocityFrame(position=(0.5, 0.5))])
    reader = make_reader(source)
    x, y, clicks = reader.read(1.0, None)
    assert (x, y) == pytest.approx((200.0, 150.0))
    assert clicks == []


def test_facade_clamps_an_absolute_position_frame() -> None:
    source = FakeSource([VelocityFrame(position=(2.0, -2.0))])
    reader = make_reader(source)
    x, y, _ = reader.read(1.0, None)
    assert (x, y) == pytest.approx((400.0, -300.0))


def test_clamp_px_keeps_absolute_frames_on_the_board() -> None:
    source = FakeSource([VelocityFrame(position=(2.0, -2.0))])
    reader = make_reader(source, clamp_px=LAYOUT.clamp_to_board_px)
    x, y, _ = reader.read(1.0, None)
    assert (x, y) == pytest.approx((LAYOUT.right, LAYOUT.bottom))
    assert reader.cursor_px == pytest.approx((LAYOUT.right, LAYOUT.bottom))


def test_without_clamp_px_the_cursor_may_leave_the_board() -> None:
    source = FakeSource([VelocityFrame(position=(0.9, 0.0))])
    reader = make_reader(source)
    x, _, _ = reader.read(1.0, None)
    assert x == pytest.approx(360.0)
    assert x > LAYOUT.right


def test_clamp_px_applies_to_poll_cursor() -> None:
    source = FakeSource([VelocityFrame(position=(-2.0, 2.0))])
    reader = make_reader(source, clamp_px=LAYOUT.clamp_to_board_px)
    assert reader.poll_cursor(1.0) == pytest.approx((LAYOUT.left, LAYOUT.top))


def test_clamp_px_limits_integrated_velocity_to_the_board() -> None:
    source = FakeSource(
        [
            VelocityFrame(),  # start the integrator clock at t=1.0
            VelocityFrame(position=(0.6, 0.0)),
            VelocityFrame((VelocitySample(1.1, 1.0, 0.0),)),
        ]
    )
    reader = make_reader(source, clamp_px=LAYOUT.clamp_to_board_px)
    reader.read(1.0, None)
    assert reader.read(1.1, None)[0] == pytest.approx(240.0)
    x, _, _ = reader.read(1.3, None)  # 0.2 s at full speed would leave the board
    assert x == pytest.approx(LAYOUT.right)


def test_clamp_px_applies_to_the_cursor_setter() -> None:
    source = FakeSource()
    reader = make_reader(source, clamp_px=LAYOUT.clamp_to_board_px)
    reader.cursor_px = (500.0, -500.0)
    assert reader.cursor_px == pytest.approx((LAYOUT.right, LAYOUT.bottom))


def test_facade_poll_cursor_applies_an_absolute_position_frame() -> None:
    source = FakeSource([VelocityFrame(position=(-0.5, 0.25))])
    reader = make_reader(source)
    assert reader.poll_cursor(1.0) == pytest.approx((-200.0, 75.0))


def test_facade_keeps_clicks_from_an_absolute_position_frame() -> None:
    source = FakeSource([VelocityFrame(position=(0.0, 0.0), clicks=(ButtonPress(1.0, 2),))])
    reader = make_reader(source)
    assert reader.read(1.0, None) == (0.0, 0.0, [CursorClick(1.0, 2, 0.0, 0.0)])


def test_facade_reverses_immediately_after_clamping_an_absolute_frame() -> None:
    source = FakeSource(
        [
            VelocityFrame(position=(1.5, 0.0)),
            VelocityFrame(position=(0.75, 0.0)),
        ]
    )
    reader = make_reader(source)
    assert reader.read(1.0, None)[0] == pytest.approx(400.0)
    assert reader.read(1.1, None)[0] == pytest.approx(300.0)


def test_facade_syncs_the_initial_absolute_position() -> None:
    source = FakeSource()
    source.initial = (0.5, 0.5)
    reader = make_reader(source)
    assert reader.cursor_px == (0.0, 0.0)  # nothing read yet
    reader.read(1.0, None)
    assert reader.cursor_px == pytest.approx((200.0, 150.0))


def test_facade_cursor_setter_uses_pixels() -> None:
    source = FakeSource()
    reader = make_reader(source)
    reader.cursor_px = (200.0, -150.0)
    assert reader.cursor_px == pytest.approx((200.0, -150.0))


def test_facade_center_cursor_ignores_initial_position() -> None:
    source = FakeSource()
    source.initial = (0.5, 0.5)
    reader = make_reader(source)
    reader.center_cursor()
    assert reader.cursor_px == (0.0, 0.0)
    reader.read(1.0, None)
    assert reader.cursor_px == (0.0, 0.0)


def test_facade_start_and_reset_hooks() -> None:
    source = FakeSource([VelocityFrame(clicks=(ButtonPress(1.1, 1),))])
    reader = make_reader(source)
    assert reader.start_requested(1.0, ["space"]) is True
    assert reader.start_requested(1.1, []) is True  # queued click
    source.pressed = True
    assert reader.any_pressed() is True
    reader.reset_buttons()
    assert source.resets == 1


def test_demo_strategy_through_the_facade() -> None:
    config = make_config(input="demo", input_devices={"demo": {"speed": 5.0}})
    reader = InputReader(None, LAYOUT, config)
    try:
        cell = Cell(2, 2)
        centre = LAYOUT.centre_px(cell)
        target = Target(
            index=1,
            cell=cell,
            required_button=1,
            onset=0.0,
            start_px=(0.0, 0.0),
            centre_px=centre,
        )
        clicks: list[CursorClick] = []
        for step in range(1, 100):
            x, y, frame_clicks = reader.read(step / 60, target)
            clicks.extend(frame_clicks)
            if clicks:
                break
        assert clicks == [CursorClick(step / 60, 1, *centre)]
        assert (x, y) == pytest.approx(centre)
    finally:
        reader.close()


# --- holding the cursor before a block --------------------------------------
def test_hold_center_drops_velocity_and_advances_the_clock() -> None:
    moving = VelocityFrame(samples=(VelocitySample(1.0, 1.0, 1.0),))
    source = FakeSource([moving, VelocityFrame(samples=(VelocitySample(1.1, 1.0, 0.0),))])
    reader = make_reader(source)
    reader.center_cursor()
    assert reader.hold_center(1.0) == (0.0, 0.0)
    assert reader.hold_center(1.1) == (0.0, 0.0)
    # The first block frame integrates only its own interval, not the
    # countdown: no catch-up jump.
    source.frames.append(VelocityFrame(samples=(VelocitySample(1.2, 1.0, 0.0),)))
    x, y, _ = reader.read(1.2, None)
    assert (x, y) == pytest.approx(LAYOUT.norm_to_px(0.1, 0.0))


def test_hold_center_drops_clicks() -> None:
    source = FakeSource([VelocityFrame(clicks=(ButtonPress(1.0, 1),))])
    reader = make_reader(source)
    reader.hold_center(1.0)
    assert reader.read(1.1, None)[2] == []


class FakePointer(FakeSource):
    """Absolute source whose pointer the participant can move."""

    def __init__(self) -> None:
        super().__init__()
        self.position = (0.0, 0.0)
        self.warps = 0

    def read(self, now: float) -> VelocityFrame:
        return VelocityFrame(position=self.position)

    def center_pointer(self) -> bool:
        self.warps += 1
        self.position = (0.0, 0.0)
        return True


def test_hold_center_warps_a_moved_pointer_back() -> None:
    source = FakePointer()
    reader = make_reader(source)
    assert reader.hold_center(1.0) == (0.0, 0.0)
    assert source.warps == 0  # still centred: no warp
    source.position = (0.4, -0.3)
    assert reader.hold_center(1.1) == (0.0, 0.0)
    assert source.warps == 1 and source.position == (0.0, 0.0)
    assert reader.read(1.2, None)[:2] == (0.0, 0.0)


def test_center_cursor_also_recentres_the_demo_autopilot() -> None:
    config = make_config(input="demo")
    reader = InputReader(None, LAYOUT, config)
    try:
        reader.source.x, reader.source.y = 0.6, -0.4
        reader.center_cursor()
        assert (reader.source.x, reader.source.y) == (0.0, 0.0)
    finally:
        reader.close()
