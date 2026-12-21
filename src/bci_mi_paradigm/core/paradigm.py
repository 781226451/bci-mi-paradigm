"""The paradigm contract: everything the framework needs from one experiment type.

Adding a paradigm means adding a package under :mod:`bci_mi_paradigm.paradigms`
that provides a :class:`Paradigm` implementation; the shared layers (input,
recording, reward, web panel, CLI) never import the paradigm's modules.

A paradigm owns:

* its configuration subclass (design fields on top of
  :class:`~bci_mi_paradigm.core.config.BaseConfig`, each declared once),
* the layout of its own form groups,
* the session runner and the CSV trial columns it produces.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .config import BaseConfig
from .monitor import RunStatus, SessionMonitor


@dataclass(frozen=True)
class ExperimentResult:
    status: RunStatus = "finished"
    duration_s: float | None = None
    metrics: Mapping[str, Any] = field(default_factory=dict)


@runtime_checkable
class Paradigm(Protocol):
    """One experiment type: a config subclass, a form layout and a runner."""

    name: str
    """Stable identifier used by ``--paradigm`` and in data files."""

    title: str
    """Human-readable name shown in the panel and in logs."""

    command: str
    """Console script that launches this paradigm directly (e.g. ``webgrid``)."""

    description: str
    """One paragraph for the CLI help and the panel."""

    config_class: type[BaseConfig]
    """The dataclass holding this paradigm's settings.

    Every field is declared with :func:`~bci_mi_paradigm.core.params.param`;
    the CLI flags, the web form, file scopes and value checks are generated
    from those declarations.
    """

    trial_fields: Sequence[str]
    """Extra CSV trial columns after the shared ones."""

    webui_package: str
    """Importable package whose ``static/`` directory holds this paradigm's UI.

    The shared panel serves those files at ``/``; every paradigm therefore has
    its own front end instead of sharing one page.
    """

    form_layout: Sequence[tuple[str, Sequence[str]]]
    """The paradigm's own form groups, in display order, with their fields.

    A group may list shared fields (``blocks``, ``seed`` ...) as well as the
    paradigm's design fields.  Every field with form metadata and no default
    group must appear in exactly one of these groups.
    """

    def progress(self, config: BaseConfig) -> Mapping[str, Any]:
        """Progress keys the panel shows for a run (blocks, trials, extras)."""

    def describe(self, config: BaseConfig) -> str:
        """One-line summary of the run parameters, for the log."""

    def run(
        self,
        config: BaseConfig,
        recorder: Any,
        monitor: SessionMonitor,
    ) -> ExperimentResult:
        """Run one session and return its summary."""

    def preview(self, config: BaseConfig, path: Path) -> Path:
        """Render one representative frame to ``path`` for visual QC."""
