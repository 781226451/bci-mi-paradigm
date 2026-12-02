"""Device families: one selection field plus per-device private parameters.

Input sources and reward devices are both *device families*.  A family has a
selection field on the configuration (``input``, ``reward``) and a field
holding the private parameters of every configured device
(``input_devices``, ``reward_devices``)::

    input = "joystick"

    [input_devices.joystick]
    port = "COM4"

The core does not import the registries (``velocity_inputs`` and ``reward``
sit above it); the application layer builds :class:`DeviceFamilies` from them
and passes it to the resolver, the CLI and the web panel.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from .params import DEVICE, ConfigError, Param, section_field

_NAME = r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*"

DeviceValidator = Callable[[Mapping[str, Any], Any], None]
"""``validate(params, config)``: raise ``ValueError`` for an unusable selection."""


@dataclass(frozen=True)
class DeviceSpec:
    """One registered device: its private parameters and selection rules."""

    kind: str
    params: tuple[Param, ...] = ()
    label: str = ""
    summary: Mapping[str, str] = field(default_factory=dict)  # language -> template
    validate: DeviceValidator | None = field(default=None, repr=False, compare=False)
    # Defaults of configuration fields that depend on the selected device
    # (the reward magnitude); applied when no layer set the field.
    selection_defaults: Mapping[str, Any] = field(default_factory=dict)
    # Family-specific description for the web panel (reward capabilities ...).
    info: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Single underscores only: names become flags (``_`` -> ``-``) and
        # ``__`` separates the parts of internal keys.
        if not re.fullmatch(_NAME, self.kind):
            raise ValueError(f"invalid device name {self.kind!r}")
        names: set[str] = set()
        for item in self.params:
            if not isinstance(item, Param):
                raise TypeError(f"device {self.kind!r}: params must be Param values")
            if item.scope != DEVICE:
                raise ValueError(f"device {self.kind!r}: {item.name} must use the device scope")
            if item.family is not None:
                raise ValueError(f"device {self.kind!r}: {item.name} cannot select a device")
            if not re.fullmatch(_NAME, item.name):
                raise ValueError(f"device {self.kind!r}: invalid parameter name {item.name!r}")
            if item.name in names:
                raise ValueError(f"device {self.kind!r}: duplicate parameter {item.name!r}")
            names.add(item.name)
        if self.validate is not None and not callable(self.validate):
            raise TypeError(f"device {self.kind!r}: validate must be callable")
        object.__setattr__(self, "summary", MappingProxyType(dict(self.summary)))
        object.__setattr__(
            self, "selection_defaults", MappingProxyType(dict(self.selection_defaults))
        )
        object.__setattr__(self, "info", MappingProxyType(dict(self.info)))

    @property
    def param_map(self) -> Mapping[str, Param]:
        return {item.name: item for item in self.params}

    def describe(self, params: Mapping[str, Any], language: str) -> str:
        """Human-readable one-liner, e.g. ``输入：串口摇杆（COM4）``."""
        template = self.summary.get(language) or self.summary.get("en") or self.label
        try:
            return template.format(**params)
        except (KeyError, IndexError, ValueError):
            return template

    def to_schema(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "label": self.label or self.kind,
            "params": [item.to_schema() for item in self.params],
            "selection_defaults": dict(self.selection_defaults),
            "info": dict(self.info),
        }


@dataclass(frozen=True)
class DeviceFamily:
    """All registered devices of one family (``input`` or ``reward``)."""

    name: str
    devices: Mapping[str, DeviceSpec]
    label: str = ""

    def __post_init__(self) -> None:
        for kind, spec in self.devices.items():
            if kind != spec.kind:
                raise ValueError(f"{self.name}: device {kind!r} is registered as {spec.kind!r}")
        if not self.devices:
            raise ValueError(f"device family {self.name!r} has no devices")
        # Each parameter becomes ``--<family>-<device>-<parameter>``; two
        # devices must not produce the same flag (``ttl_box`` + ``pin`` and
        # ``ttl`` + ``box_pin`` would).
        seen: dict[str, str] = {}
        for kind, spec in self.devices.items():
            for item in spec.params:
                key = f"{kind}_{item.name}"
                owner = seen.setdefault(key, f"{kind}.{item.name}")
                if owner != f"{kind}.{item.name}":
                    raise ValueError(
                        f"{self.name} devices {owner} and {kind}.{item.name} both "
                        f"map to --{self.name}-{key.replace('_', '-')}"
                    )
        object.__setattr__(self, "devices", MappingProxyType(dict(self.devices)))

    @property
    def select_field(self) -> str:
        return self.name

    @property
    def section_field(self) -> str:
        return section_field(self.name)

    def kinds(self) -> tuple[str, ...]:
        return tuple(self.devices)

    def spec(
        self, kind: str, *, origin: str | None = None, path: str | None = None
    ) -> DeviceSpec:
        try:
            return self.devices[kind]
        except KeyError:
            raise ConfigError(
                f"unknown {self.name} device {kind!r}; choose from {list(self.devices)}",
                path=path or self.select_field,
                origin=origin,
            ) from None

    def to_schema(self) -> dict[str, Any]:
        return {
            "family": self.name,
            "label": self.label or self.name,
            "devices": {kind: spec.to_schema() for kind, spec in self.devices.items()},
        }


@dataclass(frozen=True)
class DeviceFamilies:
    """The device families available to one application run."""

    families: Mapping[str, DeviceFamily]

    def __post_init__(self) -> None:
        for name, family in self.families.items():
            if name != family.name:
                raise ValueError(f"family {name!r} is registered as {family.name!r}")
        object.__setattr__(self, "families", MappingProxyType(dict(self.families)))

    def __getitem__(self, name: str) -> DeviceFamily:
        try:
            return self.families[name]
        except KeyError:
            raise KeyError(f"device family {name!r} is not available") from None

    def __iter__(self):
        return iter(self.families.values())

    def require(self, names: tuple[str, ...]) -> None:
        missing = [name for name in names if name not in self.families]
        if missing:
            raise ValueError(f"device families missing: {', '.join(missing)}")

    def to_schema(self) -> dict[str, Any]:
        return {name: family.to_schema() for name, family in self.families.items()}
