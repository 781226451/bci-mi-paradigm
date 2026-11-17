"""Paradigm registry.

One module per paradigm, imported lazily so that ``bcimi --version`` and the
help text never touch PsychoPy.  A paradigm package exposes a
:class:`~bci_mi_paradigm.core.paradigm.Paradigm` as ``PARADIGM``; adding one
means adding its module here and a console script to ``pyproject.toml``.
"""

from __future__ import annotations

import importlib
import re

from ..core.paradigm import Paradigm

DEFAULT_PARADIGM = "web_grid"

_MODULES: dict[str, str] = {
    "web_grid": "bci_mi_paradigm.paradigms.web_grid",
    "center_out": "bci_mi_paradigm.paradigms.center_out",
}

_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def normalise(name: str) -> str:
    """Accept ``web-grid``/``WebGrid`` style spellings for a paradigm name."""
    return _CAMEL_BOUNDARY.sub("_", name.strip()).lower().replace("-", "_")


def paradigm_names() -> tuple[str, ...]:
    """Registered paradigm names, in registration order."""
    return tuple(_MODULES)


def _module_for_command(command: str) -> str | None:
    """Map a console command (``webgrid``) to its registered module."""
    for module_name in _MODULES.values():
        paradigm = importlib.import_module(module_name).PARADIGM
        if paradigm.command == command:
            return module_name
    return None


def canonical_paradigm_name(name: str) -> str:
    """Resolve a paradigm name, alias or command to its canonical name.

    ``center-out``, ``CenterOut``, ``center_out`` and the console command
    ``centerout`` all resolve to ``center_out``.  Unknown names are returned
    normalised so argparse can report them as invalid choices.
    """
    key = normalise(name)
    if key in _MODULES:
        return key
    module_name = _module_for_command(name.strip().lower())
    if module_name is None:
        return key
    return next(key for key, value in _MODULES.items() if value == module_name)


def get_paradigm(name: str | None = None) -> Paradigm:
    """Return the paradigm registered under ``name`` (default: the first one)."""
    canonical = canonical_paradigm_name(name or DEFAULT_PARADIGM)
    try:
        module_name = _MODULES[canonical]
    except KeyError:
        choices = ", ".join(
            f"{key} ({importlib.import_module(value).PARADIGM.command})"
            for key, value in _MODULES.items()
        )
        raise ValueError(
            f"unknown paradigm {name!r}; choose from {choices}"
        ) from None
    module = importlib.import_module(module_name)
    return module.PARADIGM
