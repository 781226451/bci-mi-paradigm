"""Headless reward-device capabilities and their device-family description.

A reward device declares its physical unit and magnitude range, its private
parameters (as :class:`~.params.Param`) and an optional pure validator.  The
backends that actually talk to hardware live in :mod:`bci_mi_paradigm.reward`;
this module only holds the data the resolver, the CLI and the web panel need.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, TypeAlias

from .config import normalize_config_text, validate_finite_number
from .devices import DeviceFamily, DeviceSpec
from .params import HOST, ConfigError, Form, Param
from .settings import (
    MAX_REWARD_MAGNITUDE,
    MAX_REWARD_PIN,
    MIN_REWARD_MAGNITUDE,
    MIN_REWARD_PIN,
    REWARD_UNIT,
)

DEFAULT_BAUD = 115200
DEFAULT_PIN = 13


@dataclass(frozen=True, slots=True)
class ResolvedRewardConfig:
    """The normalized inputs to a device's pure configuration validator."""

    kind: str
    unit: str
    magnitude: float
    device_settings: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class RewardCapabilities:
    """Semantics shared by every device of one kind."""

    kind: str
    unit: str
    min_magnitude: float
    max_magnitude: float
    supports_ack: bool = False
    async_delivery: bool = False
    params: tuple[Param, ...] = ()
    magnitude_step: float = 1.0
    default_magnitude: float | None = None
    active: bool = True
    label: str = ""
    summary: Mapping[str, str] = field(default_factory=dict)
    validate_config: Callable[[ResolvedRewardConfig], None] | None = field(
        default=None, repr=False
    )

    @property
    def resolved_default_magnitude(self) -> float:
        if self.default_magnitude is None:
            return self.min_magnitude
        return self.default_magnitude

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "label": self.label or self.kind,
            "unit": self.unit,
            "min_magnitude": self.min_magnitude,
            "max_magnitude": self.max_magnitude,
            "supports_ack": self.supports_ack,
            "async_delivery": self.async_delivery,
            "params": [item.to_schema() for item in self.params],
            "magnitude_step": self.magnitude_step,
            "default_magnitude": self.resolved_default_magnitude,
            "active": self.active,
        }


def _validate_serial(selection: ResolvedRewardConfig) -> None:
    if not str(selection.device_settings.get("port", "")).strip():
        raise ConfigError(
            "must not be empty when reward = 'serial'", path="reward_devices.serial.port"
        )


SERIAL_CAPABILITIES = RewardCapabilities(
    "serial",
    REWARD_UNIT,
    MIN_REWARD_MAGNITUDE,
    MAX_REWARD_MAGNITUDE,
    async_delivery=True,
    default_magnitude=50.0,
    label="串口定时 TTL",
    summary={"zh": "奖励：串口 {port}", "en": "Reward: serial {port}"},
    params=(
        Param(
            "port", "serial_port", "COM3", HOST,
            form=Form("串口", hint="运行时打开，实验结束关闭"),
            help="reward serial port",
        ),
        Param(
            "baud", "int", DEFAULT_BAUD, HOST, min=300, max=2_000_000,
            form=Form("波特率"), help="reward serial baud rate",
        ),
        Param(
            "pin", "int", DEFAULT_PIN, HOST, min=MIN_REWARD_PIN, max=MAX_REWARD_PIN,
            form=Form("定时 TTL 引脚", hint="Arduino 数字引脚；默认 13"),
            help="timed-TTL output pin",
        ),
    ),
    validate_config=_validate_serial,
)

DRY_RUN_CAPABILITIES = RewardCapabilities(
    "test",
    REWARD_UNIT,
    MIN_REWARD_MAGNITUDE,
    MAX_REWARD_MAGNITUDE,
    default_magnitude=50.0,
    label="模拟（仅记录）",
    summary={"zh": "奖励：模拟发放", "en": "Reward: simulated"},
)

OFF_CAPABILITIES = RewardCapabilities(
    "off", REWARD_UNIT, 0.0, 0.0, default_magnitude=0.0, active=False,
    label="关闭",
    summary={"zh": "奖励：关闭", "en": "Reward: off"},
)

RewardSchemas: TypeAlias = Mapping[str, RewardCapabilities]
BUILTIN_REWARD_SCHEMAS: RewardSchemas = MappingProxyType({
    capabilities.kind: capabilities
    for capabilities in (SERIAL_CAPABILITIES, DRY_RUN_CAPABILITIES, OFF_CAPABILITIES)
})


def validate_reward_capabilities(
    kind: str, capabilities: RewardCapabilities
) -> RewardCapabilities:
    """Validate and normalize a registration's data without publishing it."""
    try:
        if not isinstance(capabilities, RewardCapabilities):
            raise ValueError("capabilities must be RewardCapabilities")
        if normalize_config_text(kind, "kind") != kind or kind != capabilities.kind:
            raise ValueError("kind must match the registered device name")
        if normalize_config_text(capabilities.unit, "unit") != capabilities.unit:
            raise ValueError("unit must be a nonempty string without surrounding whitespace")
        for name in ("active", "async_delivery", "supports_ack"):
            if not isinstance(getattr(capabilities, name), bool):
                raise ValueError(f"{name} must be a boolean")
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

        validator = capabilities.validate_config
        if validator is not None and (
            not callable(validator)
            or inspect.iscoroutinefunction(validator)
            or inspect.iscoroutinefunction(getattr(validator, "__call__", None))
        ):
            raise ValueError("validate_config must be a synchronous callable")
        if not isinstance(capabilities.params, tuple) or any(
            not isinstance(item, Param) for item in capabilities.params
        ):
            raise ValueError("params must be a tuple of Param")
        validated = replace(capabilities, summary=MappingProxyType(dict(capabilities.summary)))
        # Building the spec checks parameter names, scopes and duplicates.
        reward_device_spec(validated)
        json.dumps(validated.to_dict(), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid reward device {kind!r}: {exc}") from exc
    return validated


def reward_capabilities(
    kind: str, schemas: RewardSchemas = BUILTIN_REWARD_SCHEMAS
) -> RewardCapabilities:
    try:
        return schemas[kind]
    except KeyError:
        raise ValueError(f"unknown reward device: {kind!r}") from None


def reward_devices(schemas: RewardSchemas = BUILTIN_REWARD_SCHEMAS) -> tuple[str, ...]:
    return tuple(schemas)


def validate_reward_magnitude(capabilities: RewardCapabilities, magnitude: object) -> float:
    """Check a magnitude against an active device; inactive devices only need a finite number."""
    value = validate_finite_number(magnitude, "reward_magnitude")
    if capabilities.active and not (
        capabilities.min_magnitude <= value <= capabilities.max_magnitude
    ):
        raise ValueError(
            f"reward_magnitude {value:g} is outside "
            f"[{capabilities.min_magnitude:g}, {capabilities.max_magnitude:g}] "
            f"for reward device {capabilities.kind!r}"
        )
    return value


def reward_device_spec(capabilities: RewardCapabilities) -> DeviceSpec:
    """The device-family entry of one reward device."""

    def validate(params: Mapping[str, Any], config: Any) -> None:
        magnitude = float(config.reward_magnitude)
        if capabilities.active and not (
            capabilities.min_magnitude <= magnitude <= capabilities.max_magnitude
        ):
            raise ConfigError(
                f"{magnitude:g} is outside [{capabilities.min_magnitude:g}, "
                f"{capabilities.max_magnitude:g}] for reward device {capabilities.kind!r}",
                path="reward_magnitude",
            )
        if capabilities.validate_config is None:
            return
        result = capabilities.validate_config(
            ResolvedRewardConfig(
                kind=capabilities.kind,
                unit=capabilities.unit,
                magnitude=magnitude,
                device_settings=MappingProxyType(dict(params)),
            )
        )
        if inspect.iscoroutine(result):
            result.close()
        if result is not None:
            raise TypeError(
                f"reward device {capabilities.kind!r} validate_config must return None"
            )

    return DeviceSpec(
        kind=capabilities.kind,
        params=capabilities.params,
        label=capabilities.label or capabilities.kind,
        summary=capabilities.summary,
        validate=validate,
        selection_defaults={"reward_magnitude": capabilities.resolved_default_magnitude},
        info={
            "unit": capabilities.unit,
            "min_magnitude": capabilities.min_magnitude,
            "max_magnitude": capabilities.max_magnitude,
            "magnitude_step": capabilities.magnitude_step,
            "default_magnitude": capabilities.resolved_default_magnitude,
            "active": capabilities.active,
            "supports_ack": capabilities.supports_ack,
            "async_delivery": capabilities.async_delivery,
        },
    )


def reward_family(schemas: RewardSchemas = BUILTIN_REWARD_SCHEMAS) -> DeviceFamily:
    return DeviceFamily(
        "reward",
        {kind: reward_device_spec(capabilities) for kind, capabilities in schemas.items()},
        label="奖励设备",
    )
