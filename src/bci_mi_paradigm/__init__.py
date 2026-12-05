"""Python framework for BCI experimental paradigms.

The project ships one paradigm today, the web-grid target-selection task, and
keeps the shared layers (input, recording, reward, panel) paradigm-agnostic so
more paradigms can be added under :mod:`bci_mi_paradigm.paradigms`.
"""

import os as _os
from pathlib import Path as _Path

__version__ = "0.1.0"

__all__ = ["__version__"]

# liblsl prints verbose INFO lines to the console unless configured, and it
# reads its configuration only when pylsl is first imported.  Setting the
# default here, in the package root, puts it in place before any submodule can
# import pylsl - the panel's state stream (recording.lsl) and the LSL velocity
# input (velocity_inputs.lsl, which may not import recording) alike, with or
# without the panel.  An LSLAPICFG already in the environment wins.
_LSL_CFG = _Path(__file__).resolve().parent / "lsl_api.cfg"
if _LSL_CFG.exists():
    _os.environ.setdefault("LSLAPICFG", str(_LSL_CFG))
