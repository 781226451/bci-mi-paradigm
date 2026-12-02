"""Name -> strategy registry and factory.

A velocity source registers its class together with everything the rest of the
framework needs to know about it:

* its private parameters (:class:`~bci_mi_paradigm.core.params.Param`), stored
  in ``[input_devices.<name>]`` and exposed as ``--input-<name>-<param>``;
* ``build_options(params, config)``, which turns the resolved parameters (and
  any shared setting such as ``hide_cursor``) into the strategy's options;
* a label and per-language summary used by the intro screen, the log and the
  web panel;
* an optional pure validator for the selected source.

Adding a source therefore means adding one module; neither the configuration
classes nor the runner change.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, TypeVar

from ..core.devices import DeviceFamily, DeviceSpec, DeviceValidator
from ..core.params import Param
from .base import DeviceContext, VelocitySource

_S = TypeVar("_S", bound=VelocitySource)

OptionsBuilder = Callable[[Mapping[str, Any], Any], Any]
"""``build_options(params, config)`` -> the strategy's options object."""


@dataclass(frozen=True)
class VelocitySourceRegistration:
    cls: type[VelocitySource]
    spec: DeviceSpec
    build_options: OptionsBuilder | None = field(default=None, repr=False)


_SOURCES: dict[str, VelocitySourceRegistration] = {}


def register_velocity_source(
    name: str,
    *,
    params: tuple[Param, ...] = (),
    build_options: OptionsBuilder | None = None,
    label: str = "",
    summary: Mapping[str, str] | None = None,
    validate: DeviceValidator | None = None,
):
    """Class decorator registering a strategy under ``name``."""

    key = name.strip().lower()
    if not key:
        raise ValueError("input source name must not be empty")
    spec = DeviceSpec(
        kind=key,
        params=params,
        label=label or key,
        summary=dict(summary or {}),
        validate=validate,
    )

    def _register(cls: type[_S]) -> type[_S]:
        if key in _SOURCES:
            existing = _SOURCES[key].cls
            raise ValueError(
                f"input source {key!r} is already registered by "
                f"{existing.__module__}.{existing.__qualname__}"
            )
        _SOURCES[key] = VelocitySourceRegistration(cls, spec, build_options)
        return cls

    return _register


def available_velocity_sources() -> tuple[str, ...]:
    """Names of all registered strategies, in registration order."""
    return tuple(_SOURCES)


def get_registration(name: str) -> VelocitySourceRegistration:
    key = str(name).strip().lower()
    try:
        return _SOURCES[key]
    except KeyError:
        choices = ", ".join(available_velocity_sources()) or "(none)"
        raise ValueError(
            f"unknown input source {name!r}; available: {choices}"
        ) from None


def get_velocity_source_class(name: str) -> type[VelocitySource]:
    """Return the strategy class registered under ``name``."""
    return get_registration(name).cls


def input_family() -> DeviceFamily:
    """The ``input`` device family for the resolver, CLI and panel."""
    return DeviceFamily(
        "input",
        {key: registration.spec for key, registration in _SOURCES.items()},
        label="输入设备",
    )


def input_summary(config: Any) -> str:
    """One line describing the configured input, in the session language."""
    spec = get_registration(config.input).spec
    return spec.describe(config.device("input"), config.language)


def build_velocity_options(config: Any) -> Any:
    """The selected strategy's options, built from the resolved configuration."""
    registration = get_registration(config.input)
    if registration.build_options is None:
        return None
    return registration.build_options(config.device("input"), config)


def build_velocity_source(
    name: str,
    *,
    options: Any = None,
    context: DeviceContext | None = None,
) -> VelocitySource:
    """Instantiate the strategy selected by configuration.

    ``options`` is the strategy-specific configuration object (for example
    :class:`~bci_mi_paradigm.velocity_inputs.mouse.MouseVelocityOptions`); ``context`` carries
    the shared application objects.  The factory does not open the device —
    that is the caller's explicit :meth:`VelocitySource.open` call.
    """
    return get_velocity_source_class(name)(options=options, context=context)
