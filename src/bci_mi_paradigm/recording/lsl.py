"""The LSL state-stream outlet plus the liblsl log settings.

liblsl prints verbose INFO lines to the console unless configured; the bundled
``lsl_api.cfg`` keeps only errors.  LSLAPICFG must be set *before* ``pylsl`` is
imported, which is why the bootstrap lives at the top of this module and every
other module imports ``pylsl`` through here.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from loguru import logger

_LSL_CFG = Path(__file__).resolve().parents[1] / "lsl_api.cfg"
if _LSL_CFG.exists():
    os.environ.setdefault("LSLAPICFG", str(_LSL_CFG))

import pylsl  # must follow the LSLAPICFG default above

__all__ = ["LslStateOutlet", "pylsl", "write_desc"]


def _desc_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def write_desc(node: Any, value: Mapping[str, Any]) -> None:
    """Write a nested mapping under an LSL XML ``node`` (e.g. ``info.desc()``).

    Mappings become child elements and scalars become text values
    (``true``/``false`` for booleans, empty for None).  Keys must be valid XML
    element names.
    """
    for key, item in value.items():
        if isinstance(item, Mapping):
            write_desc(node.append_child(str(key)), item)
        else:
            node.append_child_value(str(key), _desc_text(item))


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
            write_desc(info.desc(), metadata)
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
        logger.info("LSL state stream {!r} stopped", self.stream_name)
        self._outlet = None  # type: ignore[assignment]
