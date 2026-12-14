"""Shared test helpers.

Components only accept configurations produced by the resolver (it fills the
selected devices' parameters and validates every value), so tests build them
with :func:`make_config` instead of calling the dataclass directly.
"""

from __future__ import annotations

from functools import partial
import json
import threading
from typing import Any
from uuid import uuid4

import pytest

from bci_mi_paradigm.app.families import build_device_families, resolve_defaults
from bci_mi_paradigm.core.config import BaseConfig
from bci_mi_paradigm.core.config_resolve import ResolvedConfig
from bci_mi_paradigm.panel import PanelServer
from bci_mi_paradigm.panel.schema import config_payload
from bci_mi_paradigm.app.station import Station
from bci_mi_paradigm.app.run_controller import RunOutcome
from bci_mi_paradigm.app.run_state import RunRequest, SessionView


class RecordingStateOutlet:
    def __init__(self, name, metadata, *, source_id):
        self.name, self.metadata, self.source_id = name, metadata, source_id
        self.owner = threading.get_ident()
        self.samples = []
        self.sent = 0
        self.closed = threading.Event()
        self.first_sample = threading.Event()

    def push(self, sample):
        assert threading.get_ident() == self.owner
        self.samples.append(json.loads(json.dumps(sample, allow_nan=False)))
        self.sent += 1
        self.first_sample.set()

    def consumers(self):
        assert threading.get_ident() == self.owner
        return 0

    def close(self):
        assert threading.get_ident() == self.owner
        self.closed.set()


@pytest.fixture
def state_outlets(monkeypatch):
    from bci_mi_paradigm.recording import lsl_state

    outlets = []

    def create(*args, **kwargs):
        outlet = RecordingStateOutlet(*args, **kwargs)
        outlets.append(outlet)
        return outlet

    publisher = partial(lsl_state.LslStatePublisher, outlet_factory=create)
    monkeypatch.setattr(lsl_state, "LslStatePublisher", publisher)
    return outlets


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
        self.base = kwargs['base']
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
    from bci_mi_paradigm.recording.stream_meta import check_state_metadata

    if resolved.config.lsl_state:
        check_state_metadata(station.paradigm, resolved.config, station.families)
    _, version, _ = station.controller.draft_state()
    request = RunRequest(
        str(uuid4()), resolved, source != "cli", resolved.config.to_dict(),
        dict(resolved.paradigm.progress(resolved.config)),
    )
    station.controller.submit(request, version, commit_draft=not station.locked)
    return request.run_id


def begin_run(station: Any, resolved: Any = None, source: str = "test") -> str:
    queue_run(station, resolved, source)
    request = station.controller.acquire()
    assert request is not None
    return request[0].run_id


def current_view(station: Station) -> SessionView:
    run = station.controller._run
    assert run is not None
    return SessionView(station.controller, run)


def finish_run(station: Station, run_id: str, status: str, *, summary=None, error=None) -> None:
    metrics = dict(summary or {})
    duration = metrics.pop("duration_s", None)
    station.controller.finish(run_id, RunOutcome(status, error, duration, metrics))
