"""The LSL state-stream outlet plus the liblsl log settings.

liblsl prints verbose INFO lines to the console unless configured; the bundled
``lsl_api.cfg`` keeps only errors.  LSLAPICFG must be set *before* ``pylsl`` is
imported, which is why the bootstrap lives at the top of this module and every
other module imports ``pylsl`` through here.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from loguru import logger

_LSL_CFG = Path(__file__).resolve().parents[1] / "lsl_api.cfg"
if _LSL_CFG.exists():
    os.environ.setdefault("LSLAPICFG", str(_LSL_CFG))

import pylsl  # must follow the LSLAPICFG default above

# liblsl's C API, for destroying an outlet at a known moment.  pylsl has no
# close(): its StreamOutlet calls lsl_destroy_outlet only from __del__.  Not
# public pylsl API, hence the fallback in _destroy_outlet.
_LIB_MODULE = getattr(pylsl, "lib", None)  # pylsl.lib, which holds the CDLL as .lib
_LIB = getattr(_LIB_MODULE, "lib", None)

__all__ = ["LslStateOutlet", "create_desc", "pylsl", "validate_desc"]

# Element names written from parameter names and paradigm extras.
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*")
# The sections of the state stream's ``desc``, in the order they are written.
# Keep in step with panel.stream_meta.state_metadata, which builds them (this
# layer may not import the panel); tests/test_stream_meta.py runs every
# registered paradigm through both, so a section added there but not here fails.
_REQUIRED = ("schema", "session", "condition", "state_rate")
_SECTIONS = ("schema", "session", "condition", "devices", "state_rate", "paradigm")


def _name(key: Any, path: str) -> str:
    if not isinstance(key, str) or not _NAME.fullmatch(key):
        where = f"{path}." if path else ""
        raise ValueError(f"{where}{key!r}: not a usable LSL desc element name")
    return key


def _text(value: Any, path: str) -> str:
    """A scalar as desc text: ``true``/``false``, empty for None."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return str(value)
    raise TypeError(f"{path}: not a scalar desc value ({type(value).__name__})")


def _check_section(path: str, values: Any) -> None:
    """One flat section; ``path`` (e.g. ``devices.input``) names it in errors."""
    if not isinstance(values, Mapping):
        raise TypeError(f"{path}: a section must be a mapping ({type(values).__name__})")
    for key, value in values.items():
        _name(key, path)
        _text(value, f"{path}.{key}")


def validate_desc(metadata: Mapping[str, Any]) -> None:
    """Check the state stream's metadata without writing it (no liblsl needed).

    Only the fixed layout built by :func:`panel.stream_meta.state_metadata`:
    ``schema`` and ``state_rate`` are values; ``session``, ``condition`` and
    ``paradigm`` are flat sections of scalars; ``devices`` holds one such
    section per device family.  Anything else - an unknown or missing
    section, a nested value, a list, a key that is no XML element name -
    raises ``ValueError``/``TypeError`` naming where it is.  The panel calls
    this when a run is requested, so a bad description stops the run before
    it starts (fast fail) rather than at the stream's startup step.
    """
    unknown = [key for key in metadata if key not in _SECTIONS]
    if unknown:
        raise ValueError(f"unknown state stream desc sections: {unknown}")
    missing = [key for key in _REQUIRED if key not in metadata]
    if missing:
        raise ValueError(f"missing state stream desc sections: {missing}")
    _text(metadata["schema"], "schema")
    _check_section("session", metadata["session"])
    _check_section("condition", metadata["condition"])
    devices = metadata.get("devices") or {}
    if not isinstance(devices, Mapping):
        raise TypeError("devices: must map device families to sections")
    for family, values in devices.items():
        _check_section(f"devices.{_name(family, 'devices')}", values)
    _text(metadata["state_rate"], "state_rate")
    _check_section("paradigm", metadata.get("paradigm") or {})


def _write_section(parent: Any, name: str, values: Mapping[str, Any]) -> None:
    node = parent.append_child(name)
    for key, value in values.items():
        node.append_child_value(key, _text(value, f"{name}.{key}"))


def create_desc(desc: Any, metadata: Mapping[str, Any]) -> None:
    """Write the state stream's metadata under ``desc`` (``info.desc()``).

    Validates everything first (:func:`validate_desc`), so an invalid
    description raises before anything is written.
    """
    validate_desc(metadata)
    desc.append_child_value("schema", _text(metadata["schema"], "schema"))
    _write_section(desc, "session", metadata["session"])
    _write_section(desc, "condition", metadata["condition"])
    if metadata.get("devices"):
        devices = desc.append_child("devices")
        for family, values in metadata["devices"].items():
            _write_section(devices, family, values)
    desc.append_child_value("state_rate", _text(metadata["state_rate"], "state_rate"))
    if metadata.get("paradigm"):
        _write_section(desc, "paradigm", metadata["paradigm"])


def _info(stream_name: str, stream_type: str, fmt: str, source_id: str) -> Any:
    info = pylsl.StreamInfo(
        name=stream_name,
        type=stream_type,
        channel_count=1,
        nominal_srate=0,
        channel_format=fmt,
        source_id=source_id,
    )
    desc = info.desc()
    desc.append_child_value("manufacturer", "bci-mi-paradigm")
    return info


class LslStateOutlet:
    """JSON state stream: one string channel per snapshot.

    It reports the *current* state (phase, block/trial progress, target cell,
    scores) so any LSL client can follow the paradigm.  Facts that do not change
    during the outlet's life (session, experimental condition) go once into the
    stream metadata (``desc``) instead of every sample.
    """

    def __init__(
        self,
        stream_name: str = "BcimiState",
        metadata: Mapping[str, Any] | None = None,
        source_id: str = "bcimi-state",
    ) -> None:
        # One outlet per run with its own source_id: a recorder such as
        # LabRecorder then sees each run as a new stream (with its own
        # metadata) instead of a reconnection of the previous one.
        info = _info(stream_name, "BciMiState", "string", source_id)
        if metadata:
            create_desc(info.desc(), metadata)
        self._outlet = pylsl.StreamOutlet(info)
        self.stream_name = stream_name
        self.source_id = source_id
        self.sent = 0
        logger.info("LSL state stream {!r} started (source_id {})", stream_name, source_id)

    def push(self, payload: dict[str, Any]) -> None:
        self._outlet.push_sample([json.dumps(payload, ensure_ascii=False, default=str)])
        self.sent += 1

    def consumers(self) -> int:
        try:
            return int(self._outlet.have_consumers())
        except Exception:  # noqa: BLE001 - liblsl quirk, not worth failing over
            return 0

    def close(self) -> None:
        """Destroy the outlet now: it stops being discoverable, inlets see it end.

        Closes first, then lets Python delete the object; a second call does
        nothing.  Whoever pushed a last sample should let it go out first
        (see LslStatePublisher), since destroying an outlet drops what liblsl
        has not sent yet.
        """
        outlet, self._outlet = self._outlet, None
        if outlet is None:
            return
        _destroy_outlet(outlet)
        del outlet
        logger.info("LSL state stream {!r} stopped", self.stream_name)


def _destroy_outlet(outlet: Any) -> None:
    """Call ``lsl_destroy_outlet`` and disarm pylsl's ``__del__``.

    Without the C entry point or the handle (another pylsl version) nothing is
    done here: dropping the last reference then destroys it the same way.
    """
    destroy = getattr(_LIB, "lsl_destroy_outlet", None)
    handle = getattr(outlet, "obj", None)
    if destroy is None or not handle:
        return
    destroy(handle)
    outlet.obj = ctypes.c_void_p(None)  # __del__ then destroys nothing (delete nullptr)
