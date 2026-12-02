"""Serial joystick strategy (HZL hall-effect joystick, RS232/RS422/RS485).

The lab joystick is a USB-serial peripheral, not an HID gamepad, so
``psychopy.hardware.joystick`` (pyglet/GLFW) cannot enumerate it.  This
strategy owns the serial transport and the 9/10-byte protocol state machine
(:mod:`bci_mi_paradigm.velocity_inputs.hall_protocol`), and exposes the same
:class:`~bci_mi_paradigm.velocity_inputs.base.VelocitySource` contract as the mouse and
the LSL strategies:

* the device sends frames periodically (configured at order time); the source
  interprets the stick deflection as a velocity command
  (``speed_px_per_s * speed_factor``) and emits one velocity sample per
  rendered frame from the latest device state;
* the trigger bit (Button bit 5) is reported as click 1, so the paradigm can
  use click selection or dwell selection;
* the Z axis is decoded but unused by the 2-D paradigm.

A background reader thread owns the serial port, so the render loop only
drains a queue and never blocks.  The transport and the parser are injectable
for tests (``transport=...``, ``parser=...``, ``auto_thread=False``).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any

from loguru import logger

from ..core.params import CONDITION, HOST, ConfigError, Form, Param
from ..core.protocols import Board
from .base import (
    DeviceContext,
    VelocityCapabilities,
    VelocityFrame,
    VelocitySample,
    VelocitySourceError,
    VelocitySourceStatus,
)
from .hall_protocol import (
    BUTTON_MASK,
    FRAME_LEN_ADDRESSED,
    FRAME_LEN_UNIVERSAL,
    HallFrame,
    HallFrameParser,
    axis_to_unit,
)
from .registry import register_velocity_source

#: Protocol identifiers of the serial joystick strategy.
PROTOCOLS = ("hall_rs232",)


@dataclass(frozen=True, slots=True)
class SerialJoystickVelocityOptions:
    """Configuration of the serial joystick strategy."""

    port: str = ""  # e.g. "/dev/cu.usbserial-XXXX" or "COM4"
    baud: int = 9600  # universal protocol: 9600 8N1
    protocol: str = "hall_rs232"
    address: int | None = None  # None = universal 9-byte frame; 1..64 = bus mode
    stale_after: float = 0.4  # seconds without frames before stopping the cursor
    speed_px_per_s: float = 560.0  # full deflection, matches 20 px @ 28 Hz
    speed_factor: float = 1.0  # multiplier; 1.0 = the original speed
    invert_x: bool = False
    invert_y: bool = False
    read_timeout: float = 0.05
    max_queue: int = 256

    def __post_init__(self) -> None:
        if self.protocol not in PROTOCOLS:
            raise ValueError(
                f"unknown serial joystick protocol {self.protocol!r}; "
                f"choose one of {PROTOCOLS}"
            )
        if self.address is not None and not 1 <= int(self.address) <= 64:
            raise ValueError("joystick address must be between 1 and 64")
        if self.baud <= 0:
            raise ValueError("baud rate must be positive")
        if self.speed_px_per_s <= 0:
            raise ValueError("speed_px_per_s must be positive")
        if self.speed_factor <= 0:
            raise ValueError("speed_factor must be positive")
        if self.stale_after <= 0:
            raise ValueError("stale_after must be positive")
        if self.read_timeout <= 0:
            raise ValueError("read_timeout must be positive")
        if self.max_queue <= 0:
            raise ValueError("max_queue must be positive")

    @property
    def effective_speed_px_per_s(self) -> float:
        """Full-deflection speed after applying :attr:`speed_factor`."""
        return self.speed_px_per_s * self.speed_factor


def _joystick_options(params: Any, config: Any) -> SerialJoystickVelocityOptions:
    return SerialJoystickVelocityOptions(
        port=params["port"],
        baud=params["baud"],
        address=None if params["address"] == 0 else params["address"],
        stale_after=params["stale_after"],
        speed_px_per_s=params["speed"],
        speed_factor=params["speed_factor"],
        invert_x=params["invert_x"],
        invert_y=params["invert_y"],
    )


def _validate_joystick(params: Any, config: Any) -> None:
    if not params["port"].strip():
        raise ConfigError(
            "must be set when input = 'joystick'", path="input_devices.joystick.port"
        )


@register_velocity_source(
    "joystick",
    params=(
        Param("port", "serial_port", "", HOST, form=Form("串口", hint="如 COM4"),
              help="serial port of the hall-effect joystick (e.g. COM4)"),
        Param("baud", "int", 9600, HOST, min=300, max=2_000_000,
              form=Form("波特率"), help="joystick baud rate"),
        Param("address", "int", 0, HOST, min=0, max=64,
              form=Form("总线地址", hint="0 = 通用 9 字节帧；1–64 = 总线模式"),
              help="bus address 1-64; 0 = universal 9-byte frame"),
        Param("speed", "float", 560.0, CONDITION, min=1, max=5000,
              form=Form("满偏速度 (px/s)", step=10),
              help="full-deflection speed in px/s"),
        Param("speed_factor", "float", 1.0, CONDITION, min=0.05, max=5,
              form=Form("速度系数", hint="1.0 = 原始速度；实际速度 = 满偏速度 × 系数", step=0.05),
              help="multiplier on the full-deflection speed"),
        Param("invert_x", "bool", False, CONDITION,
              form=Form("X 轴反向", hint="左右方向取反"), help="reverse the X axis"),
        Param("invert_y", "bool", False, CONDITION,
              form=Form("Y 轴反向", hint="上下方向取反"), help="reverse the Y axis"),
        Param("stale_after", "float", 0.4, CONDITION, min=0.05, max=10,
              form=Form("无帧超时 (s)", hint="定时发送超过该时长无帧则停住光标（默认 0.4s）", step=0.05),
              help="stop the cursor after this many seconds without frames"),
    ),
    build_options=_joystick_options,
    validate=_validate_joystick,
    label="串口摇杆",
    summary={"zh": "输入：串口摇杆（{port}）", "en": "Input: serial joystick ({port})"},
)
class SerialJoystickVelocitySource:
    """Velocity samples and trigger edges from the serial hall-effect joystick."""

    name = "joystick"
    capabilities = VelocityCapabilities(
        category="joystick",
        continuous=True,
        absolute=False,
        clicks=True,
    )

    def __init__(
        self,
        *,
        options: SerialJoystickVelocityOptions | None = None,
        context: DeviceContext | None = None,
        transport: Any | None = None,
        parser: HallFrameParser | None = None,
        auto_thread: bool = True,
    ) -> None:
        self.options = options or SerialJoystickVelocityOptions()
        self.context = context
        self._transport = transport
        self._parser = parser
        self._auto_thread = bool(auto_thread)

        # serial thread state
        self._lock = threading.Lock()
        self._io_lock = threading.Lock()
        self._queue: Any = None  # collections.deque, created in open()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

        # latest device state (updated by read(), consumed by the integrator)
        self._vx = 0.0
        self._vy = 0.0
        self._has_state = False
        self._clock_offset: float | None = None
        self._last_read_now: float | None = None
        self._last_rx: float | None = None
        self._opened_at: float | None = None

        # trigger edges (Button bit 5), reported as click 1
        self._prev_button = False
        self._pending_clicks: list[int] = []

        # counters / diagnostics
        self._opened = False
        self._connected = False
        self._frames = 0
        self._dropped = 0
        self._error: str | None = None

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    @property
    def layout(self) -> Board:
        if self.context is None:
            raise VelocitySourceError("serial joystick needs a DeviceContext")
        return self.context.layout

    def open(self) -> None:
        if self._opened:
            if self._connected:
                return
            # The port failed at runtime; close it and try again below.
            self.close()
        if self.context is None:
            raise VelocitySourceError(
                "serial joystick needs a DeviceContext with the window layout"
            )
        self._parser = self._parser or HallFrameParser(address=self.options.address)
        self._parser.reset(counters=True)
        if self._transport is None:
            if not self.options.port:
                raise VelocitySourceError(
                    "serial joystick port is not configured "
                    "(set input_devices.joystick.port or --input-joystick-port, e.g. COM4)"
                )
            try:
                import serial  # lazy: pyserial is only needed by this strategy
            except ImportError as exc:  # pragma: no cover - dependency is declared
                raise VelocitySourceError(
                    "pyserial is required for the serial joystick strategy"
                ) from exc
            try:
                self._transport = serial.Serial(
                    self.options.port,
                    self.options.baud,
                    timeout=self.options.read_timeout,
                    write_timeout=self.options.read_timeout,
                )
            except Exception as exc:
                self._error = f"{type(exc).__name__}: {exc}"
                raise VelocitySourceError(
                    f"could not open joystick port {self.options.port!r} at "
                    f"{self.options.baud} baud: {exc}"
                ) from exc
        try:
            self._transport.reset_input_buffer()
        except Exception as exc:  # noqa: BLE001 - test transports may not implement it
            logger.debug("could not flush the joystick input buffer: {}", exc)

        from collections import deque

        self._queue = deque(maxlen=int(self.options.max_queue))
        self._frames = 0
        self._dropped = 0
        self._error = None
        self._clock_offset = None
        self._last_read_now = None
        self._last_rx = None
        self._opened_at = time.perf_counter()
        self._has_state = False
        self._vx = self._vy = 0.0
        self._prev_button = False
        self._pending_clicks.clear()
        self._stop.clear()
        self._opened = True
        self._connected = True

        if self._auto_thread:
            self._thread = threading.Thread(
                target=self._reader_loop, name="bcimi-joystick", daemon=True
            )
            self._thread.start()

    def close(self) -> None:
        if not self._opened and self._transport is None:
            return
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)
        with self._io_lock:
            transport, self._transport = self._transport, None
            if transport is not None:
                try:
                    transport.close()
                except Exception as exc:  # noqa: BLE001 - teardown must not fail
                    logger.debug("could not close the joystick transport: {}", exc)
        self._opened = False
        self._connected = False
        self._has_state = False
        self._opened_at = None
        self._pending_clicks.clear()

    def reset(self) -> None:
        """Apply queued frames to the device state and forget the rest.

        Called at block boundaries: pending frames still update the internal
        deflection state, but no velocity sample or click is emitted for them.
        """
        if self._queue is None:
            return
        with self._lock:
            pending = list(self._queue)
            self._queue.clear()
        for perf_time, frame in pending:
            timestamp = (
                None if self._clock_offset is None else perf_time + self._clock_offset
            )
            self._apply_frame(frame, timestamp)
        self._pending_clicks.clear()

    # ------------------------------------------------------------------
    # device I/O (background thread) and per-frame drain
    # ------------------------------------------------------------------
    def pump(self) -> int:
        """Read the bytes that are currently available.

        Called by the reader thread; tests call it directly when
        ``auto_thread=False``.  Returns the number of bytes consumed.
        """
        if not self._opened:
            return 0
        with self._io_lock:
            transport = self._transport
            if transport is None:
                return 0
            try:
                waiting = getattr(transport, "in_waiting", 0)
                data = transport.read(waiting or 1)
            except Exception as exc:  # noqa: BLE001 - device unplugged etc.
                self._fail(exc)
                return 0
        if not data:
            return 0
        frames = self._parser.feed(data) if self._parser is not None else []
        if frames:
            received = time.perf_counter()
            with self._lock:
                for frame in frames:
                    if self._queue.maxlen and len(self._queue) >= self._queue.maxlen:
                        self._dropped += 1
                    self._queue.append((received, frame))
                self._frames += len(frames)
        return len(data)

    def _reader_loop(self) -> None:
        while not self._stop.is_set() and self._connected:
            self.pump()
            # pyserial's read() already waits up to read_timeout; the small
            # sleep only avoids spinning with transports that return at once.
            time.sleep(0.001)

    def read(self, now: float) -> VelocityFrame:
        """Drain new frames and return one velocity sample for this frame."""
        if not self._opened or self._queue is None:
            return VelocityFrame()
        perf_now = time.perf_counter()
        if self._clock_offset is None:
            self._clock_offset = now - perf_now
        with self._lock:
            pending = list(self._queue)
            self._queue.clear()
        for perf_time, frame in pending:
            self._apply_frame(frame, perf_time + self._clock_offset)
        self._last_read_now = now

        clicks = tuple(self._pending_clicks)
        self._pending_clicks.clear()
        samples: tuple[VelocitySample, ...] = ()
        if self._has_state and self._connected:
            if self._stale(now):
                samples = (VelocitySample(now, 0.0, 0.0),)
            else:
                samples = (VelocitySample(now, self._vx, self._vy),)
        return VelocityFrame(samples=samples, clicks=clicks)

    # ------------------------------------------------------------------
    def _stale(self, now: float) -> bool:
        """True when the periodic device stopped sending frames (watchdog)."""
        if not self._connected:
            return False
        if self._last_rx is not None:
            return (now - self._last_rx) > self.options.stale_after
        if self._opened_at is not None:
            return (time.perf_counter() - self._opened_at) > self.options.stale_after
        return False

    def _apply_frame(self, frame: HallFrame, timestamp: float | None) -> None:
        dx = axis_to_unit(frame.xx)
        dy = axis_to_unit(frame.yy)
        if self.options.invert_x:
            dx = -dx
        if self.options.invert_y:
            dy = -dy
        layout = self.layout
        # normalised units per second: 1.0 == half the window dimension / s
        speed = self.options.effective_speed_px_per_s
        self._vx = dx * speed * 2.0 / layout.window_w
        self._vy = dy * speed * 2.0 / layout.window_h
        self._has_state = True
        if timestamp is not None:
            self._last_rx = timestamp

        pressed = bool(frame.button & BUTTON_MASK)
        if pressed and not self._prev_button:
            self._pending_clicks.append(1)
        self._prev_button = pressed

    def _fail(self, exc: BaseException) -> None:
        self._connected = False
        self._has_state = False
        self._vx = self._vy = 0.0
        self._error = f"{type(exc).__name__}: {exc}"
        logger.warning("joystick I/O failed: {}", self._error)

    def button_pressed(self) -> bool:
        """True while the trigger is held (intro/exit screens)."""
        return bool(self._prev_button)

    # ------------------------------------------------------------------
    def status(self) -> VelocitySourceStatus:
        latency_ms: float | None = None
        if self._last_read_now is not None and self._last_rx is not None:
            latency_ms = max(0.0, (self._last_read_now - self._last_rx) * 1000.0)
        stale = False
        if self._connected:
            if self._last_read_now is not None and self._last_rx is not None:
                stale = (self._last_read_now - self._last_rx) > self.options.stale_after
            elif self._opened_at is not None:
                stale = (
                    time.perf_counter() - self._opened_at
                ) > self.options.stale_after
        return VelocitySourceStatus(
            name=self.name,
            category=self.capabilities.category,
            connected=self._connected,
            device={
                "protocol": self.options.protocol,
                "port": self.options.port or "(injected)",
                "baud": str(self.options.baud),
                "frame": (
                    str(FRAME_LEN_ADDRESSED)
                    if self.options.address is not None
                    else str(FRAME_LEN_UNIVERSAL)
                ),
                "speed_factor": f"{self.options.speed_factor:g}",
                "effective_speed_px_per_s": (
                    f"{self.options.effective_speed_px_per_s:g}"
                ),
                "invert_x": str(self.options.invert_x),
                "invert_y": str(self.options.invert_y),
            },
            last_rx=self._last_rx,
            latency_ms=latency_ms,
            frames=self._frames,
            invalid=self._parser.invalid if self._parser is not None else 0,
            dropped=self._dropped,
            stale=stale,
            error=self._error,
        )
