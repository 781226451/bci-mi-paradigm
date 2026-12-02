"""Shared test helpers.

Components only accept configurations produced by the resolver (it fills the
selected devices' parameters and validates every value), so tests build them
with :func:`make_config` instead of calling the dataclass directly.
"""

from __future__ import annotations

from typing import Any

from bci_mi_paradigm.app.families import build_device_families, resolve_defaults
from bci_mi_paradigm.core.config import BaseConfig
from bci_mi_paradigm.core.config_resolve import ResolvedConfig


def make_resolved(paradigm: str = "web_grid", **overrides: Any) -> ResolvedConfig:
    """A resolved configuration; ``overrides`` act like command-line flags.

    Device parameters are given as nested mappings, e.g.
    ``input_devices={"joystick": {"port": "COM4"}}``.
    """
    return resolve_defaults(paradigm, overrides, families=build_device_families())


def make_config(paradigm: str = "web_grid", **overrides: Any) -> BaseConfig:
    return make_resolved(paradigm, **overrides).config


def make_station(paradigm: str = "web_grid", host: str = "127.0.0.1", **kwargs: Any):
    """A panel on a free port whose draft is the resolved defaults."""
    from bci_mi_paradigm.panel import Station

    base = kwargs.pop("base", None) or make_resolved(paradigm)
    return Station(
        host,
        0,
        base=base,
        families=build_device_families(),
        open_browser=False,
        **kwargs,
    )


def begin_run(station: Any, resolved: Any = None, source: str = "test") -> int:
    """Start a run the way the panel's run loop does: queue, pick up, begin.

    The run becomes the draft when it is queued, exactly as for a real start.
    """
    station.request_start(resolved if resolved is not None else station.draft, source)
    request = station._next_request()  # noqa: SLF001
    assert request is not None
    return station._begin_run(*request)  # noqa: SLF001
