"""Headless reward configuration and device capability registry."""

from __future__ import annotations

import inspect
import json
import math
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, TypeAlias, TypeVar

from .config import (
    BaseConfig,
    normalize_config_text,
    parse_config_int,
    validate_finite_number,
    validate_reward_magnitude_range,
    validate_reward_ratio,
)
from .settings import (
    MAX_REWARD_MAGNITUDE,
    MAX_REWARD_PIN,
    MIN_REWARD_MAGNITUDE,
    MIN_REWARD_PIN,
)

DEFAULT_BAUD = 115200
DEFAULT_PIN = 13
UNIT = "pulse_ms"
SERIAL_CONFIG_FIELDS = ("reward_port", "reward_baud", "reward_pin")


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
class ResolvedRewardConfig:
    """The normalized inputs to a device's pure configuration validator."""

    kind: str
    unit: str
    magnitude: float
    device_settings: Mapping[str, str | int | float | bool]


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
    active: bool = True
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
            "unit": self.unit,
            "min_magnitude": self.min_magnitude,
            "max_magnitude": self.max_magnitude,
            "supports_ack": self.supports_ack,
            "async_delivery": self.async_delivery,
            "config_fields": [field.to_dict() for field in self.config_fields],
            "magnitude_step": self.magnitude_step,
            "default_magnitude": self.default_magnitude,
            "active": self.active,
        }


SERIAL_CAPABILITIES = RewardCapabilities(
    "serial",
    UNIT,
    MIN_REWARD_MAGNITUDE,
    MAX_REWARD_MAGNITUDE,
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
            min=MIN_REWARD_PIN,
            max=MAX_REWARD_PIN,
            hint="Arduino 数字引脚；默认 13",
        ),
    ),
)

DRY_RUN_CAPABILITIES = RewardCapabilities(
    "test",
    UNIT,
    MIN_REWARD_MAGNITUDE,
    MAX_REWARD_MAGNITUDE,
    default_magnitude=50.0,
)

OFF_CAPABILITIES = RewardCapabilities(
    "off", UNIT, 0.0, 0.0, default_magnitude=0.0, active=False
)

RewardSchemas: TypeAlias = Mapping[str, RewardCapabilities]
BUILTIN_REWARD_SCHEMAS: RewardSchemas = MappingProxyType({
    capabilities.kind: capabilities
    for capabilities in (SERIAL_CAPABILITIES, DRY_RUN_CAPABILITIES, OFF_CAPABILITIES)
})


class DeviceConfigError(ValueError):
    """Device setting validation failed, optionally at a single field."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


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

        fields = _validate_config_fields(capabilities.config_fields)
        validated = replace(capabilities, config_fields=fields)
        json.dumps(validated.to_dict(), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid reward device {kind!r}: {exc}") from exc
    return validated


def reward_devices(schemas: RewardSchemas = BUILTIN_REWARD_SCHEMAS) -> tuple[str, ...]:
    return tuple(schemas)


def reward_units(schemas: RewardSchemas = BUILTIN_REWARD_SCHEMAS) -> tuple[str, ...]:
    seen: list[str] = []
    for capabilities in schemas.values():
        if capabilities.unit not in seen:
            seen.append(capabilities.unit)
    return tuple(seen)


def reward_capabilities(kind: str, schemas: RewardSchemas = BUILTIN_REWARD_SCHEMAS) -> RewardCapabilities:
    try:
        return schemas[kind]
    except KeyError:
        raise ValueError(f"unknown reward device: {kind!r}") from None


def reward_selection_defaults(
    kind: str, schemas: RewardSchemas = BUILTIN_REWARD_SCHEMAS
) -> dict[str, str | float]:
    capabilities = reward_capabilities(kind, schemas)
    return {
        "reward_unit": capabilities.unit,
        "reward_magnitude": capabilities.resolved_default_magnitude,
    }


def reward_config_fields(
    kind: str, schemas: RewardSchemas = BUILTIN_REWARD_SCHEMAS
) -> tuple[DeviceConfigField, ...]:
    return reward_capabilities(kind, schemas).config_fields


def reward_device_schemas(
    schemas: RewardSchemas = BUILTIN_REWARD_SCHEMAS,
) -> dict[str, dict[str, Any]]:
    """Capabilities and device-config form fields for the web panel."""
    return {
        kind: capabilities.to_dict()
        for kind, capabilities in schemas.items()
    }


def reward_form_schemas(
    schemas: RewardSchemas = BUILTIN_REWARD_SCHEMAS,
) -> dict[str, dict[str, Any]]:
    """Resolved experiment-form schema for every registered reward device.

    The web panel renders these fields directly; it does not hard-code a
    device's unit or magnitude range.
    """
    forms: dict[str, dict[str, Any]] = {}
    for kind, capabilities in schemas.items():
        forms[kind] = {
            "kind": kind,
            "unit": capabilities.unit,
            "magnitude": {
                "label": "奖励强度",
                "type": "float",
                "min": capabilities.min_magnitude,
                "max": capabilities.max_magnitude,
                "step": capabilities.magnitude_step,
                "default": capabilities.resolved_default_magnitude,
            },
            "config_fields": [
                field.to_dict() for field in capabilities.config_fields
            ],
        }
    return forms


def validate_reward_selection(
    kind: str, unit: str, magnitude: float, schemas: RewardSchemas = BUILTIN_REWARD_SCHEMAS
) -> None:
    """Validate the experiment-level unit/magnitude against the chosen device."""
    capabilities = reward_capabilities(kind, schemas)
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
        if field.type == "choice" and result not in field.options:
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
        if not isinstance(field, DeviceConfigField):
            raise ValueError("config_fields must contain DeviceConfigField values")
        if normalize_config_text(field.name, "field name") != field.name:
            raise ValueError("field name must not contain surrounding whitespace")
        if not isinstance(field.label, str) or not isinstance(field.hint, str):
            raise ValueError(f"{field.name} label and hint must be strings")
        if field.name in names:
            raise ValueError(f"duplicate device config field {field.name!r}")
        names.add(field.name)
        if field.type not in ("text", "int", "float", "bool", "choice", "serial_port"):
            raise ValueError(f"{field.name} has an unknown field type: {field.type!r}")
        if not isinstance(field.options, (tuple, list)) or any(
            not isinstance(option, str) for option in field.options
        ):
            raise ValueError(f"{field.name} options must be strings")
        if field.type == "choice" and (
            not field.options or len(set(field.options)) != len(field.options)
        ):
            raise ValueError(f"{field.name} must have nonempty, unique choices")
        for bound in ("min", "max", "step"):
            value = getattr(field, bound)
            if value is not None:
                validate_finite_number(value, f"{field.name}.{bound}")
        if field.min is not None and field.max is not None and field.min > field.max:
            raise ValueError(f"{field.name}.min must not exceed its max")
        if field.type == "int" and field.min is not None and field.max is not None:
            if math.ceil(field.min) > math.floor(field.max):
                raise ValueError(f"{field.name} range must contain an integer")
        if field.step is not None and field.step <= 0:
            raise ValueError(f"{field.name}.step must be positive")
        default = None if field.default is None else _coerce_field(field, field.default)
        validated.append(replace(field, default=default, options=tuple(field.options)))
    return tuple(validated)


def _check_device_config_keys(
    kind: str, values: Mapping[str, Any], fields: tuple[DeviceConfigField, ...]
) -> None:
    if any(not isinstance(name, str) for name in values):
        raise ValueError("reward_device_config keys must be strings")
    unknown = sorted(values.keys() - {field.name for field in fields})
    if unknown:
        raise ValueError(
            f"reward device {kind!r} does not accept configuration key(s): "
            f"{', '.join(unknown)}"
        )


def validate_device_config(
    kind: str,
    values: Mapping[str, Any] | None,
    schemas: RewardSchemas = BUILTIN_REWARD_SCHEMAS,
) -> dict[str, Any]:
    """Validate and fill defaults for one selected device's private settings."""
    fields = reward_config_fields(kind, schemas)
    supplied = dict(values or {})
    _check_device_config_keys(kind, supplied, fields)
    result: dict[str, Any] = {}
    for field in fields:
        if field.name in supplied:
            value = supplied[field.name]
        elif field.default is not None:
            value = field.default
        else:
            raise DeviceConfigError(f"reward device {kind!r} requires {field.name!r}", field.name)
        try:
            result[field.name] = _coerce_field(field, value)
        except ValueError as exc:
            raise DeviceConfigError(str(exc), field.name) from exc
    return result


def reward_device_configs(
    config: BaseConfig, schemas: RewardSchemas = BUILTIN_REWARD_SCHEMAS
) -> dict[str, dict[str, Any]]:
    """Read backend-keyed settings and validate ownership even for inactive devices."""
    raw = config.reward_device_config
    if not isinstance(raw, Mapping):
        raise ValueError("reward_device_config must be a table")
    sections: dict[str, dict[str, Any]] = {}
    for kind, values in raw.items():
        if not isinstance(kind, str) or not isinstance(values, Mapping):
            raise ValueError("reward_device_config must contain tables keyed by reward device")
        _check_device_config_keys(kind, values, reward_config_fields(kind, schemas))
        sections[kind] = dict(values)
    return sections


def device_config_defaults(
    kind: str, schemas: RewardSchemas = BUILTIN_REWARD_SCHEMAS
) -> dict[str, Any]:
    return {
        field.name: field.default
        for field in reward_config_fields(kind, schemas)
        if field.default is not None
    }


def validate_reward_config(
    config: BaseConfig,
    schemas: RewardSchemas = BUILTIN_REWARD_SCHEMAS,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Validate names for every device and values for the selected backend."""
    kind = config.reward
    normalize_config_text(kind, "reward device")
    normalize_config_text(config.reward_unit, "reward_unit")
    if config.reward_policy not in ("per_hit", "ratio", "none"):
        raise ValueError("reward_policy must be one of ('per_hit', 'ratio', 'none')")
    validate_reward_ratio(config.reward_ratio)
    sections = reward_device_configs(config, schemas)
    device = validate_device_config(kind, sections.get(kind), schemas)
    for device_kind, values in sections.items():
        if device_kind == kind:
            continue
        for name, value in values.items():
            try:
                json.dumps(value, allow_nan=False, default=str)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"reward_device_config.{device_kind}.{name} must be JSON-compatible and finite"
                ) from exc
    validate_reward_selection(kind, config.reward_unit, config.reward_magnitude, schemas)
    validator = reward_capabilities(kind, schemas).validate_config
    if validator is not None:
        selection = ResolvedRewardConfig(
            kind=kind,
            unit=config.reward_unit,
            magnitude=float(config.reward_magnitude),
            device_settings=MappingProxyType(device.copy()),
        )
        result = validator(selection)
        if inspect.iscoroutine(result):
            result.close()
        if result is not None:
            raise TypeError(f"reward device {kind!r} validate_config must return None")
    return sections, device


_ConfigT = TypeVar("_ConfigT", bound=BaseConfig)


def resolve_reward_config(
    config: _ConfigT,
    *,
    explicit_fields: Collection[str] | None = None,
    schemas: RewardSchemas = BUILTIN_REWARD_SCHEMAS,
) -> tuple[_ConfigT, dict[str, Any]]:
    """Resolve reward defaults and validate the selected backend before it opens."""
    kind = config.reward
    if explicit_fields is not None:
        normalize_config_text(kind, "reward device")
        defaults = reward_selection_defaults(kind, schemas)
        config = replace(
            config,
            **{name: value for name, value in defaults.items() if name not in explicit_fields},
        )
    config.validate_experiment()
    sections, device = validate_reward_config(config, schemas)
    if kind in sections:
        sections[kind] = {name: device[name] for name in sections[kind]}
    config = replace(
        config,
        reward_ratio=validate_reward_ratio(config.reward_ratio),
        reward_device_config=sections,
    )
    return config, device
