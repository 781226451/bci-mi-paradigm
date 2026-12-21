"""The center-out paradigm descriptor, config and panel wiring."""

from __future__ import annotations

import dataclasses
import json
import tomllib
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from bci_mi_paradigm.app.cli_args import build_parser, normalize_argv, resolve_run
from bci_mi_paradigm.app.families import build_device_families
from bci_mi_paradigm.core.config import BaseConfig
from bci_mi_paradigm.core.config_io import experiment_file_layer
from bci_mi_paradigm.core.config_resolve import resolve
from bci_mi_paradigm.core.params import (
    BOOTSTRAP,
    DEVICE,
    SCOPES,
    ConfigError,
    config_param_map,
    config_params,
)
from bci_mi_paradigm.panel import form_groups, form_schema
from bci_mi_paradigm.recording.stream_meta import state_metadata
from bci_mi_paradigm.paradigms import get_paradigm, paradigm_names
from bci_mi_paradigm.paradigms.center_out.config import CenterOutConfig
from bci_mi_paradigm.paradigms.center_out.geometry import Field
from bci_mi_paradigm.paradigms.center_out.reporting import Reporter, trial_row
from bci_mi_paradigm.paradigms.center_out.runner import CenterOutApp
from bci_mi_paradigm.paradigms.center_out.session import (
    ClickEvent,
    SessionEngine,
    Target,
    TrialResult,
)
from bci_mi_paradigm.paradigms.center_out.settings import FORM_LAYOUT, TRIAL_FIELDS
from bci_mi_paradigm.recording.recorder import SessionRecorder
from bci_mi_paradigm.reward.sink import OffRewardBackend
from conftest import current_view, finish_run, begin_run, make_config, make_resolved, make_station

FAMILIES = build_device_families()


def make_trial() -> TrialResult:
    return TrialResult(
        index=1,
        target_index=2,
        target_label="T3",
        angle_deg=90.0,
        target_x_px=0.0,
        target_y_px=240.0,
        onset=1.0,
        armed=1.5,
        offset=2.0,
        outcome="hit",
        reason="dwell",
        correct=True,
        rt=0.5,
        misclicks=0,
        button=None,
        path_px=250.0,
        straight_px=240.0,
        path_efficiency=0.96,
        dwell=True,
    )


def test_registry_exposes_both_paradigms() -> None:
    assert paradigm_names() == ("web_grid", "center_out")
    paradigm = get_paradigm("center_out")
    assert paradigm.name == "center_out"
    assert paradigm.title == "Center-Out"
    assert paradigm.command == "centerout"
    assert paradigm.config_class is CenterOutConfig
    assert paradigm.webui_package == "bci_mi_paradigm.paradigms.center_out.webui"
    assert get_paradigm("Center-Out").name == "center_out"


def test_config_is_a_base_config_with_defaults() -> None:
    assert issubclass(CenterOutConfig, BaseConfig)
    config = make_config("center_out")
    assert isinstance(config, CenterOutConfig)
    assert config.target_count == 8
    assert config.trials == 40
    assert config.selection == "dwell"
    assert config.total_trials == 40
    with pytest.raises(TypeError):
        CenterOutConfig(rows=12)  # type: ignore[call-arg]
    assert "rows" not in {field.name for field in dataclasses.fields(CenterOutConfig)}


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"target_count": 1}, "target_count"),
        ({"target_count": 17}, "target_count"),
        ({"trials": 0}, "trials"),
        ({"selection": "blink"}, "selection"),
        ({"dwell_time": 0.0}, "dwell_time"),
        ({"trial_timeout": -1}, "trial_timeout"),
        ({"iti": 61}, "iti"),
        ({"ring_radius": 0.05}, "ring_radius"),
        ({"target_radius": 0.0}, "target_radius"),
        ({"start_radius": 0.5}, "start_radius"),
        ({"angle_offset_deg": 400}, "angle_offset_deg"),
        ({"ring_radius": 0.2}, None),  # overlaps the start zone
        ({"target_count": 16, "target_radius": 0.3}, None),  # overlapping targets
        ({"trial_timeout": 0.3}, None),  # not longer than the dwell time
    ],
)
def test_invalid_settings_are_rejected(overrides: dict, field: str | None) -> None:
    with pytest.raises(ConfigError) as info:
        make_resolved("center_out", **overrides)
    assert info.value.field == field


def test_every_field_is_declared_with_a_scope() -> None:
    params = config_params(CenterOutConfig)
    names = {item.name for item in params}
    sections = {"input_devices", "reward_devices"}
    assert names | sections == {field.name for field in dataclasses.fields(CenterOutConfig)}
    assert all(item.scope in SCOPES for item in params)
    by_name = config_param_map(CenterOutConfig)
    # The paradigm's own fields are experiment settings.
    for name in ("target_count", "trials", "ring_radius", "angle_offset_deg"):
        assert by_name[name].scope == "experiment"
    assert {name for _, members in FORM_LAYOUT for name in members} <= names


def test_form_covers_the_paradigm_fields() -> None:
    paradigm = get_paradigm("center_out")
    groups = form_groups(paradigm)
    titles = [title for title, _ in groups]
    assert titles[:3] == ["会话", "实验设计", "任务"]
    members = dict(groups)
    assert members["实验设计"] == list(FORM_LAYOUT[0][1])
    assert "target_count" in members["实验设计"]
    assert "angle_offset_deg" in members["任务"]

    schema = form_schema(paradigm, FAMILIES)
    fields = [field for group in schema["groups"] for field in group["fields"]]
    names = {field["name"] for field in fields}
    for required in (
        "trials",
        "target_count",
        "ring_radius",
        "selection",
        "dwell_time",
        "auto_recenter",
        "lsl_state",
    ):
        assert required in names
    assert "rows" not in names and "cols" not in names
    params = config_param_map(CenterOutConfig)
    for field in fields:
        assert params[field["name"]].scope != BOOTSTRAP
    by_name = {field["name"]: field for field in fields}
    assert by_name["target_count"]["group"] == "实验设计"
    assert (by_name["target_count"]["min"], by_name["target_count"]["max"]) == (2, 16)
    assert by_name["selection"]["options"] == ["dwell", "click"]


def test_trial_columns_match_the_reported_row() -> None:
    assert set(TRIAL_FIELDS) == set(trial_row(make_trial()))
    assert len(TRIAL_FIELDS) == len(set(TRIAL_FIELDS))


def test_cli_flags_and_overrides() -> None:
    paradigm = get_paradigm("center_out")
    parser = build_parser(paradigm, FAMILIES, prog="centerout", pinned=True)

    def load(*argv: str):
        return resolve_run(parser.parse_args(normalize_argv(list(argv))), paradigm, FAMILIES)

    resolved = load(
        "--target-count", "6",
        "--trials", "5",
        "--selection", "click",
        "--ring-radius", "0.5",
        "--target-radius", "0.07",
        "--start-radius", "0.1",
        "--iti", "0.2",
        "--angle-offset-deg", "22.5",
    )
    config = resolved.config
    assert isinstance(config, CenterOutConfig)
    assert (config.target_count, config.trials) == (6, 5)
    assert config.selection == "click"
    assert config.ring_radius == 0.5
    assert config.angle_offset_deg == 22.5
    assert config.auto_recenter is True
    assert resolved.sources["target_count"].text() == "cli"
    assert resolved.sources["dwell_time"].text() == "default"

    assert load("--auto-recenter").config.auto_recenter is True
    assert load("--no-auto-recenter").config.auto_recenter is False

    joystick = load("--input", "joystick", "--input-joystick-port", "COM4")
    assert joystick.config.device("input")["port"] == "COM4"
    assert joystick.sources["input_devices.joystick.port"].text() == "cli"
    serial = load("--reward-serial-port", "COM5", "--no-fullscreen")
    assert serial.config.device("reward")["port"] == "COM5"
    assert serial.config.fullscreen is False

    # Web-grid fields and the --paradigm switch do not exist on this command.
    for argv in (["--rows", "8"], ["--paradigm", "web_grid"]):
        with pytest.raises(SystemExit):
            parser.parse_args(normalize_argv(argv))
    # Range checks come from the declarations.
    with pytest.raises(ConfigError, match="target_count"):
        load("--target-count", "40")


def test_panel_uses_the_paradigm_config_and_schema() -> None:
    station = make_station("center_out")
    try:
        payload = station.config_payload()
        assert payload["paradigm"]["name"] == "center_out"
        assert payload["paradigm"]["title"] == "Center-Out"
        fields = {
            field["name"]: field
            for group in payload["schema"]["groups"]
            for field in group["fields"]
        }
        assert fields["target_count"]["scope"] == "experiment"
        assert fields["lsl_state"]["scope"] == DEVICE
        assert "rows" not in fields
        assert payload["values"]["target_count"] == 8
        assert payload["sources"]["target_count"] == "default"
        assert payload["editable"]["target_count"] is True
        assert payload["devices"]["reward"]["serial"]["port"] == "COM3"
        snapshot = station.snapshot()
        assert snapshot["paradigm"] == "center_out"
        assert snapshot["status"] == "idle"
    finally:
        station.close()


def test_panel_start_resolves_center_out_edits() -> None:
    station = make_station("center_out")
    try:
        station.start({"values": {"target_count": 6, "angle_offset_deg": 30.0}})
        run_request, _ = station.controller.acquire()
        resolved = run_request.resolved
        assert run_request.manual
        assert isinstance(resolved.config, CenterOutConfig)
        assert resolved.config.target_count == 6
        assert resolved.sources["target_count"].text() == "webui"
        assert resolved.sources["trials"].text() == "default"
        with pytest.raises(ConfigError) as info:
            station.resolve_edits({"values": {"rows": 8}})
        assert info.value.field == "rows"
        with pytest.raises(ConfigError) as info:
            station.resolve_edits({"values": {"ring_radius": 0.2}})
        assert "ring_radius" in str(info.value)
        name, text = station.export_config({"values": {"target_count": 4}}, "experiment")
        assert name == "experiment.toml"
        exported = tomllib.loads(text)
        assert exported["target_count"] == 4
        assert "rows" not in exported
    finally:
        station.close()


def test_run_record_uses_paradigm_progress() -> None:
    paradigm = get_paradigm("center_out")
    station = make_station("center_out")
    try:
        resolved = make_resolved("center_out", trials=12, target_count=4)
        assert "targets=4" in paradigm.describe(resolved.config)
        assert "trials/block=12" in paradigm.describe(resolved.config)
        run_id = begin_run(station, resolved, "test")
        progress = station.snapshot()["plan"]
        assert progress == {
            "blocks": 1, "trials_per_block": 12, "target_count": 4, "ring_radius": 0.6,
        }
        finish_run(station, run_id, "finished", summary={})  # noqa: SLF001
        record = station.snapshot()["runs"][-1]  # noqa: SLF001
        assert record["paradigm"] == "center_out"
        assert record["plan"]["blocks"] == 1
        assert record["plan"]["trials_per_block"] == 12
        assert record["plan"]["target_count"] == 4
        assert station.draft is resolved
    finally:
        station.close()


def test_recorder_writes_the_paradigm_columns(tmp_path) -> None:
    config = make_config("center_out", subject="sub-c", session="co", output_dir=str(tmp_path))
    recorder = SessionRecorder(
        config,
        directory=tmp_path / "sub-c" / "ses-co",
        session_id="co",
        trial_fields=TRIAL_FIELDS,
    )
    try:
        recorder.trial(trial_row(make_trial()))
    finally:
        recorder.close()
    header = recorder.trials_path.read_text(encoding="utf-8-sig").splitlines()[0]
    assert header.startswith("subject,session_id,block,trial_index,target_index,")
    assert "armed_s" in header
    row = recorder.trials_path.read_text(encoding="utf-8-sig").splitlines()[1]
    assert "T3" in row


def test_paradigm_command_pins_center_out(capsys) -> None:
    from bci_mi_paradigm.paradigms.center_out import cli as centerout

    with pytest.raises(SystemExit) as info:
        centerout.main(["--help"])
    assert info.value.code == 0
    help_text = capsys.readouterr().out
    assert help_text.startswith("usage: centerout")
    assert "Center-Out" in help_text
    assert "uv run centerout" in help_text

    with pytest.raises(SystemExit) as info:
        centerout.main(["run", "--help"])
    assert info.value.code == 0
    run_help = capsys.readouterr().out
    assert run_help.startswith("usage: centerout run")
    assert "--target-count" in run_help
    assert "--angle-offset-deg" in run_help
    assert "--input-joystick-port" in run_help
    # Pinned: no paradigm switch and no web-grid-only flags.
    assert "--paradigm" not in run_help
    assert "--rows" not in run_help

    with pytest.raises(SystemExit) as info:
        centerout.main(["--version"])
    assert info.value.code == 0
    assert "centerout 0.1.0" in capsys.readouterr().out


def test_preview_builds_a_target_frame(tmp_path) -> None:
    """The visual-QC frame can be rendered without starting a session."""
    paradigm = get_paradigm("center_out")
    path = paradigm.preview(
        make_config("center_out", reward="off"), tmp_path / "preview.png"
    )
    assert path.is_file() and path.stat().st_size > 1000


def test_center_out_target_geometry_is_exposed_to_the_engine() -> None:
    field = Field.create(
        800, 600, 4, ring_radius=0.6, target_radius=0.09, start_radius=0.12
    )
    target = Target(
        index=1,
        target=field.targets[0],
        onset=0.0,
        start_px=(0.0, 0.0),
        armed=None,
    )
    assert target.target.label == "T1"
    assert target.target.centre_px == field.targets[0].centre_px


def test_example_config_round_trips() -> None:
    path = (
        Path(__file__).resolve().parents[1] / "configs" / "center_out.example.toml"
    )
    paradigm = get_paradigm("center_out")
    resolved = resolve(paradigm, FAMILIES, [experiment_file_layer(path)])
    assert isinstance(resolved.config, CenterOutConfig)
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    file_fields = {
        item.name for item in config_params(CenterOutConfig) if item.scope != DEVICE
    }
    assert set(data) == file_fields
    for key, value in data.items():
        assert resolved.sources[key].kind == "config"
        assert resolved.config.to_dict()[key] == value


def test_center_out_keeps_the_trial_endpoint_after_returning_to_center() -> None:
    from unittest.mock import Mock

    station = make_station("center_out")
    try:
        resolved = make_resolved("center_out", reward="off", lsl_state=True)
        begin_run(station, resolved)
        view = current_view(station)
        assert view.streams_opened(Mock())
        assert view.enter()
        config = resolved.config
        field = Field.create(1280, 800, config.target_count)
        reporter = Reporter(config, field, monitor=view)
        try:
            trial = dataclasses.replace(make_trial(), end_px=(1.125, 238.875))
            reporter.trial(trial, block=1)
            view.update(state={"cursor": (0.0, 0.0)})
            sample = view.lsl_snapshot()
            assert sample is not None
            assert sample["state"]["cursor"] == (0.0, 0.0)
            assert sample["last_trial"]["end_position"] == [1.125, 238.875]
            assert sample["last_trial"]["offset_s"] == trial.offset
        finally:
            reporter.close()
    finally:
        station.close()


def test_center_out_reports_its_own_target_shape() -> None:
    station = make_station("center_out")
    try:
        begin_run(station)
        view = current_view(station)
        assert view.enter()
        config = make_config("center_out")
        field = Field.create(1280, 800, config.target_count, angle_offset_deg=22.5)
        app = object.__new__(CenterOutApp)
        app.engine = SessionEngine(config, field)
        target = app.engine.begin(1.0).target
        app.state = "run"
        app.block = 1
        app._fps = 0.0
        app._next_publish = 0.0
        app.monitor = view
        app.input = SimpleNamespace(cursor_px=(0.0, 0.0))
        app.renderer = SimpleNamespace(cursor_flash_until=0.0)

        app._publish(1.0, 0.01)

        state = station.snapshot()["state"]
        assert state["phase"] == "wait_center"
        position = tuple(round(value, 1) for value in target.centre_px)
        assert state["target"] == {
            "index": 1,
            "target_index": target.index,
            "label": target.label,
            "angle_deg": round(target.angle_deg, 1),
            "x_px": position[0],
            "y_px": position[1],
            "position": position,
            "active": False,
        }
    finally:
        station.close()


def test_dwell_clicks_are_not_misclicks() -> None:
    config = make_config("center_out", selection="dwell")
    field = Field.create(
        1280,
        800,
        config.target_count,
        ring_radius=config.ring_radius,
        target_radius=config.target_radius,
        start_radius=config.start_radius,
    )
    reporter = Reporter(
        config, field, reward_backend=OffRewardBackend()
    )
    try:
        target = Target(
            index=1, target=field.targets[0], onset=0.0, start_px=(0.0, 0.0)
        )
        click = ClickEvent(0.2, 0.0, 0.0, 1, False, 0)
        assert reporter.click(click, target=target) is False
        x, y = field.targets[0].centre_px
        selection = ClickEvent(0.3, x, y, None, True, 0)
        assert reporter.click(selection, target=target) is False
    finally:
        reporter.close()


def test_center_out_page_is_served_by_the_panel() -> None:
    station = make_station("center_out")
    try:
        with urllib.request.urlopen(station.panel.url, timeout=5) as response:
            body = response.read().decode("utf-8")
        assert "BCI MI 控制台" in body
        assert "/assets/" in body
        with urllib.request.urlopen(
            station.panel.url + "api/config", timeout=5
        ) as response:
            payload = json.loads(response.read())
        assert payload["paradigm"]["name"] == "center_out"
        assert payload["values"]["target_count"] == 8
    finally:
        station.close()
