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
import os
import struct
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from queue import Empty, Queue
from typing import Any, Protocol, TypeAlias, TypeVar

from loguru import logger

from ..core.config import (
    BaseConfig,
    normalize_config_text,
    parse_config_int,
    validate_finite_number,
    validate_reward_magnitude_range,
    validate_reward_ratio,
)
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


class DeliveryStatus(str, Enum):
    """Where one reward is in the host-side delivery pipeline."""

    QUEUED = "queued"
    DISPATCHED = "dispatched"
    SIMULATED = "simulated"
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

    def close(self) -> None:
        """Stop accepting rewards and make final delivery reports available to poll."""
        ...


def encode_timed_ttl(pin: int, duration_ms: int) -> bytes:
    """Encode one timed-TTL pulse exactly as the pump firmware expects."""
    pin = _validate_pin(pin)
    duration_ms = parse_config_int(duration_ms, "duration_ms")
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
    value = validate_finite_number(magnitude, "reward_magnitude")
    if not minimum <= value <= maximum:
        raise ValueError(
            f"reward magnitude {value:g} {unit} is outside "
            f"[{minimum:g}, {maximum:g}]"
        )


def _validate_pin(pin: int) -> int:
    value = parse_config_int(pin, "reward_pin")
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
    """Simulate reward delivery for the session journal."""

    device_id = "test"
    capabilities = RewardCapabilities(
        "test",
        UNIT,
        MIN_MAGNITUDE,
        MAX_MAGNITUDE,
        default_magnitude=50.0,
    )
    active = True

    def validate(self, magnitude: float) -> None:
        _validate_magnitude(
            magnitude,
            self.capabilities.min_magnitude,
            self.capabilities.max_magnitude,
            self.capabilities.unit,
        )

    def encode(self, magnitude: float, *, reward_id: int = 0) -> EncodedReward:
        self.validate(magnitude)
        return EncodedReward(
            transport=None,
            audit=RewardAudit(description="Simulated reward", schema="simulated/v1"),
        )

    def deliver(self, transport: object) -> DeliveryStatus:
        if transport is not None:
            raise TypeError("test backend received an invalid transport")
        return DeliveryStatus.SIMULATED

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
    _ports_lock = threading.Lock()
    _ports_in_use: set[str] = set()

    def __init__(
        self,
        port: str,
        baud: int = DEFAULT_BAUD,
        *,
        pin: int = DEFAULT_PIN,
        write_timeout: float = 1.0,
        close_timeout: float = 2.0,
        open_timeout: float = 2.0,
    ) -> None:
        port = normalize_config_text(port, "reward_port")
        self.port = port
        self.baud = parse_config_int(baud, "reward_baud")
        self.pin = _validate_pin(pin)
        self.queued = 0
        self.dispatched = 0
        self.errors = 0
        self.dropped = 0
        self._write_timeout = float(write_timeout)
        self._close_timeout = float(close_timeout)
        self._close_deadline: float | None = None
        self._in_flight: SerialPulseTransport | None = None
        self._write_started = False
        self._condition = threading.Condition()
        self._queue: deque[SerialPulseTransport] = deque()
        self._reports: Queue[DeliveryReport] = Queue()
        self._ready = threading.Event()
        self._open_error: BaseException | None = None
        self._port_key = os.path.normcase(port)
        if os.name == "nt":
            self._port_key = self._port_key.removeprefix("\\\\.\\")
        with self._ports_lock:
            if self._port_key in self._ports_in_use:
                raise OSError(f"reward serial port {port} is already in use")
            self._ports_in_use.add(self._port_key)
        self._thread = threading.Thread(
            target=self._write_loop, name="bcimi-reward-serial", daemon=True
        )
        try:
            self._thread.start()
        except BaseException:
            self._release_port()
            raise
        try:
            if not self._ready.wait(open_timeout):
                raise TimeoutError(f"timed out opening reward serial port {port}")
            if self._open_error is not None:
                raise self._open_error
        except BaseException:
            with self._condition:
                self._close_deadline = time.monotonic()
                self._condition.notify_all()
            raise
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
        return EncodedReward(
            transport=SerialPulseTransport(reward_id, packet, self.pin, duration_ms),
            audit=RewardAudit(
                payload={"pin": self.pin, "duration_ms": duration_ms},
                wire=format_packet(packet),
                description=f"timed_ttl pin={self.pin} duration={duration_ms}ms",
                schema="timed_ttl/v1",
            ),
        )

    def deliver(self, transport: object) -> DeliveryStatus:
        if not isinstance(transport, SerialPulseTransport):
            raise TypeError("serial backend received an invalid transport")
        with self._condition:
            if self._close_deadline is not None:
                raise RuntimeError("reward serial backend is closed")
            if len(self._queue) >= QUEUE_MAXSIZE:
                self.dropped += 1
            else:
                self._queue.append(replace(transport, enqueued_at=time.perf_counter()))
                self.queued += 1
                self._condition.notify()
                return DeliveryStatus.QUEUED
        logger.error("reward queue is full; dropped {}", format_packet(transport.packet))
        return DeliveryStatus.DROPPED

    def poll(self) -> list[DeliveryReport]:
        reports: list[DeliveryReport] = []
        while True:
            try:
                reports.append(self._reports.get_nowait())
            except Empty:
                break
        return reports

    def _settle(
        self,
        command: SerialPulseTransport,
        status: DeliveryStatus,
        error: str | None = None,
    ) -> None:
        """Publish a terminal report while holding the condition lock."""
        if status == DeliveryStatus.DISPATCHED:
            self.dispatched += 1
        elif status == DeliveryStatus.ERROR:
            self.errors += 1
        else:
            self.dropped += 1
        self._reports.put(
            DeliveryReport(
                status=status,
                device_id=self.device_id,
                error=error,
                latency_ms=(
                    _elapsed_ms(command.enqueued_at)
                    if status != DeliveryStatus.DROPPED
                    else None
                ),
                utc=_utc_now(),
                reward_id=command.reward_id,
            )
        )

    def _release_port(self) -> None:
        with self._ports_lock:
            self._ports_in_use.remove(self._port_key)

    def _write_loop(self) -> None:
        try:
            port = _open_serial(self.port, self.baud, self._write_timeout)
        except BaseException as exc:
            self._open_error = exc
            self._release_port()
            self._ready.set()
            return
        self._ready.set()
        try:
            while (command := self._take_next()) is not None:
                self._send(port, command)
        finally:
            try:
                port.close()
            except Exception:
                logger.exception("could not close reward port {}; keeping it reserved", self.port)
            else:
                self._release_port()

    def _deadline_passed(self) -> bool:
        return (
            self._close_deadline is not None
            and time.monotonic() >= self._close_deadline
        )

    def _take_next(self) -> SerialPulseTransport | None:
        with self._condition:
            self._condition.wait_for(
                lambda: bool(self._queue) or self._close_deadline is not None
            )
            if not self._queue or self._deadline_passed():
                return None
            self._in_flight = self._queue.popleft()
            self._write_started = False
            return self._in_flight

    def _send(self, port: Any, command: SerialPulseTransport) -> None:
        with self._condition:
            if self._in_flight is not command or self._deadline_passed():
                return
            # From this point on shutdown must treat the delivery as uncertain.
            self._write_started = True
        status = DeliveryStatus.DISPATCHED
        error = None
        try:
            if port.write(command.packet) != len(command.packet):
                raise OSError("short reward serial write; delivery unknown")
            drain_deadline = time.monotonic() + self._write_timeout
            while port.out_waiting:
                with self._condition:
                    deadline = drain_deadline
                    if self._close_deadline is not None:
                        deadline = min(deadline, self._close_deadline)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(
                            "reward serial output did not drain; delivery unknown"
                        )
                    self._condition.wait(timeout=min(remaining, 0.01))
        except Exception as exc:
            status = DeliveryStatus.ERROR
            error = f"{type(exc).__name__}: {exc}"
        with self._condition:
            if self._in_flight is not command:
                return
            if self._deadline_passed():
                status = DeliveryStatus.ERROR
                error = "backend close timeout; delivery unknown"
            self._settle(command, status, error)
            self._in_flight = None
        if error is not None:
            logger.error(
                "could not send reward {}: {}", format_packet(command.packet), error
            )

    def _drop_unsent(self, reason: str) -> None:
        if self._in_flight is not None and not self._write_started:
            self._settle(self._in_flight, DeliveryStatus.DROPPED, reason)
            self._in_flight = None
        while self._queue:
            self._settle(self._queue.popleft(), DeliveryStatus.DROPPED, reason)

    def _shutdown(self, *, drain: bool) -> None:
        with self._condition:
            if self._close_deadline is None:
                self._close_deadline = time.monotonic() + self._close_timeout
            if not drain:
                self._drop_unsent("session aborted before send")
            self._condition.notify_all()
            remaining = max(0.0, self._close_deadline - time.monotonic())
        self._thread.join(timeout=remaining)
        with self._condition:
            self._drop_unsent("queue closed before send")
            if self._in_flight is not None:
                self._settle(
                    self._in_flight,
                    DeliveryStatus.ERROR,
                    "backend close timeout; delivery unknown",
                )
                self._in_flight = None

    def close(self) -> None:
        self._shutdown(drain=True)

    def abort(self) -> None:
        self._shutdown(drain=False)


BackendFactory = Callable[[Any, dict[str, Any], Path | None], RewardBackend]
_REGISTRY: dict[str, tuple[RewardCapabilities, BackendFactory]] = {}


def register_backend(
    kind: str,
    capabilities: RewardCapabilities,
    factory: BackendFactory,
) -> None:
    try:
        if normalize_config_text(kind, "kind") != kind or kind != capabilities.kind:
            raise ValueError("kind must match the registered device name")
        if normalize_config_text(capabilities.unit, "unit") != capabilities.unit:
            raise ValueError("unit must be a nonempty string without surrounding whitespace")
        minimum = validate_finite_number(capabilities.min_magnitude, "min_magnitude")
        maximum = validate_finite_number(capabilities.max_magnitude, "max_magnitude")
        if minimum > maximum:
            raise ValueError("min_magnitude must not exceed max_magnitude")
        if validate_finite_number(capabilities.magnitude_step, "magnitude_step") <= 0:
            raise ValueError("magnitude_step must be positive")
        if capabilities.default_magnitude is not None:
            default = validate_finite_number(capabilities.default_magnitude, "default_magnitude")
            if not minimum <= default <= maximum:
                raise ValueError("default_magnitude must be within the magnitude range")

        fields = _validate_config_fields(capabilities.config_fields)
        validated = replace(capabilities, config_fields=fields)
        json.dumps(validated.to_dict(), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid reward device {kind!r}: {exc}") from exc
    _REGISTRY[kind] = (validated, factory)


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
            default = capabilities.min_magnitude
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
    if kind == "off":
        validate_finite_number(magnitude, "reward_magnitude")
        return
    if str(unit) != capabilities.unit:
        raise ValueError(
            f"reward_unit {unit!r} is not supported by device {kind!r} "
            f"(unit {capabilities.unit!r})"
        )
    validate_reward_magnitude_range(
        magnitude, capabilities.min_magnitude, capabilities.max_magnitude, kind
    )


def _coerce_field(field: DeviceConfigField, value: object) -> object:
    if field.type == "int":
        result: object = parse_config_int(value, field.name)
    elif field.type == "float":
        if isinstance(value, bool):
            raise ValueError(f"{field.name} must be a number")
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field.name} must be a number") from exc
        except OverflowError as exc:
            raise ValueError(f"{field.name} must be finite") from exc
        result = validate_finite_number(number, field.name)
    elif field.type == "serial_port":
        result = normalize_config_text(value, field.name)
    elif field.type == "bool":
        if isinstance(value, bool):
            result = value
        elif isinstance(value, int) and value in (0, 1):
            result = bool(value)
        elif isinstance(value, str):
            text = value.strip().lower()
            if text in ("1", "true", "yes", "on"):
                result = True
            elif text in ("0", "false", "no", "off"):
                result = False
            else:
                raise ValueError(f"{field.name} must be a boolean")
        else:
            raise ValueError(f"{field.name} must be a boolean")
    else:
        if not isinstance(value, str):
            raise ValueError(f"{field.name} must be a string")
        result = value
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


def _validate_config_fields(
    fields: tuple[DeviceConfigField, ...],
) -> tuple[DeviceConfigField, ...]:
    names: set[str] = set()
    validated = []
    for field in fields:
        normalize_config_text(field.name, "field name")
        if field.name in names:
            raise ValueError(f"duplicate device config field {field.name!r}")
        names.add(field.name)
        if field.type not in ("text", "int", "float", "bool", "choice", "serial_port"):
            raise ValueError(f"{field.name} has an unknown field type: {field.type!r}")
        if not isinstance(field.options, (tuple, list)) or any(
            not isinstance(option, str) for option in field.options
        ):
            raise ValueError(f"{field.name} options must be strings")
        for bound in ("min", "max", "step"):
            value = getattr(field, bound)
            if value is not None:
                validate_finite_number(value, f"{field.name}.{bound}")
        if field.min is not None and field.max is not None and field.min > field.max:
            raise ValueError(f"{field.name}.min must not exceed its max")
        if field.step is not None and field.step <= 0:
            raise ValueError(f"{field.name}.step must be positive")
        default = None if field.default is None else _coerce_field(field, field.default)
        validated.append(replace(field, default=default, options=tuple(field.options)))
    return tuple(validated)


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
    return DryRunRewardBackend()


def _build_off(config: Any, device_config: dict[str, Any], directory: Path | None) -> RewardBackend:
    return OffRewardBackend()


register_backend("serial", SerialRewardBackend.capabilities, _build_serial)
register_backend("test", DryRunRewardBackend.capabilities, _build_test)
register_backend("off", OffRewardBackend.capabilities, _build_off)


def device_config_defaults(config: Any, *, kind: str | None = None) -> dict[str, Any]:
    """Get the active device settings or the startup settings for serial."""
    configured_kind = getattr(config, "reward", None)
    kind = configured_kind if kind is None else kind
    if kind == "off":
        return {}
    raw = dict(getattr(config, "reward_device_config", None) or {})
    if kind == "serial":
        legacy = {
            "reward_port": getattr(config, "reward_port", "COM3"),
            "reward_baud": getattr(config, "reward_baud", DEFAULT_BAUD),
            "reward_pin": getattr(config, "reward_pin", DEFAULT_PIN),
        }
        if configured_kind != kind:
            raw = (
                {name: raw[name] for name in legacy if name in raw}
                if configured_kind in ("test", "off")
                else {}
            )
        return {**legacy, **raw}
    elif kind == "test":
        raw.pop("reward_port", None)
        raw.pop("reward_baud", None)
        raw.pop("reward_pin", None)
    return raw


_ConfigT = TypeVar("_ConfigT", bound=BaseConfig)


def resolve_reward_config(config: _ConfigT) -> tuple[_ConfigT, dict[str, Any]]:
    """Validate the selected device and return its settings with the normalized config."""
    normalize_config_text(config.reward, "reward device")
    if not isinstance(config.reward_device_config, Mapping):
        raise ValueError("reward_device_config must be a table")

    if config.reward == "serial":
        config = config.resolve_serial_settings()
    device = validate_device_config(config.reward, device_config_defaults(config))
    config = replace(
        config,
        reward_ratio=validate_reward_ratio(config.reward_ratio),
        reward_device_config={
            name: device.get(name, value)
            for name, value in config.reward_device_config.items()
        },
    )
    config.validate()
    validate_reward_selection(config.reward, config.reward_unit, config.reward_magnitude)
    return config, device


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
