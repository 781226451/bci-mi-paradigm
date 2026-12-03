"""Metadata of the LSL state stream (bcimi.state/2)."""

from __future__ import annotations

from types import SimpleNamespace

from bci_mi_paradigm.app.families import build_device_families
from bci_mi_paradigm.core.params import CONDITION, config_params
from bci_mi_paradigm.panel.stream_meta import STATE_SCHEMA, state_metadata
from bci_mi_paradigm.paradigms import get_paradigm
from bci_mi_paradigm.recording.lsl import pylsl, write_desc

from conftest import make_config


def _web_grid_meta(**overrides):
    config = make_config("web_grid", **overrides)
    meta = state_metadata(
        get_paradigm("web_grid"), config, build_device_families(), session_id="sess-1"
    )
    return config, meta


def test_web_grid_metadata_holds_the_session_and_the_condition() -> None:
    config, meta = _web_grid_meta(selection="dwell", dwell_time=0.8, rows=6, cols=7)
    assert list(meta) == ["schema", "session", "condition", "state_rate", "paradigm"]
    assert meta["schema"] == STATE_SCHEMA == "bcimi.state/2"
    assert meta["session"] == {
        "paradigm": "web_grid",
        "subject": config.subject,
        "session_id": "sess-1",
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
    assert meta["paradigm"] == {"required_button": 1, "grid_index_base": 0}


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
    assert "speed" in joystick and "invert_x" in joystick
    for key in ("kind", "port", "baud", "address"):
        assert key not in joystick
    # The serial reward device has no condition parameters: no empty node.
    assert "reward" not in meta["devices"]

    _, plain_meta = _web_grid_meta()  # mouse + serial: nothing to describe
    assert "devices" not in plain_meta



def test_a_paradigm_without_extras_gets_no_paradigm_node() -> None:
    config = make_config("web_grid")
    bare = SimpleNamespace(name="bare")
    meta = state_metadata(bare, config, build_device_families(), session_id="")
    assert "paradigm" not in meta
    assert meta["session"]["paradigm"] == "bare"


def test_write_desc_builds_the_lsl_xml_tree() -> None:
    _, meta = _web_grid_meta(selection="dwell")
    info = pylsl.StreamInfo("MetaTest", "BciMiState", 1, 0, "string", "meta-test")
    write_desc(info.desc(), meta)
    desc = info.desc()
    assert desc.child_value("schema") == "bcimi.state/2"
    assert desc.child("session").child_value("session_id") == "sess-1"
    assert desc.child("condition").child_value("selection") == "dwell"
    assert desc.child("condition").child_value("clamp_cursor_to_grid") == "false"
