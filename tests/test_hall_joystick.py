from __future__ import annotations

from types import SimpleNamespace

import pytest

from bci_mi_paradigm.paradigms.web_grid.config import WebGridConfig
from bci_mi_paradigm.paradigms.web_grid.geometry import Layout
from bci_mi_paradigm.velocity_inputs import (
    BUTTON_MASK,
    HEADER,
    RAW_CENTER,
    RAW_MAX,
    RAW_MIN,
    DeviceContext,
    HallFrameParser,
    SerialJoystickVelocityOptions,
    SerialJoystickVelocitySource,
    axis_to_unit,
    build_velocity_source,
    normalize_axis,
)
from bci_mi_paradigm.velocity_inputs import joystick
from bci_mi_paradigm.velocity_inputs.router import InputReader

LAYOUT = Layout.create(800, 600, 4, 4)


def make_frame(
    xx: int = RAW_CENTER,
    yy: int = RAW_CENTER,
    zz: int = RAW_CENTER,
    button: int = 0,
    address: int | None = None,
) -> bytes:
    """Build one frame exactly like the protocol document."""
    body = bytes(
        [
            (yy >> 8) & 0xFF,
            yy & 0xFF,
            (xx >> 8) & 0xFF,
            xx & 0xFF,
            (zz >> 8) & 0xFF,
            zz & 0xFF,
            button & 0xFF,
        ]
    )
    if address is None:
        return bytes((HEADER,)) + body + bytes((sum(body) & 0xFF,))
    payload = bytes((address,)) + body
    return bytes((HEADER,)) + payload + bytes((sum(payload) & 0xFF,))


class FakeTransport:
    """Minimal pyserial stand-in for headless tests."""

    def __init__(self, data: bytes = b"") -> None:
        self.data = bytearray(data)
        self.read_sizes: list[int] = []
        self.closed = False

    def read(self, size: int = 1) -> bytes:
        self.read_sizes.append(size)
        if not self.data:
            return b""
        chunk = bytes(self.data[:size])
        del self.data[:size]
        return chunk

    @property
    def in_waiting(self) -> int:
        return len(self.data)

    def reset_input_buffer(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


def make_source(
    data: bytes = b"",
    *,
    transport: FakeTransport | None = None,
    **options: object,
) -> tuple[SerialJoystickVelocitySource, FakeTransport]:
    fake = transport or FakeTransport(data)
    source = SerialJoystickVelocitySource(
        options=SerialJoystickVelocityOptions(port="fake", **options),
        transport=fake,
        auto_thread=False,
    )
    source.open()
    return source, fake


# ----------------------------------------------------------------------
# protocol parser: framing, checksum, resynchronisation
# ----------------------------------------------------------------------
def test_pdf_example_frame_is_parsed() -> None:
    parser = HallFrameParser()
    frames = parser.feed(bytes.fromhex("FF0200020003FF0006"))
    assert len(frames) == 1
    frame = frames[0]
    assert (frame.xx, frame.yy, frame.zz) == (0x0200, 0x0200, 0x03FF)
    assert frame.button == 0
    assert frame.address is None


def test_addressed_pdf_example_is_parsed() -> None:
    parser = HallFrameParser(address=1)
    frames = parser.feed(bytes.fromhex("FF010200020002000007"))
    assert len(frames) == 1
    assert frames[0].address == 1
    assert (frames[0].xx, frames[0].yy, frames[0].zz) == (0x0200, 0x0200, 0x0200)

    wrong = HallFrameParser(address=2).feed(bytes.fromhex("FF010200020002000007"))
    assert wrong == []


def test_checksum_is_validated_and_parser_resynchronises() -> None:
    good = make_frame(xx=RAW_MAX, yy=RAW_MIN)
    corrupted = bytearray(good)
    corrupted[-1] ^= 0xFF
    parser = HallFrameParser()
    frames = parser.feed(bytes(corrupted) + good)
    assert len(frames) == 1
    assert frames[0].xx == RAW_MAX and frames[0].yy == RAW_MIN
    assert parser.invalid >= 1


def test_split_feeds_and_garbage_prefixes() -> None:
    frame = make_frame(xx=0x0300, yy=0x0100)
    parser = HallFrameParser()
    frames: list = []
    for byte in b"\xA5\x55\xAF" + frame:  # ACK prefix must be discarded
        frames.extend(parser.feed(bytes((byte,))))
    assert len(frames) == 1
    assert frames[0].xx == 0x0300 and frames[0].yy == 0x0100
    assert parser.discarded > 0


def test_normalize_axis_matches_protocol_axis_to_unit() -> None:
    # protocol.py: only 0x0200 is exactly zero; 0x01FF/0x0201 are small
    # non-zero deflections, and each side uses its own span.
    assert normalize_axis(RAW_MIN) == pytest.approx(-1.0)
    assert normalize_axis(0x01FF) == pytest.approx(-1.0 / 464.0)
    assert normalize_axis(RAW_CENTER) == pytest.approx(0.0)
    assert normalize_axis(0x0201) == pytest.approx(1.0 / 464.0)
    assert normalize_axis(RAW_MAX) == pytest.approx(1.0)
    assert normalize_axis(0) == pytest.approx(-1.0)  # clamped
    assert normalize_axis(0xFFFF) == pytest.approx(1.0)  # clamped


def test_axis_to_unit_accepts_asymmetric_calibration() -> None:
    low, center, high = 0x40, 0x1F0, 0x3C8
    assert axis_to_unit(low, center, low, high) == pytest.approx(-1.0)
    assert axis_to_unit(center, center, low, high) == pytest.approx(0.0)
    assert axis_to_unit(high, center, low, high) == pytest.approx(1.0)
    assert axis_to_unit(0x1EF, center, low, high) == pytest.approx(-1.0 / 432.0)
    assert axis_to_unit(0x1F1, center, low, high) == pytest.approx(1.0 / 472.0)
    assert axis_to_unit(0, center, low, high) == pytest.approx(-1.0)
    assert axis_to_unit(0xFFFF, center, low, high) == pytest.approx(1.0)


def test_axis_to_unit_rejects_invalid_calibration() -> None:
    with pytest.raises(ValueError):
        axis_to_unit(0x0200, center=0x0200, low=0x0200, high=0x0300)
    with pytest.raises(ValueError):
        axis_to_unit(0x0200, center=0x0200, low=0x0100, high=0x0200)


# ----------------------------------------------------------------------
# source: velocity mapping, state hold, status
# ----------------------------------------------------------------------
def test_factory_builds_a_working_joystick_strategy() -> None:
    source = build_velocity_source(
        "joystick",
        options=SerialJoystickVelocityOptions(port="fake"),
        context=DeviceContext(layout=LAYOUT),
    )
    assert isinstance(source, SerialJoystickVelocitySource)
    assert source.capabilities.category == "joystick"
    assert source.read(now=0.0).samples == ()  # nothing until a frame arrives


def test_deflection_is_mapped_to_normalised_velocity() -> None:
    # full deflection / default feedback_duration (2 s) = 0.5 norm/s on both axes
    source, _ = make_source(data=make_frame(xx=RAW_MAX, yy=RAW_MAX))
    source.pump()
    read = source.read(now=10.0)
    assert len(read.samples) == 1
    sample = read.samples[0]
    assert sample.timestamp == pytest.approx(10.0)
    assert sample.vx == pytest.approx(0.5)
    assert sample.vy == pytest.approx(0.5)

    # left + down at full deflection
    source, _ = make_source(data=make_frame(xx=RAW_MIN, yy=RAW_MIN))
    source.pump()
    sample = source.read(now=10.0).samples[0]
    assert sample.vx == pytest.approx(-0.5)
    assert sample.vy == pytest.approx(-0.5)


@pytest.mark.parametrize("duration", [0.5, 2.0, 4.0])
def test_feedback_duration_sets_the_full_deflection_speed(duration: float) -> None:
    source, _ = make_source(
        data=make_frame(xx=RAW_MAX, yy=RAW_MAX),
        feedback_duration=duration,
    )
    source.pump()
    sample = source.read(now=1.0).samples[0]
    # Both axes cross half the window in ``duration`` seconds, whatever the
    # window's aspect ratio.
    assert sample.vx == pytest.approx(1.0 / duration)
    assert sample.vy == pytest.approx(1.0 / duration)


def test_axes_can_be_inverted_independently() -> None:
    source, _ = make_source(
        data=make_frame(xx=RAW_MAX, yy=RAW_MAX),
        invert_x=True,
    )
    source.pump()
    sample = source.read(now=1.0).samples[0]
    assert sample.vx == pytest.approx(-0.5)
    assert sample.vy == pytest.approx(0.5)

    source, _ = make_source(
        data=make_frame(xx=RAW_MAX, yy=RAW_MAX),
        invert_y=True,
    )
    source.pump()
    sample = source.read(now=1.0).samples[0]
    assert sample.vx == pytest.approx(0.5)
    assert sample.vy == pytest.approx(-0.5)

    source, _ = make_source(
        data=make_frame(xx=RAW_MAX, yy=RAW_MAX),
        invert_x=True,
        invert_y=True,
    )
    source.pump()
    sample = source.read(now=1.0).samples[0]
    assert sample.vx == pytest.approx(-0.5)
    assert sample.vy == pytest.approx(-0.5)


def test_state_is_held_between_device_frames() -> None:
    source, _ = make_source(data=make_frame(xx=RAW_MAX, yy=RAW_CENTER))
    source.pump()
    first = source.read(now=1.0).samples
    second = source.read(now=1.1).samples
    assert len(first) == len(second) == 1
    assert first[0].vx == pytest.approx(second[0].vx)


def test_status_reports_counters_and_parser_errors() -> None:
    good = make_frame(xx=RAW_MAX)
    corrupted = bytearray(good)
    corrupted[-1] ^= 0xFF
    source, _ = make_source(data=bytes(corrupted) + good)
    source.pump()
    source.read(now=1.0)
    status = source.status()
    assert status.name == "joystick"
    assert status.category == "joystick"
    assert status.connected is True
    assert status.frames == 1
    assert status.invalid >= 1
    assert status.device["protocol"] == "hall_rs232"
    assert status.device["baud"] == "9600"
    assert status.device["feedback_duration"] == "2"
    assert status.latency_ms is not None and status.latency_ms >= 0.0


def test_pump_reads_only_the_bytes_that_are_available() -> None:
    frame = make_frame(xx=RAW_MAX)
    source, transport = make_source(data=frame)
    assert source.pump() == len(frame)
    # pyserial's read(256) would block until 256 bytes or the timeout; the
    # source must ask only for the bytes that are already buffered.
    assert transport.read_sizes == [len(frame)]


def test_close_is_idempotent() -> None:
    source, transport = make_source()
    source.close()
    source.close()
    assert transport.closed is True
    assert source.status().connected is False


def test_addressed_source_reads_addressed_frames() -> None:
    source, _ = make_source(data=make_frame(xx=RAW_MAX, address=1), address=1)
    source.pump()
    sample = source.read(now=1.0).samples[0]
    assert sample.vx == pytest.approx(0.5)
    assert source.status().device["frame"] == "10"


def test_trigger_press_is_reported_as_click_one() -> None:
    source, _ = make_source(
        data=make_frame(xx=RAW_CENTER, yy=RAW_CENTER, button=BUTTON_MASK)
    )
    source.pump()
    first = source.read(now=1.0)
    assert [click.button for click in first.clicks] == [1]
    assert first.clicks[0].timestamp == first.samples[0].timestamp
    assert first.clicks[0].read_at >= 1.0
    assert source.button_pressed() is True

    # A second frame with the trigger still held is not a new edge.
    source, _ = make_source(
        data=make_frame(button=BUTTON_MASK) + make_frame(button=BUTTON_MASK)
    )
    source.pump()
    first = source.read(now=1.0)
    assert [click.button for click in first.clicks] == [1]
    assert first.clicks[0].timestamp == first.samples[0].timestamp


def test_periodic_stream_stops_the_cursor_when_frames_stop() -> None:
    source, _ = make_source(
        data=make_frame(xx=RAW_MAX, yy=RAW_CENTER),
        stale_after=0.4,
    )
    source.pump()
    moving = source.read(now=10.0)
    assert moving.samples and moving.samples[0].vx > 0

    # No new frames: after stale_after the source emits zero velocity instead
    # of holding the last command forever.
    stopped = source.read(now=11.0)
    assert stopped.samples[0].vx == 0.0 and stopped.samples[0].vy == 0.0
    assert source.status().stale is True


def test_joystick_drains_controls_and_trigger_at_their_receipt_times(monkeypatch) -> None:
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(joystick, "time", SimpleNamespace(perf_counter=lambda: clock.now))
    source, transport = make_source(feedback_duration=0.5)
    reader = InputReader(None, LAYOUT, WebGridConfig(), source=source)
    try:
        reader.read(1.0, None)
        for when, packet in (
            (100.02, make_frame(button=BUTTON_MASK)),
            (100.04, make_frame(xx=RAW_MAX)),
            (100.14, make_frame(xx=RAW_MAX, button=BUTTON_MASK)),
        ):
            clock.now = when
            transport.data.extend(packet)
            source.pump()
        clock.now = 100.20

        x, y, clicks = reader.read(1.2, None)
        assert [click.button for click in clicks] == [1, 1]
        assert [click.timestamp for click in clicks] == pytest.approx([1.02, 1.14])
        assert [click.x_px for click in clicks] == pytest.approx([0.0, 80.0])
        assert (x, y) == pytest.approx((128.0, 0.0))
    finally:
        reader.close()


def test_joystick_defers_movement_and_press_received_after_frame_time(monkeypatch) -> None:
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(joystick, "time", SimpleNamespace(perf_counter=lambda: clock.now))
    source, transport = make_source(feedback_duration=0.5)
    reader = InputReader(None, LAYOUT, WebGridConfig(), source=source)
    try:
        reader.read(1.0, None)
        clock.now = 100.015
        transport.data.extend(make_frame(xx=RAW_MAX, button=BUTTON_MASK))
        source.pump()
        assert reader.read(1.01, None) == (0.0, 0.0, [])

        clock.now = 100.02
        x, y, presses = reader.read(1.02, None)
        assert len(presses) == 1
        press = presses[0]
        assert press.timestamp == pytest.approx(1.015)
        assert press.x_px == 0.0
        assert (x, y) == pytest.approx((4.0, 0.0))
    finally:
        reader.close()


def test_no_frames_at_all_is_reported_stale() -> None:
    source, _ = make_source(stale_after=0.4)
    assert source.status().stale is False
    source._opened_at = source._opened_at - 1.0  # no frames for > stale_after
    assert source.status().stale is True


def test_joystick_opens_without_a_device_context() -> None:
    source = SerialJoystickVelocitySource(
        options=SerialJoystickVelocityOptions(port="fake"),
        transport=FakeTransport(),
        auto_thread=False,
    )
    source.open()
    assert source.status().connected is True
    source.close()


def test_invalid_options_are_rejected() -> None:
    with pytest.raises(ValueError):
        SerialJoystickVelocityOptions(address=0)
    with pytest.raises(ValueError):
        SerialJoystickVelocityOptions(feedback_duration=0.0)
    with pytest.raises(ValueError):
        SerialJoystickVelocityOptions(stale_after=0.0)
