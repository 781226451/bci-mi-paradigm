"""Reward backends — the *how* module.

A backend owns one device's capabilities, wire/record encoding and transport.
It knows nothing about trial results, schedules, counters or the recorder.

The generic layer only depends on ``device_id``, ``capabilities``, the
transport/audit pair and the delivery methods.  Serial text, pulse counts,
pump volumes and similar details stay inside the device backend.

The serial port is opened by the session that owns the backend; a missing port
rejects the session instead of silently falling back to a dry run.
"""

from __future__ import annotations

import json
import math
import struct
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from queue import Empty, Full, Queue
from typing import Any, Protocol, TypeAlias

from loguru import logger

from ..core.settings import (
    MAX_REWARD_MAGNITUDE,
    MAX_REWARD_PIN,
    MIN_REWARD_MAGNITUDE,
    MIN_REWARD_PIN,
)

# Wire protocol of the timed-TTL pump.  The Arduino firmware expects four
# binary bytes: command 0x35, pin encoded as 97 + pin, and a little-endian
# uint16 duration in milliseconds.
COMMAND_TIMED_TTL = 0x35
PIN_CHAR_BASE = 97
DEFAULT_BAUD = 115200
DEFAULT_PIN = 13
UNIT = "pulse_ms"
MIN_MAGNITUDE = MIN_REWARD_MAGNITUDE
MAX_MAGNITUDE = MAX_REWARD_MAGNITUDE
MIN_PIN = MIN_REWARD_PIN
MAX_PIN = MAX_REWARD_PIN
QUEUE_MAXSIZE = 64

JsonValue: TypeAlias = (
    str
    | int
    | float
    | bool
    | None
    | list["JsonValue"]
    | dict[str, "JsonValue"]
)


@dataclass(frozen=True, slots=True)
class DeviceConfigField:
    """One device-owned setting rendered by the panel's device dialog."""

    name: str
    label: str
    type: str = "text"  # text | int | float | bool | choice | serial_port
    default: object = ""
    min: float | None = None
    max: float | None = None
    step: float | None = None
    options: tuple[str, ...] = ()
    hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "type": self.type,
            "default": self.default,
            "min": self.min,
            "max": self.max,
            "step": self.step,
            "options": list(self.options),
            "hint": self.hint,
        }


@dataclass(frozen=True, slots=True)
class RewardCapabilities:
    """Semantics shared by every device of one kind."""

    kind: str
    unit: str
    min_magnitude: float
    max_magnitude: float
    supports_ack: bool = False
    async_delivery: bool = False
    config_fields: tuple[DeviceConfigField, ...] = ()
    magnitude_step: float = 1.0
    default_magnitude: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "unit": self.unit,
            "min_magnitude": self.min_magnitude,
            "max_magnitude": self.max_magnitude,
            "supports_ack": self.supports_ack,
            "async_delivery": self.async_delivery,
            "config_fields": [field.to_dict() for field in self.config_fields],
            "magnitude_step": self.magnitude_step,
            "default_magnitude": self.default_magnitude,
        }


@dataclass(frozen=True, slots=True)
class RewardAudit:
    """JSON-safe record of what the backend encoded and sent.

    This is deliberately separate from the transport object: a backend may use
    bytes, a serial handle or a vendor command to deliver the reward, while the
    recorder only sees this audit payload.
    """

    payload: dict[str, JsonValue] = field(default_factory=dict)
    wire: str = ""
    description: str = ""
    schema: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.payload, dict):
            raise TypeError("reward audit payload must be a JSON object")
        try:
            # Validate and canonicalise (tuples become lists, integer keys
            # become strings) while detaching from the caller's mutable dict.
            canonical = json.loads(
                json.dumps(self.payload, ensure_ascii=False, allow_nan=False)
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(f"reward audit payload is not JSON-safe: {exc}") from exc
        object.__setattr__(self, "payload", canonical)
        for name in ("wire", "description", "schema"):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"reward audit {name} must be a string")


@dataclass(frozen=True, slots=True)
class EncodedReward:
    """One reward split into transport details and a JSON-safe audit record."""

    transport: object = field(repr=False, compare=False)
    audit: RewardAudit = field(default_factory=RewardAudit)


@dataclass(frozen=True, slots=True)
class SerialPulseTransport:
    """Transport object owned by the serial backend (never recorded)."""

    reward_id: int
    packet: bytes
    pin: int
    duration_ms: int
    enqueued_at: float = 0.0


@dataclass(frozen=True, slots=True)
class TestTransport:
    """Transport object owned by the dry-run backend."""

    reward_id: int
    packet: bytes
    pin: int
    duration_ms: int


class DeliveryStatus(str, Enum):
    """Where one reward is in the host-side delivery pipeline."""

    QUEUED = "queued"
    DISPATCHED = "dispatched"
    ERROR = "error"
    DROPPED = "dropped"


@dataclass(frozen=True, slots=True)
class DeliveryReport:
    """Asynchronous outcome produced by a backend thread."""

    status: DeliveryStatus
    device_id: str = ""
    error: str | None = None
    latency_ms: float | None = None
    utc: str = ""
    reward_id: int = 0


class RewardBackend(Protocol):
    """Strategy interface for *how* a reward reaches its device."""

    device_id: str
    capabilities: RewardCapabilities
    active: bool

    def validate(self, magnitude: float) -> None: ...

    def encode(self, magnitude: float, *, reward_id: int = 0) -> EncodedReward: ...

    def deliver(self, transport: object) -> DeliveryStatus: ...

    def poll(self) -> list[DeliveryReport]: ...

    def close(self) -> None: ...


def encode_timed_ttl(pin: int, duration_ms: int) -> bytes:
    """Encode one timed-TTL pulse exactly as the pump firmware expects."""
    pin = _validate_pin(pin)
    duration_ms = int(duration_ms)
    if not 1 <= duration_ms <= 65535:
        raise ValueError("duration_ms must be between 1 and 65535")
    return bytes((COMMAND_TIMED_TTL, PIN_CHAR_BASE + pin)) + struct.pack(
        "<H", duration_ms
    )


def format_packet(packet: bytes) -> str:
    """Human-readable hex form used in logs and the dry-run record."""
    return " ".join(f"{byte:02X}" for byte in packet)


def _validate_magnitude(
    magnitude: float, minimum: float, maximum: float, unit: str = UNIT
) -> None:
    value = float(magnitude)
    if not math.isfinite(value):
        raise ValueError("reward magnitude must be finite")
    if not minimum <= value <= maximum:
        raise ValueError(
            f"reward magnitude {value:g} {unit} is outside "
            f"[{minimum:g}, {maximum:g}]"
        )


def _validate_pin(pin: int) -> int:
    value = int(pin)
    if not MIN_PIN <= value <= MAX_PIN:
        raise ValueError(
            f"reward_pin must be between {MIN_PIN} and {MAX_PIN}"
        )
    return value


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _elapsed_ms(start: float) -> float | None:
    if start <= 0:
        return None
    return max(0.0, (time.perf_counter() - start) * 1000.0)


class OffRewardBackend:
    """Rewards disabled: nothing is sent and nothing is recorded."""

    device_id = "off"
    capabilities = RewardCapabilities(
        "off", UNIT, 0.0, 0.0, default_magnitude=0.0
    )
    active = False

    def validate(self, magnitude: float) -> None:
        return None

    def encode(self, magnitude: float, *, reward_id: int = 0) -> EncodedReward:
        return EncodedReward(
            transport=None,
            audit=RewardAudit(schema="off/v1"),
        )

    def deliver(self, transport: object) -> DeliveryStatus:
        return DeliveryStatus.DROPPED

    def poll(self) -> list[DeliveryReport]:
        return []

    def close(self) -> None:
        return None


class DryRunRewardBackend:
    """Dry run: records the exact timed-TTL bytes instead of sending them."""

    device_id = "test"
    capabilities = RewardCapabilities(
        "test", UNIT, MIN_MAGNITUDE, MAX_MAGNITUDE, default_magnitude=50.0
    )
    active = True

    def __init__(
        self,
        directory: Path | None = None,
        *,
        pin: int = DEFAULT_PIN,
    ) -> None:
        self.pin = _validate_pin(pin)
        self.path: Path | None = None
        if directory is not None:
            directory.mkdir(parents=True, exist_ok=True)
            self.path = directory / "reward_out.txt"
        self.dispatched = 0
        self.errors = 0
        self.dropped = 0

    def validate(self, magnitude: float) -> None:
        _validate_magnitude(
            magnitude,
            self.capabilities.min_magnitude,
            self.capabilities.max_magnitude,
            self.capabilities.unit,
        )

    def encode(self, magnitude: float, *, reward_id: int = 0) -> EncodedReward:
        self.validate(magnitude)
        duration_ms = max(1, int(round(float(magnitude))))
        packet = encode_timed_ttl(self.pin, duration_ms)
        wire = format_packet(packet)
        return EncodedReward(
            transport=TestTransport(
                reward_id=reward_id,
                packet=packet,
                pin=self.pin,
                duration_ms=duration_ms,
            ),
            audit=RewardAudit(
                payload={
                    "pin": self.pin,
                    "duration_ms": duration_ms,
                },
                wire=wire,
                description=f"timed_ttl pin={self.pin} duration={duration_ms}ms",
                schema="timed_ttl/v1",
            ),
        )

    def deliver(self, transport: object) -> DeliveryStatus:
        if not isinstance(transport, TestTransport):
            raise TypeError("test backend received an invalid transport")
        wire = format_packet(transport.packet)
        logger.info(
            "[reward:test] {} (pin={}, duration={}ms)",
            wire,
            transport.pin,
            transport.duration_ms,
        )
        if self.path is not None:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(wire + "\n")
                handle.flush()
        self.dispatched += 1
        return DeliveryStatus.DISPATCHED

    def poll(self) -> list[DeliveryReport]:
        return []

    def close(self) -> None:
        return None


class SerialRewardBackend:
    """Serial timed-TTL pump backend.

    ``deliver`` only enqueues the packet; a writer thread owns the port, so a
    slow or stalled serial link cannot stretch a video frame.
    """

    device_id = "serial"
    capabilities = RewardCapabilities(
        "serial",
        UNIT,
        MIN_MAGNITUDE,
        MAX_MAGNITUDE,
        async_delivery=True,
        default_magnitude=50.0,
        config_fields=(
            DeviceConfigField(
                "reward_port",
                "串口",
                "serial_port",
                "COM3",
                hint="运行时打开，实验结束关闭",
            ),
            DeviceConfigField(
                "reward_baud",
                "波特率",
                "int",
                DEFAULT_BAUD,
                min=300,
                max=2_000_000,
            ),
            DeviceConfigField(
                "reward_pin",
                "定时 TTL 引脚",
                "int",
                DEFAULT_PIN,
                min=MIN_PIN,
                max=MAX_PIN,
                hint="Arduino 数字引脚；默认 13",
            ),
        ),
    )
    active = True

    def __init__(
        self,
        port: str,
        baud: int = DEFAULT_BAUD,
        *,
        pin: int = DEFAULT_PIN,
        write_timeout: float = 1.0,
        close_timeout: float = 2.0,
    ) -> None:
        self.port = port
        self.baud = int(baud)
        self.pin = _validate_pin(pin)
        self.queued = 0
        self.dispatched = 0
        self.errors = 0
        self.dropped = 0
        self._closed = False
        self._close_timeout = float(close_timeout)
        self._in_flight: SerialPulseTransport | None = None
        self._timed_out = False
        self._timed_out_reported: set[int] = set()
        self._lock = threading.Lock()
        self._serial = _open_serial(port, self.baud, write_timeout)
        self._queue: Queue[SerialPulseTransport] = Queue(maxsize=QUEUE_MAXSIZE)
        self._reports: Queue[DeliveryReport] = Queue()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._write_loop, name="bcimi-reward-serial", daemon=True
        )
        self._thread.start()
        logger.info(
            "reward serial port {} open at {} baud (timed TTL pin {})",
            port,
            self.baud,
            self.pin,
        )

    def validate(self, magnitude: float) -> None:
        _validate_magnitude(
            magnitude,
            self.capabilities.min_magnitude,
            self.capabilities.max_magnitude,
            self.capabilities.unit,
        )

    def encode(self, magnitude: float, *, reward_id: int = 0) -> EncodedReward:
        self.validate(magnitude)
        duration_ms = max(1, int(round(float(magnitude))))
        packet = encode_timed_ttl(self.pin, duration_ms)
        wire = format_packet(packet)
        return EncodedReward(
            transport=SerialPulseTransport(
                reward_id=reward_id,
                packet=packet,
                pin=self.pin,
                duration_ms=duration_ms,
            ),
            audit=RewardAudit(
                payload={
                    "pin": self.pin,
                    "duration_ms": duration_ms,
                },
                wire=wire,
                description=f"timed_ttl pin={self.pin} duration={duration_ms}ms",
                schema="timed_ttl/v1",
            ),
        )

    def deliver(self, transport: object) -> DeliveryStatus:
        if not isinstance(transport, SerialPulseTransport):
            raise TypeError("serial backend received an invalid transport")
        if self._closed:
            raise RuntimeError("reward serial backend is closed")
        queued = replace(transport, enqueued_at=time.perf_counter())
        try:
            self._queue.put_nowait(queued)
        except Full:
            with self._lock:
                self.dropped += 1
            logger.error(
                "reward queue is full; dropped {}",
                format_packet(transport.packet),
            )
            return DeliveryStatus.DROPPED
        with self._lock:
            self.queued += 1
        logger.debug(
            "[reward:serial] queued {} (pin={}, duration={}ms)",
            format_packet(transport.packet),
            transport.pin,
            transport.duration_ms,
        )
        return DeliveryStatus.QUEUED

    def poll(self) -> list[DeliveryReport]:
        reports: list[DeliveryReport] = []
        while True:
            try:
                reports.append(self._reports.get_nowait())
            except Empty:
                break
        return reports

    def _report(
        self,
        status: DeliveryStatus,
        error: str | None = None,
        *,
        reward_id: int = 0,
        latency_ms: float | None = None,
    ) -> None:
        self._reports.put(
            DeliveryReport(
                status=status,
                device_id=self.device_id,
                error=error,
                latency_ms=latency_ms,
                utc=_utc_now(),
                reward_id=reward_id,
            )
        )

    def _write_loop(self) -> None:
        while True:
            try:
                command = self._queue.get(timeout=0.1)
            except Empty:
                if self._stop.is_set():
                    break
                continue
            with self._lock:
                self._in_flight = command
            try:
                self._serial.write(command.packet)
                self._serial.flush()
            except Exception as exc:  # noqa: BLE001 - never kill the session
                latency_ms = _elapsed_ms(command.enqueued_at)
                with self._lock:
                    self._in_flight = None
                    timed_out = self._timed_out
                    already = command.reward_id in self._timed_out_reported
                    if timed_out and not already:
                        self._timed_out_reported.add(command.reward_id)
                        self.errors += 1
                    if not timed_out:
                        self.errors += 1
                if timed_out:
                    if not already:
                        self._report(
                            DeliveryStatus.ERROR,
                            "backend close timeout; delivery unknown",
                            reward_id=command.reward_id,
                            latency_ms=latency_ms,
                        )
                else:
                    self._report(
                        DeliveryStatus.ERROR,
                        f"{type(exc).__name__}: {exc}",
                        reward_id=command.reward_id,
                        latency_ms=latency_ms,
                    )
                    logger.error(
                        "could not send reward {}: {}",
                        format_packet(command.packet),
                        exc,
                    )
            else:
                latency_ms = _elapsed_ms(command.enqueued_at)
                with self._lock:
                    self._in_flight = None
                    timed_out = self._timed_out
                    already = command.reward_id in self._timed_out_reported
                    if timed_out and not already:
                        self._timed_out_reported.add(command.reward_id)
                        self.errors += 1
                    if not timed_out:
                        self.dispatched += 1
                if timed_out:
                    if not already:
                        self._report(
                            DeliveryStatus.ERROR,
                            "backend close timeout; delivery unknown",
                            reward_id=command.reward_id,
                            latency_ms=latency_ms,
                        )
                else:
                    self._report(
                        DeliveryStatus.DISPATCHED,
                        reward_id=command.reward_id,
                        latency_ms=latency_ms,
                    )

    def _drop_remaining(self) -> None:
        while True:
            try:
                command = self._queue.get_nowait()
            except Empty:
                return
            with self._lock:
                self.dropped += 1
            self._report(
                DeliveryStatus.DROPPED,
                "queue closed before send",
                reward_id=command.reward_id,
            )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=self._close_timeout)
        timed_out = self._thread.is_alive()
        in_flight: SerialPulseTransport | None = None
        report_timeout = False
        if timed_out:
            with self._lock:
                self._timed_out = True
                in_flight = self._in_flight
                if (
                    in_flight is not None
                    and in_flight.reward_id not in self._timed_out_reported
                ):
                    self._timed_out_reported.add(in_flight.reward_id)
                    self.errors += 1
                    report_timeout = True
        self._drop_remaining()
        if in_flight is not None and report_timeout:
            self._report(
                DeliveryStatus.ERROR,
                "backend close timeout; delivery unknown",
                reward_id=in_flight.reward_id,
                latency_ms=_elapsed_ms(in_flight.enqueued_at),
            )
        try:
            self._serial.close()
        except Exception as exc:  # noqa: BLE001 - teardown must not fail
            logger.debug("could not close the reward port: {}", exc)


BackendFactory = Callable[[Any, dict[str, Any], Path | None], RewardBackend]
_REGISTRY: dict[str, tuple[RewardCapabilities, BackendFactory]] = {}


def register_backend(
    kind: str,
    capabilities: RewardCapabilities,
    factory: BackendFactory,
) -> None:
    _REGISTRY[kind] = (capabilities, factory)


def reward_devices() -> tuple[str, ...]:
    return tuple(_REGISTRY)


def reward_units() -> tuple[str, ...]:
    seen: list[str] = []
    for capabilities, _factory in _REGISTRY.values():
        if capabilities.unit not in seen:
            seen.append(capabilities.unit)
    return tuple(seen)


def reward_capabilities(kind: str) -> RewardCapabilities:
    try:
        return _REGISTRY[kind][0]
    except KeyError:
        raise ValueError(f"unknown reward device: {kind!r}") from None


def reward_config_fields(kind: str) -> tuple[DeviceConfigField, ...]:
    return reward_capabilities(kind).config_fields


def reward_device_schemas() -> dict[str, dict[str, Any]]:
    """Capabilities and device-config form fields for the web panel."""
    return {
        kind: capabilities.to_dict()
        for kind, (capabilities, _factory) in _REGISTRY.items()
    }


def reward_form_schemas() -> dict[str, dict[str, Any]]:
    """Resolved experiment-form schema for every registered reward device.

    The web panel renders these fields directly; it does not hard-code a
    device's unit or magnitude range.
    """
    forms: dict[str, dict[str, Any]] = {}
    for kind, (capabilities, _factory) in _REGISTRY.items():
        default = capabilities.default_magnitude
        if default is None:
            default = (
                capabilities.min_magnitude
                if capabilities.max_magnitude > capabilities.min_magnitude
                else 0.0
            )
        forms[kind] = {
            "kind": kind,
            "unit": capabilities.unit,
            "magnitude": {
                "label": "奖励强度",
                "type": "float",
                "min": capabilities.min_magnitude,
                "max": capabilities.max_magnitude,
                "step": capabilities.magnitude_step,
                "default": default,
            },
            "config_fields": [
                field.to_dict() for field in capabilities.config_fields
            ],
        }
    return forms


def validate_reward_selection(kind: str, unit: str, magnitude: float) -> None:
    """Validate the experiment-level unit/magnitude against the chosen device."""
    capabilities = reward_capabilities(kind)
    if not capabilities.kind == "off":
        if str(unit) != capabilities.unit:
            raise ValueError(
                f"reward_unit {unit!r} is not supported by device {kind!r} "
                f"(unit {capabilities.unit!r})"
            )
        value = float(magnitude)
        if not capabilities.min_magnitude <= value <= capabilities.max_magnitude:
            raise ValueError(
                f"reward_magnitude {value:g} is outside "
                f"[{capabilities.min_magnitude:g}, "
                f"{capabilities.max_magnitude:g}] for {kind!r}"
            )


def _coerce_field(field: DeviceConfigField, value: object) -> object:
    if field.type == "int":
        try:
            result: object = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field.name} must be an integer") from exc
    elif field.type == "float":
        try:
            result = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field.name} must be a number") from exc
    elif field.type == "bool":
        if isinstance(value, bool):
            result = value
        elif isinstance(value, str):
            result = value.strip().lower() in ("1", "true", "yes", "on")
        else:
            result = bool(value)
    else:
        result = str(value)
        if field.type == "choice" and field.options and result not in field.options:
            raise ValueError(
                f"{field.name} must be one of {field.options}; got {result!r}"
            )
    if isinstance(result, (int, float)) and not isinstance(result, bool):
        if field.min is not None and result < field.min:
            raise ValueError(f"{field.name} must be >= {field.min:g}")
        if field.max is not None and result > field.max:
            raise ValueError(f"{field.name} must be <= {field.max:g}")
    return result


def validate_device_config(kind: str, values: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate and fill defaults for one selected device's private settings."""
    fields = reward_config_fields(kind)
    supplied = dict(values or {})
    known = {field.name for field in fields}
    unknown = sorted(set(supplied) - known)
    if unknown:
        raise ValueError(
            f"reward device {kind!r} does not accept configuration key(s): "
            f"{', '.join(unknown)}"
        )
    result: dict[str, Any] = {}
    for field in fields:
        if field.name in supplied:
            value = supplied[field.name]
        elif field.default is not None:
            value = field.default
        else:
            raise ValueError(f"reward device {kind!r} requires {field.name!r}")
        result[field.name] = _coerce_field(field, value)
    return result


def _build_serial(config: Any, device_config: dict[str, Any], directory: Path | None) -> RewardBackend:
    port = str(device_config["reward_port"])
    baud = int(device_config["reward_baud"])
    pin = int(device_config["reward_pin"])
    try:
        return SerialRewardBackend(port, baud, pin=pin)
    except Exception as exc:  # noqa: BLE001 - report, but never silently degrade
        logger.error("reward serial port {} unavailable: {}", port, exc)
        raise RuntimeError(f"无法打开奖励串口 {port}: {exc}") from exc


def _build_test(config: Any, device_config: dict[str, Any], directory: Path | None) -> RewardBackend:
    return DryRunRewardBackend(
        directory, pin=int(getattr(config, "reward_pin", DEFAULT_PIN))
    )


def _build_off(config: Any, device_config: dict[str, Any], directory: Path | None) -> RewardBackend:
    return OffRewardBackend()


register_backend("serial", SerialRewardBackend.capabilities, _build_serial)
register_backend("test", DryRunRewardBackend.capabilities, _build_test)
register_backend("off", OffRewardBackend.capabilities, _build_off)


def device_config_defaults(config: Any) -> dict[str, Any]:
    """Resolve legacy serial fields into the generic device-config mapping."""
    raw = dict(getattr(config, "reward_device_config", None) or {})
    if getattr(config, "reward", None) == "serial":
        raw = {
            "reward_port": getattr(config, "reward_port", "COM3"),
            "reward_baud": getattr(config, "reward_baud", DEFAULT_BAUD),
            "reward_pin": getattr(config, "reward_pin", DEFAULT_PIN),
            **raw,
        }
    return raw


def build_reward_backend(
    config: Any,
    directory: Path | None = None,
) -> RewardBackend:
    """Build the one session-owned backend selected by the configuration."""
    kind = getattr(config, "reward", "off")
    entry = _REGISTRY.get(kind)
    if entry is None:
        raise ValueError(f"unknown reward device: {kind!r}")
    _, factory = entry
    device_config = validate_device_config(kind, device_config_defaults(config))
    return factory(config, device_config, directory)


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
