"""The paradigm contract: everything the framework needs from one experiment type.

Adding a paradigm means adding a package under :mod:`bci_mi_paradigm.paradigms`
that provides a :class:`Paradigm` implementation; the shared layers (input,
recording, reward, web panel, CLI) never import the paradigm's modules.

A paradigm owns:

* its configuration subclass (design fields on top of
  :class:`~bci_mi_paradigm.core.config.BaseConfig`),
* the field scopes and web-form fields for those settings,
* the extra command-line flags that feed them,
* the session runner and the CSV trial columns it produces.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .config import BaseConfig


@runtime_checkable
class Paradigm(Protocol):
    """One experiment type: a config subclass, a form, a CLI hook and a runner."""

    name: str
    """Stable identifier used by ``--paradigm`` and in data files."""

    title: str
    """Human-readable name shown in the panel and in logs."""

    command: str
    """Console script that launches this paradigm directly (e.g. ``webgrid``)."""

    description: str
    """One paragraph for the CLI help and the panel."""

    config_class: type[BaseConfig]
    """The dataclass holding this paradigm's settings."""

    field_scopes: Mapping[str, str]
    """Every config field mapped to its scope (bootstrap/experiment/device)."""

    config_fields: frozenset[str]
    """Keys accepted in a ``--config`` file."""

    device_fields: frozenset[str]
    """Keys accepted in a ``--device-config`` file."""

    trial_fields: Sequence[str]
    """Extra ``trials.csv`` columns this paradigm writes (after the shared ones).

    The live panel also reads two keys from these rows when they exist:
    ``outcome`` (``"hit"`` counts as a hit, anything else as a timeout) and
    ``misclicks`` (added to the running error count).
    """

    webui_package: str
    """Importable package whose ``static/`` directory holds this paradigm's UI.

    The shared panel serves those files at ``/``; every paradigm therefore has
    its own front end instead of sharing one page.
    """

    form_fields: Sequence[Mapping[str, Any]]
    """Web-panel form entries for the paradigm's own settings."""

    form_groups: Sequence[str]
    """Form group names, in display order, owned by the paradigm."""

    def add_cli_arguments(self, parser: argparse.ArgumentParser) -> None:
        """Register the paradigm's own flags on the shared parser."""

    def cli_overrides(self, args: argparse.Namespace) -> Mapping[str, Any]:
        """Translate parsed flags into config-field overrides."""

    def progress(self, config: BaseConfig) -> Mapping[str, Any]:
        """Progress keys the panel shows for a run (blocks, trials, extras)."""

    def describe(self, config: BaseConfig) -> str:
        """One-line summary of the run parameters, for the log."""

    def run(
        self,
        config: BaseConfig,
        recorder: Any,
        monitor: Any = None,
    ) -> dict[str, Any]:
        """Run one session and return its summary."""

    def preview(self, config: BaseConfig, path: Path) -> Path:
        """Render one representative frame to ``path`` for visual QC."""
