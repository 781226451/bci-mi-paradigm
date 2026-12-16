"""One declaration per configuration parameter.

Every setting is declared exactly once, either as a field of a paradigm's
configuration dataclass (through :func:`param`) or as a private parameter of a
registered device (a :class:`Param` built directly).  The command line, the
web form, the file scopes and all per-value checks are generated from these
declarations, so a setting cannot be accepted by one entry point and rejected
by another.

Cross-field rules (``trial_timeout > dwell_time`` and the like) stay in the
configuration class' :meth:`validate_relations`; everything that concerns a
single value lives here.
"""

from __future__ import annotations

import dataclasses
import functools
import math
import re
import typing
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# --- file scopes: which file may contain the value ---------------------
EXPERIMENT = "experiment"
DEVICE = "device"
BOOTSTRAP = "bootstrap"
SCOPES = (EXPERIMENT, DEVICE, BOOTSTRAP)

# --- replay classes: what a replay may change ---------------------------
CONDITION = "condition"  # changes what the subject experiences: locked
HOST = "host"  # wiring, ports, stream names, process options: overridable
ARCHIVE = "archive"  # subject / session label / output directory: overridable
REPLAY_CLASSES = (CONDITION, HOST, ARCHIVE)

# --- value types --------------------------------------------------------
TYPES = ("bool", "int", "float", "str", "path", "serial_port")
_ANNOTATION_TYPES: dict[Any, str] = {
    bool: "bool",
    int: "int",
    float: "float",
    str: "str",
    Path: "path",
}

# Reusable patterns.
SAFE_LABEL = r"[A-Za-z0-9][A-Za-z0-9._-]*"
NON_BLANK = r"\S(?:.*\S)?"  # nonempty, no surrounding whitespace


class ConfigError(ValueError):
    """A configuration value was rejected.

    ``path`` is the field path (``rows``, ``input_devices.joystick.port``);
    ``origin`` names where the value came from (a file, a ``--flag`` or the
    web form).
    """

    def __init__(
        self, message: str, *, path: str | None = None, origin: str | None = None
    ) -> None:
        text = f"{path}: {message}" if path else message
        if origin:
            text = f"{text} (from {origin})"
        super().__init__(text)
        self.message = message
        self.path = path
        self.origin = origin

    @property
    def field(self) -> str | None:
        """The field path, for HTTP error payloads."""
        return self.path


@dataclass(frozen=True, slots=True)
class Form:
    """How a parameter appears in the web form or a device dialog."""

    label: str
    group: str | None = None  # None: placed by the paradigm's form_layout
    hint: str = ""
    step: float | None = None
    lookup: str | None = None  # optional query control next to the input, e.g. "camera"


@dataclass(frozen=True, slots=True)
class Param:
    """One parameter: type, default, scope, replay class and constraints."""

    name: str
    type: str
    default: Any
    replay: str
    scope: str = DEVICE
    min: float | None = None
    max: float | None = None
    pattern: str | None = None
    choices: tuple[str, ...] = ()
    family: str | None = None  # this field selects a device of that family
    form: Form | None = None
    help: str = ""
    # Exported in the LSL state-stream metadata when it is a CONDITION value;
    # False for presentation details that do not matter to the analysis.
    stream: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", self.name):
            raise ValueError(f"invalid parameter name {self.name!r}")
        if self.type not in TYPES:
            raise ValueError(f"{self.name}: unknown parameter type {self.type!r}")
        if self.replay not in REPLAY_CLASSES:
            raise ValueError(f"{self.name}: replay must be one of {REPLAY_CLASSES}")
        if self.scope not in SCOPES:
            raise ValueError(f"{self.name}: scope must be one of {SCOPES}")
        if not isinstance(self.choices, tuple) or any(
            not isinstance(choice, str) for choice in self.choices
        ):
            raise ValueError(f"{self.name}: choices must be a tuple of strings")
        for bound in (self.min, self.max):
            if bound is not None and (
                isinstance(bound, bool)
                or not isinstance(bound, (int, float))
                or not math.isfinite(bound)
            ):
                raise ValueError(f"{self.name}: bounds must be finite numbers")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError(f"{self.name}: min must not exceed max")
        if self.default is not None:
            # A declaration whose own default is invalid is a programming error.
            object.__setattr__(self, "default", self.coerce(self.default))

    # ------------------------------------------------------------------
    @property
    def required(self) -> bool:
        """A device parameter without a default must be supplied explicitly."""
        return self.default is None

    def coerce(self, value: Any, *, path: str | None = None, origin: str | None = None) -> Any:
        """Return ``value`` converted to this parameter's type, or raise."""
        where = path or self.name

        def fail(message: str) -> ConfigError:
            return ConfigError(message, path=where, origin=origin)

        kind = self.type
        if kind == "bool":
            if not isinstance(value, bool):
                raise fail(f"must be true or false, got {value!r}")
            result: Any = value
        elif kind == "int":
            if isinstance(value, bool) or not isinstance(value, int):
                raise fail(f"must be an integer, got {value!r}")
            result = value
        elif kind == "float":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise fail(f"must be a number, got {value!r}")
            try:
                result = float(value)
            except OverflowError:
                raise fail("must be finite") from None
            if not math.isfinite(result):
                raise fail("must be finite")
        elif kind == "path":
            if isinstance(value, Path):
                result = value
            elif isinstance(value, str):
                result = Path(value)
            else:
                raise fail(f"must be a path string, got {value!r}")
        else:  # str, serial_port
            if not isinstance(value, str):
                raise fail(f"must be a string, got {value!r}")
            result = value
        if kind in ("int", "float"):
            if self.min is not None and result < self.min:
                raise fail(f"must be >= {self.min:g}, got {result:g}")
            if self.max is not None and result > self.max:
                raise fail(f"must be <= {self.max:g}, got {result:g}")
        if kind == "serial_port" and result != result.strip():
            raise fail(f"{result!r} has surrounding whitespace")
        if kind in ("str", "serial_port"):
            if self.choices and result not in self.choices:
                raise fail(f"must be one of {list(self.choices)}, got {result!r}")
            if self.pattern is not None and not re.fullmatch(self.pattern, result):
                raise fail(f"{result!r} has an invalid format")
        return result

    def to_schema(self) -> dict[str, Any]:
        """JSON description used by the web form and device dialogs."""
        form = self.form or Form(self.name)
        if self.choices or self.family:
            kind = "choice"
        elif self.type in ("str", "path"):
            kind = "text"
        else:
            kind = self.type
        default = str(self.default) if isinstance(self.default, Path) else self.default
        return {
            "name": self.name,
            "label": form.label,
            "type": kind,
            "default": default,
            "min": self.min,
            "max": self.max,
            "step": form.step,
            "options": list(self.choices),
            "lookup": form.lookup,
            "hint": form.hint,
            "group": form.group,
            "scope": self.scope,
            "replay": self.replay,
        }


# ----------------------------------------------------------------------
# Configuration-class declarations
# ----------------------------------------------------------------------
_PARAM_KEY = "bcimi.param"
_DEVICES_KEY = "bcimi.devices"


def param(
    default: Any,
    *,
    scope: str,
    replay: str,
    min: float | None = None,
    max: float | None = None,
    pattern: str | None = None,
    choices: tuple[str, ...] = (),
    family: str | None = None,
    form: Form | None = None,
    help: str = "",
    stream: bool = True,
) -> Any:
    """Declare a configuration-class field; its type comes from the annotation."""
    spec = {
        "stream": stream,
        "default": default,
        "scope": scope,
        "replay": replay,
        "min": min,
        "max": max,
        "pattern": pattern,
        "choices": choices,
        "family": family,
        "form": form,
        "help": help,
    }
    return dataclasses.field(default=default, metadata={_PARAM_KEY: spec})


def device_sections(family: str) -> Any:
    """Declare the field holding every configured device of ``family``.

    The value maps a device name to its private parameters.  The field is
    named ``<family>_devices`` and selected by the field named ``<family>``.
    """
    return dataclasses.field(
        default_factory=lambda: _frozen({}),
        metadata={_DEVICES_KEY: family},
    )


@functools.cache
def config_params(config_class: type) -> tuple[Param, ...]:
    """The ordered parameters of a configuration class (device sections excluded)."""
    hints = typing.get_type_hints(config_class)
    params: list[Param] = []
    for item in dataclasses.fields(config_class):
        if _DEVICES_KEY in item.metadata:
            continue
        spec = item.metadata.get(_PARAM_KEY)
        if spec is None:
            raise TypeError(
                f"{config_class.__name__}.{item.name} is not declared with param()"
            )
        try:
            kind = _ANNOTATION_TYPES[hints[item.name]]
        except KeyError:
            raise TypeError(
                f"{config_class.__name__}.{item.name}: unsupported annotation "
                f"{hints[item.name]!r}"
            ) from None
        params.append(Param(name=item.name, type=kind, **spec))
    return tuple(params)


@functools.cache
def config_param_map(config_class: type) -> Mapping[str, Param]:
    return {item.name: item for item in config_params(config_class)}


@functools.cache
def device_families_of(config_class: type) -> tuple[str, ...]:
    """Device families a configuration class holds (``input``, ``reward``)."""
    families: list[str] = []
    for item in dataclasses.fields(config_class):
        family = item.metadata.get(_DEVICES_KEY)
        if family is not None:
            if item.name != f"{family}_devices":
                raise TypeError(f"device sections for {family!r} must be named {family}_devices")
            families.append(family)
    return tuple(families)


def section_field(family: str) -> str:
    return f"{family}_devices"


def _frozen(value: Any) -> Any:
    """Read-only deep copy of nested mappings."""
    from types import MappingProxyType

    if isinstance(value, Mapping):
        return MappingProxyType({key: _frozen(item) for key, item in value.items()})
    return value


def frozen_sections(value: Mapping[str, Mapping[str, Any]]) -> Mapping[str, Mapping[str, Any]]:
    """Read-only copy of a ``<family>_devices`` value."""
    return _frozen(value)


def plain(value: Any) -> Any:
    """Plain dicts, strings and scalars: the serialisable form of a value."""
    if isinstance(value, Mapping):
        return {str(key): plain(item) for key, item in value.items()}
    if isinstance(value, Path):
        return str(value)
    return value
