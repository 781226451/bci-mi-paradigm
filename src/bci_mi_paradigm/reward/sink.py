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
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from queue import Empty, Queue
from types import MappingProxyType
from typing import Any, Protocol, TypeAlias

from loguru import logger

from ..core import reward_config
from ..core.config import (
    BaseConfig,
    normalize_config_text,
    parse_config_int,
    validate_finite_number,
)
from ..core.reward_config import (
    DEFAULT_BAUD,
    DEFAULT_PIN,
    DRY_RUN_CAPABILITIES,
    OFF_CAPABILITIES,
    SERIAL_CAPABILITIES,
    UNIT as UNIT,
    DeviceConfigField as DeviceConfigField,
    RewardCapabilities,
    RewardSchemas,
    device_config_defaults as device_config_defaults,
    validate_reward_capabilities,
    validate_reward_config,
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
    capabilities = OFF_CAPABILITIES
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
    capabilities = DRY_RUN_CAPABILITIES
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
    capabilities = SERIAL_CAPABILITIES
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


BackendFactory = Callable[[BaseConfig, dict[str, Any], Path | None], RewardBackend]


@dataclass(frozen=True, slots=True)
class _BackendRegistration:
    capabilities: RewardCapabilities
    factory: BackendFactory


@dataclass(frozen=True, slots=True)
class RewardCatalog:
    """An immutable runtime snapshot exposing capabilities of complete entries."""

    _registrations: Mapping[str, _BackendRegistration]
    _schemas: RewardSchemas = field(init=False)

    def __post_init__(self) -> None:
        registrations = MappingProxyType(dict(self._registrations))
        object.__setattr__(self, "_registrations", registrations)
        object.__setattr__(self, "_schemas", MappingProxyType({
            kind: entry.capabilities for kind, entry in registrations.items()
        }))

    @property
    def schemas(self) -> RewardSchemas:
        return self._schemas

    def create(self, config: BaseConfig, directory: Path | None = None) -> RewardBackend:
        """Validate configuration, create a backend, and transfer its ownership."""
        kind = config.reward
        _, device_config = validate_reward_config(config, self.schemas)
        registration = self._registrations[kind]
        try:
            backend = registration.factory(config, device_config, directory)
        except Exception as exc:
            raise RuntimeError(f"reward device {kind!r} could not be created: {exc}") from exc
        try:
            _check_backend(backend, registration.capabilities, config.reward_magnitude)
        except BaseException as exc:
            try:
                close = getattr(backend, "close", None)
                if callable(close):
                    close()
            except Exception:
                logger.exception("could not close invalid reward backend {}", kind)
            if isinstance(exc, Exception):
                raise RuntimeError(f"reward device {kind!r} returned an invalid backend: {exc}") from exc
            raise
        return backend


def _check_backend(
    backend: RewardBackend, expected: RewardCapabilities, magnitude: float
) -> None:
    for name in ("validate", "encode", "deliver", "poll", "close"):
        if not callable(getattr(backend, name, None)):
            raise TypeError(f"backend must implement {name}()")
    normalize_config_text(getattr(backend, "device_id", None), "backend device_id")
    actual = getattr(backend, "capabilities", None)
    if not isinstance(actual, RewardCapabilities):
        raise TypeError("backend capabilities must be RewardCapabilities")
    for name in ("kind", "unit", "async_delivery", "supports_ack", "active"):
        actual_value = getattr(actual, name)
        expected_value = getattr(expected, name)
        if type(actual_value) is not type(expected_value) or actual_value != expected_value:
            raise ValueError(f"backend {name} {actual_value!r} does not match {expected_value!r}")
    if getattr(backend, "active", None) is not expected.active:
        raise ValueError(f"backend active does not match {expected.active!r}")
    if expected.active:
        backend.validate(float(magnitude))


_registrations_lock = threading.Lock()
_REGISTRATIONS: dict[str, _BackendRegistration] = {}
_current_catalog: ContextVar[RewardCatalog | None] = ContextVar("reward_catalog", default=None)


def register_backend(
    kind: str,
    capabilities: RewardCapabilities,
    factory: BackendFactory,
) -> None:
    """Register capabilities and their factory together before starting the application."""
    if not callable(factory):
        raise TypeError(f"reward device {kind!r} factory must be callable")
    validated = validate_reward_capabilities(kind, capabilities)
    with _registrations_lock:
        if kind in _REGISTRATIONS:
            raise ValueError(f"reward device {kind!r} is already registered")
        _REGISTRATIONS[kind] = _BackendRegistration(validated, factory)


def get_reward_catalog() -> RewardCatalog:
    current = _current_catalog.get()
    if current is not None:
        return current
    with _registrations_lock:
        return RewardCatalog(_REGISTRATIONS)


@contextmanager
def use_reward_catalog(catalog: RewardCatalog) -> Iterator[None]:
    """Use the application's catalog throughout a paradigm's session callback."""
    token = _current_catalog.set(catalog)
    try:
        yield
    finally:
        _current_catalog.reset(token)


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


for _capabilities, _factory in (
    (SERIAL_CAPABILITIES, _build_serial),
    (DRY_RUN_CAPABILITIES, _build_test),
    (OFF_CAPABILITIES, _build_off),
):
    register_backend(_capabilities.kind, _capabilities, _factory)


def build_reward_backend(
    config: BaseConfig,
    directory: Path | None = None,
) -> RewardBackend:
    """Build the one session-owned backend selected by the configuration."""
    return get_reward_catalog().create(config, directory)


def reward_capabilities(kind: str) -> RewardCapabilities:
    return reward_config.reward_capabilities(kind, get_reward_catalog().schemas)


def reward_devices() -> tuple[str, ...]:
    return reward_config.reward_devices(get_reward_catalog().schemas)


def reward_device_schemas() -> dict[str, dict[str, Any]]:
    return reward_config.reward_device_schemas(get_reward_catalog().schemas)


def reward_form_schemas() -> dict[str, dict[str, Any]]:
    return reward_config.reward_form_schemas(get_reward_catalog().schemas)


def validate_device_config(kind: str, values: Mapping[str, Any] | None) -> dict[str, Any]:
    return reward_config.validate_device_config(kind, values, get_reward_catalog().schemas)


def validate_reward_selection(kind: str, unit: str, magnitude: float) -> None:
    reward_config.validate_reward_selection(kind, unit, magnitude, get_reward_catalog().schemas)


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
