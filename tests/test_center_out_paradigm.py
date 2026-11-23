"""The center-out paradigm descriptor, config and panel wiring."""

from __future__ import annotations

import dataclasses
import json
import tomllib
import urllib.request
from pathlib import Path

import pytest

from bci_mi_paradigm.app.cli_args import build_parser, load_config_resolved
from bci_mi_paradigm.core.config import BaseConfig
from bci_mi_paradigm.panel import Station, form_groups, form_schema
from bci_mi_paradigm.paradigms import get_paradigm, paradigm_names
from bci_mi_paradigm.paradigms.center_out.config import CenterOutConfig
from bci_mi_paradigm.paradigms.center_out.geometry import Field
from bci_mi_paradigm.paradigms.center_out.reporting import Reporter, trial_row
from bci_mi_paradigm.paradigms.center_out.session import (
    ClickEvent,
    Target,
    TrialResult,
)
from bci_mi_paradigm.paradigms.center_out.settings import (
    CONFIG_FILE_FIELDS,
    DEVICE_FIELDS,
    FIELD_SCOPES,
    TRIAL_FIELDS,
)
from bci_mi_paradigm.recording import markers
from bci_mi_paradigm.recording.recorder import SessionRecorder
from bci_mi_paradigm.reward.sink import OffRewardBackend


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
    assert paradigm.webui_package == "bci_mi_paradigm.paradigms.center_out.webui"
    assert get_paradigm("Center-Out").name == "center_out"


def test_config_is_a_base_config_and_validates() -> None:
    assert issubclass(CenterOutConfig, BaseConfig)
    config = CenterOutConfig()
    config.validate()
    assert config.target_count == 8
    assert config.selection == "dwell"
    with pytest.raises(TypeError):
        CenterOutConfig(rows=12)  # type: ignore[call-arg]
    assert "rows" not in {field.name for field in dataclasses.fields(CenterOutConfig)}


@pytest.mark.parametrize(
    "overrides",
    [
        {"target_count": 1},
        {"target_count": 17},
        {"trials": 0},
        {"selection": "blink"},
        {"dwell_time": 0.0},
        {"trial_timeout": -1},
        {"iti": 61},
        {"ring_radius": 0.05},
        {"target_radius": 0.0},
        {"start_radius": 0.5},
        {"ring_radius": 0.2},  # overlaps the start zone
        {"target_count": 16, "target_radius": 0.3},  # overlapping targets
        {"angle_offset_deg": 400},
    ],
)
def test_invalid_settings_are_rejected(overrides: dict) -> None:
    config = dataclasses.replace(CenterOutConfig(), **overrides)
    with pytest.raises(ValueError):
        config.validate()


def test_every_config_field_has_exactly_one_scope() -> None:
    fields = {field.name for field in dataclasses.fields(CenterOutConfig)}
    assert set(FIELD_SCOPES) == fields
    assert set(CONFIG_FILE_FIELDS) <= set(FIELD_SCOPES)
    assert set(DEVICE_FIELDS) <= set(FIELD_SCOPES)


def test_form_covers_the_paradigm_fields() -> None:
    paradigm = get_paradigm("center_out")
    names = {field["name"] for field in form_schema(paradigm)}
    for required in (
        "trials",
        "target_count",
        "ring_radius",
        "selection",
        "dwell_time",
        "auto_recenter",
    ):
        assert required in names
    assert form_groups(paradigm)[:2] == ["会话", "实验设计"]
    for field in form_schema(paradigm):
        assert field["name"] in FIELD_SCOPES
        assert FIELD_SCOPES[field["name"]] != "bootstrap"


def test_trial_columns_match_the_reported_row() -> None:
    assert set(TRIAL_FIELDS) == set(trial_row(make_trial()))
    assert len(TRIAL_FIELDS) == len(set(TRIAL_FIELDS))


def test_cli_flags_and_overrides() -> None:
    paradigm = get_paradigm("center_out")
    parser = build_parser(paradigm)
    args = parser.parse_args(
        [
            "--target-count",
            "6",
            "--trials",
            "5",
            "--selection",
            "click",
            "--ring-radius",
            "0.5",
            "--target-radius",
            "0.07",
            "--start-radius",
            "0.1",
            "--iti",
            "0.2",
        ]
    )
    resolved = load_config_resolved(args, paradigm)
    config = resolved.config
    assert isinstance(config, CenterOutConfig)
    assert (config.target_count, config.trials) == (6, 5)
    assert config.selection == "click"
    assert config.ring_radius == 0.5
    assert config.auto_recenter is True
    assert resolved.sources["target_count"] == "cli"

    auto = build_parser(paradigm).parse_args(["--auto-recenter"])
    assert load_config_resolved(auto, paradigm).config.auto_recenter is True
    manual = build_parser(paradigm).parse_args(["--no-auto-recenter"])
    assert load_config_resolved(manual, paradigm).config.auto_recenter is False


def test_panel_uses_the_paradigm_config_and_schema() -> None:
    paradigm = get_paradigm("center_out")
    station = Station(
        "127.0.0.1",
        0,
        base_config=CenterOutConfig(),
        paradigm=paradigm,
        open_browser=False,
    )
    try:
        payload = station.run_config()
        assert payload["paradigm"]["name"] == "center_out"
        assert payload["paradigm"]["title"] == "Center-Out"
        assert any(field["name"] == "target_count" for field in payload["schema"])
        assert payload["values"]["target_count"] == 8
        assert payload["scopes"]["target_count"] == "experiment"
        snapshot = station.snapshot()
        assert snapshot["paradigm"]["name"] == "center_out"
        assert snapshot["status"] == "idle"
    finally:
        station.close()


def test_run_record_uses_paradigm_progress() -> None:
    paradigm = get_paradigm("center_out")
    station = Station(
        "127.0.0.1",
        0,
        base_config=CenterOutConfig(),
        paradigm=paradigm,
        open_browser=False,
    )
    try:
        run_id = station._begin_run(CenterOutConfig(), "test")  # noqa: SLF001
        station._end_run(run_id, "finished", summary={})  # noqa: SLF001
        record = station._runs[-1]  # noqa: SLF001
        assert record["paradigm"] == "center_out"
        assert record["blocks"] == 1
        assert record["trials_per_block"] == 40
        assert record["target_count"] == 8
    finally:
        station.close()


def test_recorder_writes_the_paradigm_columns(tmp_path) -> None:
    config = CenterOutConfig(subject="sub-c", session="co", output_dir=tmp_path)
    recorder = SessionRecorder(
        config, trial_fields=TRIAL_FIELDS, paradigm="center_out"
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
    assert "--target-count" in help_text
    # The shared epilog must not advertise web-grid-only flags.
    assert "--targets 8" not in help_text

    with pytest.raises(SystemExit) as info:
        centerout.main(["--version"])
    assert info.value.code == 0
    assert "centerout 0.1.0" in capsys.readouterr().out


def test_preview_builds_a_target_frame(tmp_path) -> None:
    """The visual-QC frame can be rendered without starting a session."""
    paradigm = get_paradigm("center_out")
    path = paradigm.preview(CenterOutConfig(), tmp_path / "preview.png")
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
    config = CenterOutConfig.from_toml(path)
    config.validate()
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert set(data) == set(CONFIG_FILE_FIELDS)


def test_lsl_snapshot_passes_the_paradigm_target_through() -> None:
    paradigm = get_paradigm("center_out")
    station = Station(
        "127.0.0.1",
        0,
        base_config=CenterOutConfig(),
        paradigm=paradigm,
        open_browser=False,
    )
    try:
        station._session["target"] = {  # noqa: SLF001
            "index": 2,
            "target_index": 3,
            "label": "T4",
            "angle_deg": 135.0,
            "x_px": -100.0,
            "y_px": 100.0,
            "active": True,
        }
        target = station.lsl_snapshot()["target"]
        assert target["target_index"] == 3
        assert target["angle_deg"] == 135.0
        assert target["label"] == "T4"
    finally:
        station.close()


def test_dwell_clicks_are_not_misclicks() -> None:
    config = CenterOutConfig(selection="dwell")
    field = Field.create(
        1280,
        800,
        config.target_count,
        ring_radius=config.ring_radius,
        target_radius=config.target_radius,
        start_radius=config.start_radius,
    )
    reporter = Reporter(
        config, field, reward_backend=OffRewardBackend(), own_reward_backend=False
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
    paradigm = get_paradigm("center_out")
    station = Station(
        "127.0.0.1",
        0,
        base_config=CenterOutConfig(),
        paradigm=paradigm,
        open_browser=False,
    )
    try:
        with urllib.request.urlopen(station.url, timeout=5) as response:
            body = response.read().decode("utf-8")
        assert "BCI MI 控制台" in body
        assert "/assets/" in body
        with urllib.request.urlopen(
            station.url + "api/config", timeout=5
        ) as response:
            payload = json.loads(response.read())
        assert payload["paradigm"]["name"] == "center_out"
    finally:
        station.close()


class RecordingMarkerSink:
    """Marker sink that remembers what the paradigm published."""

    def __init__(self) -> None:
        self.events: list[tuple[int, dict | None]] = []

    def send(self, code: int, *, t: float | None = None, detail: dict | None = None) -> None:
        self.events.append((code, detail))

    def close(self) -> None:
        return None


def test_cue_and_go_are_published_as_markers() -> None:
    config = CenterOutConfig(selection="click")
    field = Field.create(
        1280,
        800,
        config.target_count,
        ring_radius=config.ring_radius,
        target_radius=config.target_radius,
        start_radius=config.start_radius,
    )
    sink = RecordingMarkerSink()
    reporter = Reporter(
        config,
        field,
        marker_sink=sink,
        reward_backend=OffRewardBackend(),
        own_reward_backend=False,
    )
    try:
        target = Target(
            index=1, target=field.targets[2], onset=1.0, start_px=(0.0, 0.0)
        )
        reporter.target_cue(1.1, block=1, target=target, cursor_px=(0.0, 0.0))
        reporter.target_armed(1.5, block=1, target=target)
        codes = [code for code, _ in sink.events]
        assert codes == [markers.TARGET_ONSET, markers.TARGET_ARMED]
        assert sink.events[1][1]["angle_deg"] == target.target.angle_deg
    finally:
        reporter.close()
