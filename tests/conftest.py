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
from bci_mi_paradigm.panel import PanelServer
from bci_mi_paradigm.panel.schema import config_payload
from bci_mi_paradigm.app.station import Station


def make_resolved(paradigm: str = "web_grid", **overrides: Any) -> ResolvedConfig:
    """A resolved configuration; ``overrides`` act like command-line flags.

    Device parameters are given as nested mappings, e.g.
    ``input_devices={"joystick": {"port": "COM4"}}``.
    """
    return resolve_defaults(paradigm, overrides, families=build_device_families())


def make_config(paradigm: str = "web_grid", **overrides: Any) -> BaseConfig:
    return make_resolved(paradigm, **overrides).config


class StationHarness(Station):
    """An in-memory station with a listener created only by HTTP tests."""

    def __init__(self, *, host: str = "127.0.0.1", **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._test_host = host
        self._panel = None

    @property
    def panel(self) -> PanelServer:
        if self._panel is None:
            self._panel = PanelServer(self, self._test_host, 0)
        return self._panel

    def config_payload(self):
        return config_payload(self)

    def import_config(self, filename, data):
        return {**super().import_config(filename, data), "config": config_payload(self)}

    def reset_draft(self):
        super().reset_draft()
        return config_payload(self)

    def close(self) -> None:
        try:
            super().close()
        finally:
            if self._panel is not None:
                self._panel.close()


def make_station(paradigm: str = "web_grid", host: str = "127.0.0.1", **kwargs: Any):
    base = kwargs.pop("base", None) or make_resolved(paradigm)
    return StationHarness(
        host=host, base=base, families=build_device_families(), **kwargs,
    )


def queue_run(station: Any, resolved: ResolvedConfig | None = None, source: str = "test") -> str:
    if resolved is None:
        return station.start({}, manual=source != "cli")["run_id"]
    station._check_stream_metadata(resolved)
    _, version = station.controller._draft_state()
    return station.controller.submit(resolved, source, version)


def begin_run(station: Any, resolved: Any = None, source: str = "test") -> str:
    queue_run(station, resolved, source)
    request = station.controller.acquire()
    assert request is not None
    return request[2]
