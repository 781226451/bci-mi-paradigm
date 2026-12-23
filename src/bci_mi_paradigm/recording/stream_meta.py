"""Stream metadata of the LSL state stream.

The state stream's outlet lives for exactly one run, so everything fixed for
that run is written once into the stream description (``StreamInfo.desc()``)
instead of being repeated in every 10 Hz sample.  LabRecorder stores it in
the XDF stream header.

The content is derived from the parameter declarations, so a paradigm gets it
without writing code: every ``CONDITION`` parameter (what the subject
experiences) is exported, plus the ``CONDITION`` parameters of each selected
device.  ``HOST`` (ports, stream names) and ``ARCHIVE`` (paths) values are left
out, and so is any parameter declared with ``stream=False`` (presentation
details such as the UI language, theme or window size). The selected display's
resolution, when available, is recorded separately. A paradigm may add
derived facts by defining the optional method
``stream_extras(config) -> Mapping``; it is looked up with ``getattr`` so it is
not part of the :class:`~bci_mi_paradigm.core.paradigm.Paradigm` protocol.

The layout is fixed and written by
:func:`bci_mi_paradigm.recording.lsl.create_desc`:
``session``, ``condition``, ``screen_resolution``, ``window``, ``layout`` and
``paradigm`` are flat mappings
of scalars (str, int, float, bool or None) whose keys are XML element names, and
``devices`` holds one such mapping per device family.  ``stream_extras`` must
return such a flat mapping too; a list or a nested value is refused.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..core.config import BaseConfig
from ..core.devices import DeviceFamilies
from ..core.paradigm import Paradigm
from ..core.params import (
    CONDITION,
    ConfigError,
    Param,
    config_param_map,
    config_params,
    device_families_of,
    plain,
)

STATE_SCHEMA = "bcimi.state/3"

__all__ = [
    "STATE_SCHEMA",
    "check_state_metadata",
    "condition_values",
    "device_condition_values",
    "state_metadata",
    "state_source_id",
]


def state_source_id(run_id: str) -> str:
    """The unique LSL source identifier of an accepted run."""
    return f"bcimi-state-{run_id}"


def _exported(item: Param) -> bool:
    return item.replay == CONDITION and item.stream


def condition_values(config: BaseConfig) -> dict[str, Any]:
    """The exported ``CONDITION`` parameters of ``config``, in declaration order."""
    return {
        item.name: plain(getattr(config, item.name))
        for item in config_params(type(config))
        if _exported(item)
    }


def device_condition_values(
    config: BaseConfig, families: DeviceFamilies
) -> dict[str, dict[str, Any]]:
    """Per family: the exported ``CONDITION`` parameters of the selected device.

    The selected device itself is already in the condition (``input``,
    ``reward``); families whose device has no such parameters are omitted.
    """
    result: dict[str, dict[str, Any]] = {}
    for family in device_families_of(type(config)):
        spec = families[family].spec(getattr(config, family))
        values = config.device(family)
        entry = {
            item.name: plain(values[item.name])
            for item in spec.params
            if _exported(item) and item.name in values
        }
        if entry:
            result[family] = entry
    return result


def state_metadata(
    paradigm: Paradigm,
    config: BaseConfig,
    families: DeviceFamilies,
    *,
    session_id: str,
    run_id: str,
    screen_resolution: tuple[int, int] | None = None,
    window: Mapping[str, Any] | None = None,
    layout: Mapping[str, int | float] | None = None,
) -> dict[str, Any]:
    """The ``desc`` content of one run's state stream."""
    meta: dict[str, Any] = {
        "schema": STATE_SCHEMA,
        "session": {
            "paradigm": paradigm.name,
            "subject": config.subject,
            "session_id": session_id,
            "run_id": run_id,
        },
        "condition": condition_values(config),
    }
    devices = device_condition_values(config, families)
    if devices:
        meta["devices"] = devices
    meta["state_rate"] = config.lsl_state_rate
    if screen_resolution is not None:
        width, height = screen_resolution
        meta["screen_resolution"] = {"width_px": width, "height_px": height}
    if window is not None:
        meta["window"] = {
            "width_px": window["width"],
            "height_px": window["height"],
            "screen": window["screen"],
            "fullscreen": window["fullscreen"],
            "origin": "window_center",
            "x_axis": "right",
            "y_axis": "up",
        }
    if layout is not None:
        meta["layout"] = dict(layout)
    extras = getattr(paradigm, "stream_extras", None)
    if callable(extras):
        meta["paradigm"] = plain(dict(extras(config)))
    return meta


def check_state_metadata(
    paradigm: Paradigm, config: BaseConfig, families: DeviceFamilies
) -> None:
    """Fail fast: refuse a run whose state-stream metadata cannot be written.

    Called when a run with ``lsl_state`` is requested, before its session
    directory exists, so a broken ``stream_extras`` or a parameter the layout
    cannot hold stops the start instead of surfacing at startup step 2 with
    the subject waiting.  The session ID is not allocated yet; it is a plain
    string in the metadata, so a placeholder checks the same layout.
    """
    from .lsl import validate_desc

    try:
        validate_desc(state_metadata(paradigm, config, families, session_id="check", run_id="check"))
    except Exception as exc:  # noqa: BLE001 - any failure here blocks the run
        form = config_param_map(type(config))["lsl_state"].form
        label = form.label if form else "lsl_state"
        raise ConfigError(
            f"LSL 流元数据无效（{type(exc).__name__}: {exc}）。"
            f"请修正范式或参数，或关闭“{label}”",
            path="lsl_state",
        ) from exc
