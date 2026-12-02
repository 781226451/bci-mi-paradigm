"""Auto-recenter: jump the cursor back to the centre after a hit."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from conftest import make_config
from bci_mi_paradigm.paradigms.center_out.config import CenterOutConfig
from bci_mi_paradigm.paradigms.center_out.geometry import Field
from bci_mi_paradigm.paradigms.center_out.runner import CenterOutApp
from bci_mi_paradigm.velocity_inputs import (
    DemoVelocityOptions,
    DemoVelocitySource,
    DeviceContext,
    MouseVelocitySource,
)
from bci_mi_paradigm.velocity_inputs.router import InputReader


def test_auto_recenter_defaults_to_on() -> None:
    assert CenterOutConfig().auto_recenter is True
    assert make_config("center_out", auto_recenter=False).auto_recenter is False


def test_input_reader_recenter_moves_the_cursor_to_the_centre() -> None:
    config = make_config("center_out", input="demo")
    field = Field.create(
        1280,
        800,
        config.target_count,
        ring_radius=config.ring_radius,
        target_radius=config.target_radius,
        start_radius=config.start_radius,
    )
    reader = InputReader(None, field, config)
    try:
        reader.cursor_px = (200.0, -120.0)
        assert reader.cursor_px == (200.0, -120.0)
        assert reader.recenter() is True
        assert reader.cursor_px == (0.0, 0.0)
    finally:
        reader.close()


def test_demo_source_resets_its_internal_position() -> None:
    source = DemoVelocitySource(options=DemoVelocityOptions())
    source.open()
    try:
        source.x, source.y = 120.0, -80.0
        source.set_target_norm((0.5, 0.5))
        source.reset_position()
        assert (source.x, source.y) == (0.0, 0.0)
        assert source._target is None  # noqa: SLF001
    finally:
        source.close()


def test_maybe_recenter_only_after_a_hit_when_enabled() -> None:
    app = object.__new__(CenterOutApp)
    app.cfg = CenterOutConfig(auto_recenter=True)
    app.input = Mock()
    app.input.recenter.return_value = True
    app.reporter = Mock()
    trial = SimpleNamespace(correct=True, offset=1.25)
    app._maybe_recenter(trial)  # noqa: SLF001
    app.input.recenter.assert_called_once_with()
    app.reporter.recenter.assert_called_once_with(1.25)

    app.input.reset_mock()
    app.reporter.reset_mock()
    timeout = SimpleNamespace(correct=False, offset=1.5)
    app._maybe_recenter(timeout)  # noqa: SLF001
    app.input.recenter.assert_not_called()
    app.reporter.recenter.assert_not_called()


def test_maybe_recenter_does_nothing_when_disabled() -> None:
    app = object.__new__(CenterOutApp)
    app.cfg = CenterOutConfig(auto_recenter=False)
    app.input = Mock()
    app.reporter = Mock()
    app._maybe_recenter(SimpleNamespace(correct=True, offset=1.0))  # noqa: SLF001
    app.input.recenter.assert_not_called()
    app.reporter.recenter.assert_not_called()


def test_failed_recenter_is_reported_but_harmless() -> None:
    app = object.__new__(CenterOutApp)
    app.cfg = CenterOutConfig(auto_recenter=True)
    app.input = Mock()
    app.input.recenter.return_value = False
    app.reporter = Mock()
    app._maybe_recenter(SimpleNamespace(correct=True, offset=1.0))  # noqa: SLF001
    app.reporter.recenter.assert_not_called()


class FakeMouseDevice:
    """Minimal psychopy.event.Mouse stand-in: absolute position + no buttons."""

    def __init__(self) -> None:
        self.pos = (180.0, -90.0)
        self.pressed = [False, False, False]

    def getPos(self) -> tuple[float, float]:
        return self.pos

    def setPos(self, position: tuple[float, float]) -> None:
        self.pos = (float(position[0]), float(position[1]))

    def getPressed(self) -> list[bool]:
        return self.pressed


def test_mouse_recenter_moves_pointer_and_cursor() -> None:
    config = make_config("center_out", input="mouse")
    field = Field.create(
        1280,
        800,
        config.target_count,
        ring_radius=config.ring_radius,
        target_radius=config.target_radius,
        start_radius=config.start_radius,
    )
    device = FakeMouseDevice()
    source = MouseVelocitySource(
        device=device, context=DeviceContext(layout=field, window=None)
    )
    reader = InputReader(None, field, config, source=source)
    try:
        reader.cursor_px = (180.0, -90.0)
        assert reader.recenter() is True
        assert device.pos == (0.0, 0.0)
        assert reader.cursor_px == (0.0, 0.0)
        # The absolute source immediately reports the warped pointer.
        reader.read(1.0, None)
        assert reader.cursor_px == (0.0, 0.0)
    finally:
        reader.close()
