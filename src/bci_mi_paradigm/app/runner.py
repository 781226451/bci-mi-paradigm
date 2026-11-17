"""Session facade: choose the paradigm and run one session.

The implementation of a paradigm lives in
:mod:`bci_mi_paradigm.paradigms.<name>.runner`; this module only resolves
``which`` paradigm runs, so the CLI and the web panel share one entry point and
never import a concrete runner themselves.
"""

from __future__ import annotations

from typing import Any

from ..core.config import BaseConfig
from ..core.paradigm import Paradigm
from ..paradigms import get_paradigm


def run_experiment(
    config: BaseConfig,
    recorder: Any,
    monitor: Any = None,
    *,
    paradigm: Paradigm | None = None,
) -> dict[str, Any]:
    """Run one session through ``paradigm`` and return its summary."""
    resolved = paradigm or get_paradigm()
    return resolved.run(config, recorder, monitor=monitor)
