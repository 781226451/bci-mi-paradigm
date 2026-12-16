"""The web form, generated from the parameter declarations.

The page renders itself from :func:`form_schema`: ordered groups of field
descriptions plus one dialog description per device family.  Nothing here
names a field; the declarations on the configuration class and the device
registrations are the single source.

Group order: 会话 → the paradigm's own groups (its ``form_layout``) → 奖励设备 →
奖励策略 → 输入 → 显示 → LSL 状态流 (``BASE_GROUPS``).
"""

from __future__ import annotations

from typing import Any

from ..core.control import PanelControl
from ..core.devices import DeviceFamilies
from ..core.paradigm import Paradigm
from ..core.params import BOOTSTRAP, config_param_map, config_params, section_field
from ..reward.sink import serial_ports

SESSION_GROUP = "会话"
BASE_GROUPS: tuple[str, ...] = ("奖励设备", "奖励策略", "输入", "显示", "LSL 状态流")


def form_groups(paradigm: Paradigm) -> list[tuple[str, list[str]]]:
    """``(title, field names)`` in display order; checks the layout is complete."""
    params = config_params(paradigm.config_class)
    names = {item.name for item in params}
    grouped: dict[str, list[str]] = {}
    for item in params:
        if item.form is not None and item.form.group is not None:
            grouped.setdefault(item.form.group, []).append(item.name)
    placed: dict[str, str] = {
        name: title for title, members in grouped.items() for name in members
    }
    paradigm_groups: list[tuple[str, list[str]]] = []
    for title, members in paradigm.form_layout:
        if title in grouped or title == SESSION_GROUP or title in BASE_GROUPS:
            raise ValueError(f"form group {title!r} is reserved by the framework")
        for name in members:
            if name not in names:
                raise ValueError(f"form_layout lists unknown field {name!r}")
            if name in placed:
                raise ValueError(f"field {name!r} appears in two form groups")
            placed[name] = title
        paradigm_groups.append((title, list(members)))
    for item in params:
        if item.form is not None and item.name not in placed:
            raise ValueError(f"field {item.name!r} has form metadata but no form group")
    unknown_groups = set(grouped) - {SESSION_GROUP, *BASE_GROUPS}
    if unknown_groups:
        raise ValueError(f"unknown framework form group(s): {sorted(unknown_groups)}")
    ordered = [(SESSION_GROUP, grouped.get(SESSION_GROUP, []))]
    ordered += paradigm_groups
    ordered += [(title, grouped.get(title, [])) for title in BASE_GROUPS]
    return [(title, members) for title, members in ordered if members]


def form_schema(paradigm: Paradigm, families: DeviceFamilies) -> dict[str, Any]:
    """Ordered form groups and the device-family dialogs."""
    by_name = {item.name: item for item in config_params(paradigm.config_class)}
    groups = []
    for title, members in form_groups(paradigm):
        fields = []
        for name in members:
            entry = by_name[name].to_schema()
            entry["group"] = title
            if by_name[name].family is not None:
                family = families[by_name[name].family]
                entry["options"] = list(family.kinds())
                entry["family"] = family.name
            fields.append(entry)
        groups.append({"title": title, "fields": fields})
    return {"groups": groups, "devices": families.to_schema()}


def form_field_names(paradigm: Paradigm) -> list[str]:
    return [name for _, members in form_groups(paradigm) for name in members]


def config_payload(station: PanelControl, *, read_only: bool = False) -> dict[str, Any]:
    """Form schema, the draft's values and sources, and panel flags."""
    draft, busy = station.config_state()
    params = config_param_map(station.paradigm.config_class)
    config = draft.config.to_dict()
    families = [section_field(family.name) for family in station.families]
    return {
        "paradigm": {
            "name": station.paradigm.name,
            "title": station.paradigm.title,
            "description": station.paradigm.description,
        },
        "schema": form_schema(station.paradigm, station.families),
        "values": {key: value for key, value in config.items() if key not in families},
        "devices": {family.name: config[section_field(family.name)] for family in station.families},
        "sources": {path: source.text() for path, source in draft.sources.items()},
        "files": {
            key: {"path": ref.path, "sha256": ref.sha256} for key, ref in draft.files.items()
        },
        "editable": {
            name: not station.locked and params[name].scope != BOOTSTRAP
            for name in form_field_names(station.paradigm)
        },
        "locked": station.locked,
        "replay_of": (
            {
                "session_id": draft.replay_of.session_id,
                "path": draft.replay_of.path,
            }
            if draft.replay_of is not None
            else None
        ),
        "busy": busy,
        "control": station.control and not read_only,
        "options": {"serial_ports": serial_ports()},
        # The live preview card and the WHEP relay currently ship with the
        # WebGrid console; other paradigms only select a camera for recording.
        "capabilities": {"video_preview": station.paradigm.name == "web_grid"},
    }
