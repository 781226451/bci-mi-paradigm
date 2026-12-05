"""The bundled liblsl configuration must survive package moves."""

import os
from pathlib import Path

import bci_mi_paradigm

PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "src" / "bci_mi_paradigm"


def test_bundled_lsl_config_is_found() -> None:
    # Set by the package root, before any submodule can import pylsl.
    assert bci_mi_paradigm._LSL_CFG == PACKAGE_ROOT / "lsl_api.cfg"
    assert bci_mi_paradigm._LSL_CFG.is_file()
    assert "LSLAPICFG" in os.environ
