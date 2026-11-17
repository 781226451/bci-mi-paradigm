"""Paradigm registry.

One module per paradigm, imported lazily so that ``bcimi --version`` and the
help text never touch PsychoPy.  The first paradigm of the project is the
web-grid target-selection task; a second one only needs a package that exposes
a :class:`~bci_mi_paradigm.core.paradigm.Paradigm` as ``PARADIGM`` and an entry
in :data:`_MODULES`.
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


def get_paradigm(name: str | None = None) -> Paradigm:
    """Return the paradigm registered under ``name`` (default: the first one)."""
    key = normalise(name or DEFAULT_PARADIGM)
    try:
        module_name = _MODULES[key]
    except KeyError:
        raise ValueError(
            f"unknown paradigm {name!r}; choose from {', '.join(_MODULES)}"
        ) from None
    module = importlib.import_module(module_name)
    return module.PARADIGM
