"""Metadata of the LSL state stream (bcimi.state/3)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from types import SimpleNamespace

import pytest

from bci_mi_paradigm.app.families import build_device_families
from bci_mi_paradigm.core.params import CONDITION, config_params
from bci_mi_paradigm.recording.stream_meta import STATE_SCHEMA, state_metadata
from bci_mi_paradigm.paradigms import get_paradigm, paradigm_names
from bci_mi_paradigm.recording.lsl import create_desc, pylsl, validate_desc

from conftest import make_config


def _web_grid_meta(**overrides):
    config = make_config("web_grid", **overrides)
    meta = state_metadata(
        get_paradigm("web_grid"), config, build_device_families(), session_id="sess-1", run_id="test-run"
    )
    return config, meta


def test_web_grid_metadata_holds_the_session_and_the_condition() -> None:
    config, meta = _web_grid_meta(selection="dwell", dwell_time=0.8, rows=6, cols=7)
    assert list(meta) == ["schema", "session", "condition", "state_rate", "paradigm"]
    assert meta["schema"] == STATE_SCHEMA == "bcimi.state/3"
    assert meta["session"] == {
        "paradigm": "web_grid",
        "subject": config.subject,
        "session_id": "sess-1",
        "run_id": "test-run",
    }

    condition = meta["condition"]
    assert condition["selection"] == "dwell"
    assert condition["dwell_time"] == 0.8
    assert (condition["rows"], condition["cols"]) == (6, 7)
    for key in ("trial_timeout", "iti", "clamp_cursor_to_grid", "seed", "blocks", "input"):
        assert key in condition
    # Host wiring and archive labels are not part of the condition.
    for key in ("lsl_state", "lsl_state_stream", "lsl_state_rate", "output_dir", "subject", "screen"):
        assert key not in condition
    # Presentation details are declared stream=False.
    for key in (
        "language", "font", "theme", "fullscreen", "window_width", "window_height", "hide_cursor",
    ):
        assert key not in condition

    assert meta["state_rate"] == config.lsl_state_rate
    assert meta["paradigm"] == {
        "required_button": 1,
        "grid_index_base": 0,
        "event_clock": "psychopy_monotonic",
    }


def test_condition_follows_the_stream_flag_of_each_declaration() -> None:
    config, meta = _web_grid_meta()
    expected = [
        item.name
        for item in config_params(type(config))
        if item.replay == CONDITION and item.stream
    ]
    assert list(meta["condition"]) == expected


def test_devices_hold_only_condition_parameters_of_the_selected_device() -> None:
    _, meta = _web_grid_meta(input="joystick", input_devices={"joystick": {"port": "COM4"}})
    joystick = meta["devices"]["input"]
    assert joystick["feedback_duration"] == 2.0
    assert "invert_x" in joystick
    for key in ("kind", "port", "baud", "address", "speed", "speed_factor"):
        assert key not in joystick
    # The serial reward device has no condition parameters: no empty node.
    assert "reward" not in meta["devices"]

    _, control_meta = _web_grid_meta(input="lsl", input_devices={"lsl": {"feedback_duration": 2.5}})
    assert control_meta["devices"]["input"]["feedback_duration"] == 2.5

    _, plain_meta = _web_grid_meta()  # mouse + serial: nothing to describe
    assert "devices" not in plain_meta



def test_a_paradigm_without_extras_gets_no_paradigm_node() -> None:
    config = make_config("web_grid")
    bare = SimpleNamespace(name="bare")
    meta = state_metadata(bare, config, build_device_families(), session_id="", run_id="test-run")
    assert "paradigm" not in meta
    assert meta["session"]["paradigm"] == "bare"


def test_create_desc_builds_the_lsl_xml_tree() -> None:
    _, meta = _web_grid_meta(selection="dwell")
    info = pylsl.StreamInfo("MetaTest", "BciMiState", 1, 0, "string", "meta-test")
    create_desc(info.desc(), meta)
    desc = info.desc()
    assert desc.child_value("schema") == "bcimi.state/3"
    assert desc.child("session").child_value("session_id") == "sess-1"
    assert desc.child("session").child_value("run_id") == "test-run"
    assert desc.child("condition").child_value("selection") == "dwell"
    assert desc.child("condition").child_value("clamp_cursor_to_grid") == "false"


# Device parameters an input needs before its config resolves (HOST wiring,
# not part of the metadata).
_INPUT_SETUP = {"joystick": {"input_devices": {"joystick": {"port": "COM4"}}}}


def _every_paradigm_and_input():
    families = build_device_families()
    return [
        (paradigm, kind)
        for paradigm in paradigm_names()
        for kind in families["input"].kinds()
    ]


@pytest.mark.parametrize(("paradigm", "input_kind"), _every_paradigm_and_input())
def test_the_desc_of_every_paradigm_is_well_formed_xml(paradigm, input_kind) -> None:
    """Every registered paradigm with every input: state_metadata and
    create_desc agree on the layout and the XML parses."""
    families = build_device_families()
    config = make_config(paradigm, input=input_kind, **_INPUT_SETUP.get(input_kind, {}))
    meta = state_metadata(
        get_paradigm(paradigm), config, families, session_id="sess-1", run_id="test-run",
        screen_resolution=(2560, 1440),
        window={"width": 1280, "height": 720, "screen": 0, "fullscreen": True},
        layout={"cell_size_px": 48} if paradigm == "web_grid" else {"target_radius_px": 32.4},
    )
    info = pylsl.StreamInfo("MetaTest", "BciMiState", 1, 0, "string", "meta-test")
    create_desc(info.desc(), meta)
    desc = ET.fromstring(info.as_xml()).find("desc")
    tags = [child.tag for child in desc]
    assert tags == list(meta)  # every section, in the order state_metadata builds them
    assert desc.findtext("session/paradigm") == paradigm
    assert desc.findtext("condition/input") == input_kind
    assert desc.findtext("screen_resolution/width_px") == "2560"
    assert desc.findtext("screen_resolution/height_px") == "1440"
    assert desc.findtext("window/width_px") == "1280"
    assert desc.findtext("window/height_px") == "720"
    assert desc.findtext("window/origin") == "window_center"
    assert desc.findtext("window/x_axis") == "right"
    assert desc.findtext("window/y_axis") == "up"
    for name, value in meta["layout"].items():
        assert desc.findtext(f"layout/{name}") == str(value)
    # Each exported device parameter is written, booleans as true/false.
    for name, value in meta.get("devices", {}).get("input", {}).items():
        expected = ("true" if value else "false") if isinstance(value, bool) else str(value)
        assert desc.findtext(f"devices/input/{name}") == expected


def _minimal_meta(**changes):
    meta = {
        "schema": "bcimi.state/3",
        "session": {"paradigm": "p", "subject": "s", "session_id": "x"},
        "condition": {"rows": 2},
        "state_rate": 10.0,
    }
    meta.update(changes)
    return meta


@pytest.mark.parametrize(
    ("changes", "error", "where"),
    [
        ({"condition": {"targets": [1, 2]}}, TypeError, "condition.targets:"),  # no lists
        ({"condition": {"grid": {"rows": 2}}}, TypeError, "condition.grid:"),  # flat
        ({"paradigm": {"order": (1, 2)}}, TypeError, "paradigm.order:"),
        ({"devices": {"input": {"speed": [1]}}}, TypeError, "devices.input.speed:"),
        ({"devices": {"input": 5}}, TypeError, "devices.input:"),
        ({"session": "x"}, TypeError, "session:"),
        ({"condition": {"1st": 1}}, ValueError, "condition.'1st':"),  # not an XML name
        ({"paradigm": {"a b": 1}}, ValueError, "paradigm.'a b':"),
        ({"devices": {"in put": {"speed": 1.0}}}, ValueError, "devices.'in put':"),
        ({"extra": 1}, ValueError, "unknown state stream desc sections: ['extra']"),
    ],
)
def test_create_desc_refuses_what_the_state_stream_does_not_use(changes, error, where) -> None:
    """The error names where the offending value is: it is what the operator sees."""
    info = pylsl.StreamInfo("MetaTest", "BciMiState", 1, 0, "string", "meta-test")
    with pytest.raises(error) as caught:
        create_desc(info.desc(), _minimal_meta(**changes))
    assert str(caught.value).startswith(where)


def test_create_desc_names_a_missing_section() -> None:
    meta = _minimal_meta()
    del meta["session"]
    info = pylsl.StreamInfo("MetaTest", "BciMiState", 1, 0, "string", "meta-test")
    with pytest.raises(ValueError, match=r"missing state stream desc sections: \['session'\]"):
        create_desc(info.desc(), meta)


def test_create_desc_writes_nothing_when_the_description_is_invalid() -> None:
    meta = _minimal_meta(paradigm={"order": [1, 2]})  # the last section is the bad one
    with pytest.raises(TypeError, match=r"^paradigm\.order:"):
        validate_desc(meta)  # no liblsl needed to find out
    info = pylsl.StreamInfo("MetaTest", "BciMiState", 1, 0, "string", "meta-test")
    with pytest.raises(TypeError):
        create_desc(info.desc(), meta)
    assert info.desc().first_child().empty()  # not half written
