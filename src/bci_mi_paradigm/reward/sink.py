"""Reward backends — the *how* module.

A backend owns one device's supported physical unit, its valid range, the
wire/record encoding and the transport.  It knows nothing about trial results,
schedules, counters or the recorder.

``serial``  one ASCII command line per reward over a serial port, written by a
            background thread so the render loop never blocks on UART timing.
``test``    no hardware: the exact bytes that would be sent are appended to
            ``reward_out.txt`` in the session directory and logged.
``off``     inactive backend; neither sends nor records rewards.

If the serial port cannot be opened the factory falls back to ``test`` and
logs an error, so a missing Arduino never kills a session.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Queue
from typing import Any, Protocol

from loguru import logger

from ..core.settings import (
    MAX_REWARD_MAGNITUDE,
    MIN_REWARD_MAGNITUDE,
    REWARD_MODES,
)

# Wire protocol of the reward device.  Built in and fixed: the Arduino sketch
# parses one ASCII line "R <amount> <duration_ms>" per reward.
WIRE_COMMAND = "R {amount} {duration_ms}\n"
DEFAULT_BAUD = 9600
UNIT = "pulse_ms"
MIN_MAGNITUDE = MIN_REWARD_MAGNITUDE
MAX_MAGNITUDE = MAX_REWARD_MAGNITUDE


def format_command(amount: int, duration_ms: int) -> str:
    """Render the wire command for one reward."""
    return WIRE_COMMAND.format(amount=int(amount), duration_ms=int(duration_ms))


@dataclass(frozen=True, slots=True)
class RewardCommand:
    """One encoded reward, ready for the transport and for the audit trail."""

    text: str
    amount: int | None
    duration_ms: int | None


class RewardBackend(Protocol):
    """Strategy interface for *how* a reward reaches its device."""

    name: str
    unit: str
    min_magnitude: float
    max_magnitude: float
    active: bool
    records: bool

    def validate(self, magnitude: float) -> None: ...

    def encode(self, magnitude: float) -> RewardCommand: ...

    def deliver(self, command: RewardCommand) -> None: ...

    def close(self) -> None: ...


def _validate_magnitude(magnitude: float, minimum: float, maximum: float) -> None:
    value = float(magnitude)
    if not math.isfinite(value):
        raise ValueError("reward magnitude must be finite")
    if not minimum <= value <= maximum:
        raise ValueError(
            f"reward magnitude {value:g} {UNIT} is outside "
            f"[{minimum:g}, {maximum:g}]"
        )


def _validate_amount(amount: int) -> int:
    value = int(amount)
    if not 1 <= value <= 255:
        raise ValueError("reward_amount must be between 1 and 255")
    return value


class OffRewardBackend:
    """Rewards disabled: nothing is sent and nothing is recorded."""

    name = "off"
    unit = UNIT
    min_magnitude = MIN_MAGNITUDE
    max_magnitude = MAX_MAGNITUDE
    active = False
    records = False

    def validate(self, magnitude: float) -> None:
        return None

    def encode(self, magnitude: float) -> RewardCommand:
        return RewardCommand("", None, None)

    def deliver(self, command: RewardCommand) -> None:
        return None

    def close(self) -> None:
        return None


class DryRunRewardBackend:
    """Dry run: records the serial bytes instead of sending them."""

    name = "test"
    unit = UNIT
    min_magnitude = MIN_MAGNITUDE
    max_magnitude = MAX_MAGNITUDE
    active = True
    records = True

    def __init__(self, directory: Path | None = None, *, amount: int = 1) -> None:
        self.amount = _validate_amount(amount)
        self.path: Path | None = None
        if directory is not None:
            directory.mkdir(parents=True, exist_ok=True)
            self.path = directory / "reward_out.txt"
        self.sent = 0
        self.errors = 0

    def validate(self, magnitude: float) -> None:
        _validate_magnitude(magnitude, self.min_magnitude, self.max_magnitude)

    def encode(self, magnitude: float) -> RewardCommand:
        self.validate(magnitude)
        duration_ms = max(1, int(round(float(magnitude))))
        return RewardCommand(
            text=format_command(self.amount, duration_ms),
            amount=self.amount,
            duration_ms=duration_ms,
        )

    def deliver(self, command: RewardCommand) -> None:
        self.sent += 1
        logger.info(
            "[reward:test] {} <- amount={} duration={}ms",
            command.text.rstrip("\n"),
            command.amount,
            command.duration_ms,
        )
        if self.path is not None:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(command.text)
                handle.flush()

    def close(self) -> None:
        return None


class SerialRewardBackend:
    """Serial (UART) backend, default target: an Arduino sketch.

    ``deliver`` only enqueues the command; a writer thread owns the port, so a
    slow or stalled serial link cannot stretch a video frame.
    """

    name = "serial"
    unit = UNIT
    min_magnitude = MIN_MAGNITUDE
    max_magnitude = MAX_MAGNITUDE
    active = True
    records = True

    def __init__(
        self,
        port: str,
        baud: int = DEFAULT_BAUD,
        *,
        amount: int = 1,
        write_timeout: float = 1.0,
    ) -> None:
        self.port = port
        self.baud = int(baud)
        self.amount = _validate_amount(amount)
        self.sent = 0
        self.errors = 0
        self._closed = False
        self._serial = _open_serial(port, self.baud, write_timeout)
        self._queue: Queue[str] = Queue()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._write_loop, name="bcimi-reward-serial", daemon=True
        )
        self._thread.start()
        logger.info("reward serial port {} open at {} baud", port, self.baud)

    def validate(self, magnitude: float) -> None:
        _validate_magnitude(magnitude, self.min_magnitude, self.max_magnitude)

    def encode(self, magnitude: float) -> RewardCommand:
        self.validate(magnitude)
        duration_ms = max(1, int(round(float(magnitude))))
        return RewardCommand(
            text=format_command(self.amount, duration_ms),
            amount=self.amount,
            duration_ms=duration_ms,
        )

    def deliver(self, command: RewardCommand) -> None:
        if self._closed:
            raise RuntimeError("reward serial backend is closed")
        self._queue.put(command.text)
        self.sent += 1
        logger.debug(
            "[reward:serial] queued {!r} (amount={})",
            command.text.rstrip("\n"),
            command.amount,
        )

    def _write_loop(self) -> None:
        while not self._stop.is_set():
            try:
                text = self._queue.get(timeout=0.1)
            except Empty:
                continue
            try:
                self._serial.write(text.encode("ascii", "replace"))
                self._serial.flush()
            except Exception as exc:  # noqa: BLE001 - never kill the session
                self.errors += 1
                logger.error("could not send reward {!r}: {}", text.rstrip(), exc)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=2.0)
        try:
            self._serial.close()
        except Exception as exc:  # noqa: BLE001 - teardown must not fail
            logger.debug("could not close the reward port: {}", exc)


def _open_serial(port: str, baud: int, write_timeout: float) -> Any:
    """Indirection point so tests can supply a fake serial port."""
    import serial  # imported here: pyserial is only needed for this strategy

    return serial.Serial(
        port=port, baudrate=baud, timeout=0, write_timeout=write_timeout
    )


def serial_ports() -> list[dict[str, str]]:
    """Ports currently visible to pyserial, for the web panel's picker."""
    try:
        from serial.tools import list_ports
    except Exception:  # noqa: BLE001 - pyserial unavailable, not fatal
        return []
    try:
        return [
            {"device": port.device, "description": port.description or ""}
            for port in list_ports.comports()
        ]
    except Exception:  # noqa: BLE001 - driver quirk
        return []


def build_reward_backend(
    config: Any,
    directory: Path | None = None,
    *,
    device: SerialRewardBackend | None = None,
) -> RewardBackend:
    """Pick and build the backend named in the configuration.

    ``device`` is a serial backend already connected from the panel; sessions
    reuse it instead of opening the port again.
    """
    mode = getattr(config, "reward", "off")
    if mode not in REWARD_MODES:
        raise ValueError(f"unknown reward mode: {mode!r}")
    if mode == "off":
        logger.info("rewards disabled")
        return OffRewardBackend()
    if mode == "test":
        logger.info("reward backend: test (no hardware)")
        return DryRunRewardBackend(
            directory, amount=getattr(config, "reward_amount", 1)
        )
    if device is not None:
        device.amount = _validate_amount(getattr(config, "reward_amount", 1))
        return device
    port = getattr(config, "reward_port", "COM3")
    baud = getattr(config, "reward_baud", DEFAULT_BAUD)
    try:
        return SerialRewardBackend(
            port, baud, amount=getattr(config, "reward_amount", 1)
        )
    except Exception as exc:  # noqa: BLE001 - hardware is optional
        logger.error(
            "reward serial port {} unavailable ({}); falling back to test mode",
            port,
            exc,
        )
        return DryRunRewardBackend(
            directory, amount=getattr(config, "reward_amount", 1)
        )
