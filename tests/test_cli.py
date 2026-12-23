"""The generated command line: subcommands, flags, files, replay and export."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from bci_mi_paradigm.app.cli_args import (
    build_parser,
    normalize_argv,
    resolve_replay,
    resolve_run,
)
from bci_mi_paradigm.app.families import build_device_families
from bci_mi_paradigm.core.config_io import read_session_config, write_session_config
from bci_mi_paradigm.core.i18n import STRINGS, Strings
from bci_mi_paradigm.core.params import ConfigError
from bci_mi_paradigm.paradigms import get_paradigm
from bci_mi_paradigm.paradigms.web_grid.i18n import STRINGS as WEB_GRID_STRINGS
from conftest import make_resolved

GRID = get_paradigm("web_grid")
FAMILIES = build_device_families()


def parse(*argv: str, paradigm=GRID):
    parser = build_parser(paradigm, FAMILIES)
    return parser.parse_args(normalize_argv(list(argv)))


def run_config(*argv: str):
    return resolve_run(parse(*argv), GRID, FAMILIES)


def test_run_is_the_default_subcommand() -> None:
    assert normalize_argv([]) == ["run"]
    assert normalize_argv(["--rows", "3"]) == ["run", "--rows", "3"]
    assert normalize_argv(["replay", "x"]) == ["replay", "x"]
    assert normalize_argv(["--help"]) == ["--help"]


def test_flags_are_generated_from_the_declarations() -> None:
    resolved = run_config(
        "--input", "demo", "--rows", "6", "--cols", "7", "--trials", "12",
        "--no-hide-cursor", "--no-fullscreen", "--input-demo-speed", "3.5",
    )
    config = resolved.config
    assert config.input == "demo"
    assert (config.rows, config.cols, config.trials) == (6, 7, 12)
    assert config.hide_cursor is False and config.fullscreen is False
    assert dict(config.device("input")) == {"speed": 3.5}
    assert resolved.source("input_devices.demo.speed").kind == "cli"


def test_joystick_feedback_duration_reaches_the_strategy_options() -> None:
    from bci_mi_paradigm.velocity_inputs import build_velocity_options

    resolved = run_config(
        "--input", "joystick", "--input-joystick-port", "COM4",
        "--input-joystick-feedback-duration", "2.5",
    )
    assert resolved.config.device("input")["feedback_duration"] == 2.5
    assert build_velocity_options(resolved.config).feedback_duration == 2.5
    assert run_config(
        "--input", "joystick", "--input-joystick-port", "COM4",
    ).config.device("input")["feedback_duration"] == 2.0
    for flag in ("--input-joystick-speed", "--input-joystick-speed-factor"):
        with pytest.raises(SystemExit):
            parse("--input", "joystick", flag, "1")
    with pytest.raises(ConfigError) as info:
        run_config("--input-joystick-feedback-duration", "0")
    assert info.value.path == "input_devices.joystick.feedback_duration"


def test_lsl_feedback_duration_and_stream_type_reach_the_strategy_options() -> None:
    from bci_mi_paradigm.velocity_inputs import build_velocity_options

    defaults = build_velocity_options(run_config("--input", "lsl").config)
    assert (defaults.stream_type, defaults.feedback_duration) == ("Control", 2.0)
    options = build_velocity_options(run_config(
        "--input", "lsl", "--input-lsl-type", "Velocity",
        "--input-lsl-feedback-duration", "2.5",
    ).config)
    assert (options.stream_type, options.feedback_duration) == ("Velocity", 2.5)
    with pytest.raises(ConfigError) as info:
        run_config("--input-lsl-feedback-duration", "0")
    assert info.value.path == "input_devices.lsl.feedback_duration"


def test_device_flags_target_their_own_device_even_when_unselected() -> None:
    resolved = run_config("--reward", "test", "--reward-serial-port", "COM9")
    assert resolved.config.reward == "test"
    assert dict(resolved.config.reward_devices["serial"]) == {"port": "COM9"}


def test_boolean_flags_override_files_in_both_directions(tmp_path: Path) -> None:
    experiment = tmp_path / "exp.toml"
    experiment.write_text("fullscreen = false\nauto_exit = true\n", encoding="utf-8")
    config = run_config("--config", str(experiment), "--fullscreen", "--no-auto-exit").config
    assert config.fullscreen is True and config.auto_exit is False


def test_files_then_flags_with_per_field_sources(tmp_path: Path) -> None:
    experiment = tmp_path / "exp.toml"
    experiment.write_text("rows = 5\ncols = 5\n", encoding="utf-8")
    devices = tmp_path / "devices.toml"
    devices.write_text("[reward_devices.serial]\nbaud = 38400\n", encoding="utf-8")
    resolved = run_config(
        "--config", str(experiment), "--device-config", str(devices),
        "--cols", "9", "--reward-serial-port", "COM7",
    )
    assert (resolved.config.rows, resolved.config.cols) == (5, 9)
    rows = resolved.source("rows")
    assert rows.kind == "config" and resolved.files[rows.file].path == str(experiment.resolve())
    assert resolved.source("cols").kind == "cli"
    assert resolved.source("reward_devices.serial.baud").kind == "device"
    assert resolved.source("reward_devices.serial.port").kind == "cli"
    assert resolved.source("reward_devices.serial.pin").kind == "device_default"


def test_missing_file_is_a_configuration_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read"):
        run_config("--config", str(tmp_path / "missing.toml"))


def test_paradigm_specific_flags() -> None:
    centre = get_paradigm("center_out")
    args = parse("--paradigm", "center_out", "--target-count", "6", "--angle-offset-deg", "15",
                 "--no-auto-recenter", paradigm=centre)
    config = resolve_run(args, centre, FAMILIES).config
    assert (config.target_count, config.angle_offset_deg, config.auto_recenter) == (6, 15.0, False)


def test_invalid_flag_values_are_reported_with_the_field() -> None:
    with pytest.raises(ConfigError, match="rows"):
        run_config("--rows", "99")
    with pytest.raises(ConfigError, match="joystick.port"):
        run_config("--input", "joystick")


# --- replay --------------------------------------------------------------------
def _snapshot(tmp_path: Path, **overrides) -> Path:
    resolved = make_resolved(**overrides)
    path = tmp_path / "session-config.toml"
    write_session_config(
        path, resolved,
        {"kind": "session", "id": "20261201-140000", "code": {"commit": "abc", "dirty": False}},
    )
    return path


def _replay(path: Path, *argv: str):
    document = read_session_config(path)
    paradigm = get_paradigm(document.paradigm)
    parser = build_parser(paradigm, FAMILIES, replay_paradigm=paradigm)
    args = parser.parse_args(["replay", str(path), *argv])
    return resolve_replay(args, document, paradigm, FAMILIES)


def test_replay_reproduces_the_snapshot_without_its_files(tmp_path: Path) -> None:
    path = _snapshot(tmp_path, rows=5, session="S1", input="demo",
                     input_devices={"demo": {"speed": 3.0}})
    resolved = _replay(path)
    assert resolved.config.rows == 5
    assert dict(resolved.config.device("input")) == {"speed": 3.0}
    assert resolved.source("rows").kind == "replay"
    # A fresh session label; the original's is not reused.
    assert resolved.config.session == ""
    assert resolved.replay_of is not None
    assert resolved.replay_of.session_id == "20261201-140000"
    assert resolved.replay_of.code["commit"] == "abc"


def test_replay_allows_host_and_archive_overrides_only(tmp_path: Path) -> None:
    path = _snapshot(tmp_path)
    resolved = _replay(path, "--reward-serial-port", "COM5", "--subject", "sub-02")
    assert resolved.config.subject == "sub-02"
    assert resolved.config.device("reward")["port"] == "COM5"
    assert resolved.source("subject").kind == "replay_override"
    assert resolved.source("rows").kind == "replay"
    for flag in (["--rows", "3"], ["--config", "x.toml"], ["--input-demo-speed", "3"]):
        with pytest.raises(SystemExit):
            _replay(path, *flag)


def test_replay_does_not_inherit_the_panel_settings(tmp_path: Path) -> None:
    # Recorded with the panel open to the network: replay must not reopen it.
    path = _snapshot(tmp_path, dashboard_host="0.0.0.0", dashboard_port=9000)
    assert "dashboard_host" not in read_session_config(path).config
    resolved = _replay(path)
    assert resolved.config.dashboard_host == "127.0.0.1"
    assert resolved.config.dashboard_port == 8765
    assert resolved.source("dashboard_host").kind == "default"
    explicit = _replay(path, "--dashboard-host", "0.0.0.0")
    assert explicit.config.dashboard_host == "0.0.0.0"
    assert explicit.source("dashboard_host").kind == "replay_override"


@pytest.mark.parametrize(
    "before",
    [
        ["--reward-serial-port", "COM5"],
        ["--log-file", "run.log"],
        ["--subject", "sub-02", "--run-now"],
        ["--dashboard-port", "9000"],
    ],
)
def test_replay_finds_the_snapshot_after_options_with_values(
    tmp_path: Path, before: list[str]
) -> None:
    from bci_mi_paradigm.app.cli import _select_paradigm
    from bci_mi_paradigm.app.cli_args import probe_replay_file

    path = _snapshot(tmp_path)
    argv = ["replay", *before, str(path)]
    assert probe_replay_file(argv, FAMILIES) == path
    selected, replay_paradigm, document = _select_paradigm(argv, None, FAMILIES)
    assert selected.name == "web_grid" and replay_paradigm is selected
    assert document is not None and document.path == str(path.resolve())


def test_reward_failure_policy_is_replayable_and_defaults_for_older_snapshots(tmp_path):
    path = _snapshot(tmp_path, stop_on_reward_error=True)
    assert _replay(path).config.stop_on_reward_error is True
    previous = path.read_text(encoding="utf-8").replace("stop_on_reward_error = true\n", "")
    path.write_text(previous, encoding="utf-8")
    assert _replay(path).config.stop_on_reward_error is False


def test_replay_rejects_incomplete_snapshots(tmp_path: Path) -> None:
    path = _snapshot(tmp_path)
    text = path.read_text(encoding="utf-8").replace("rows = 12\n", "")
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="rows"):
        _replay(path)


def test_replay_refuses_a_different_paradigm_command(tmp_path: Path, capsys) -> None:
    from bci_mi_paradigm.paradigms.center_out import cli as centerout

    assert centerout.main(["replay", str(_snapshot(tmp_path))]) == 2


# --- export --------------------------------------------------------------------
def test_export_writes_three_files_that_load_again(tmp_path: Path) -> None:
    from bci_mi_paradigm.app.cli import main

    out = tmp_path / "out"
    assert main(["export", "--to", str(out), "--rows", "5", "--reward", "test",
                 "--reward-serial-port", "COM9"]) == 0
    experiment = tomllib.loads((out / "experiment.toml").read_text(encoding="utf-8"))
    devices = tomllib.loads((out / "devices.toml").read_text(encoding="utf-8"))
    assert experiment["rows"] == 5 and "lsl_state" not in experiment
    assert devices["reward_devices"]["serial"] == {"port": "COM9"}
    again = run_config(
        "--config", str(out / "experiment.toml"), "--device-config", str(out / "devices.toml")
    )
    assert again.config.to_dict() == make_resolved(
        rows=5, reward="test", reward_devices={"serial": {"port": "COM9"}}
    ).config.to_dict()
    session = tomllib.loads((out / "session-config.toml").read_text(encoding="utf-8"))
    assert session["session"]["kind"] == "export"


def test_export_from_splits_a_snapshot(tmp_path: Path) -> None:
    from bci_mi_paradigm.app.cli import main

    out = tmp_path / "split"
    assert main(["export", "--from", str(_snapshot(tmp_path, rows=7)), "--to", str(out)]) == 0
    assert tomllib.loads((out / "experiment.toml").read_text(encoding="utf-8"))["rows"] == 7
    # All three files, as for any export; the copy is a template, not a replay.
    session = tomllib.loads((out / "session-config.toml").read_text(encoding="utf-8"))
    assert session["session"]["kind"] == "export"
    assert "replay_of" not in session["session"]
    assert session["config"]["rows"] == 7
    assert main(["export", "--from", str(_snapshot(tmp_path)), "--to", str(out), "--rows", "3"]) == 2


def test_export_from_checks_the_snapshot_like_replay(tmp_path: Path) -> None:
    from bci_mi_paradigm.app.cli import main

    path = _snapshot(tmp_path)
    # A field the paradigm does not declare.
    path.write_text(
        path.read_text(encoding="utf-8").replace("trials = 40\n", "trials = 40\nno_such_field = 60\n"),
        encoding="utf-8",
    )
    out = tmp_path / "out"
    assert main(["export", "--from", str(path), "--to", str(out)]) == 2
    assert not out.exists()


def test_a_paradigm_command_refuses_another_paradigms_snapshot(tmp_path: Path) -> None:
    from bci_mi_paradigm.paradigms.center_out import cli as centerout

    out = tmp_path / "out"
    assert centerout.main(["export", "--from", str(_snapshot(tmp_path)), "--to", str(out)]) == 2
    assert not out.exists()


# --- texts and commands --------------------------------------------------------
def test_i18n_tables_have_the_same_keys_and_format() -> None:
    assert set(STRINGS["zh"]) == set(STRINGS["en"])
    assert set(WEB_GRID_STRINGS["zh"]) == set(WEB_GRID_STRINGS["en"])
    for language in ("zh", "en"):
        strings = Strings(language, WEB_GRID_STRINGS)
        assert strings["title"] == "BCI Web-Grid"
        assert "12" in strings.format("progress", current=12, total=40)
        assert "1.50" in strings.format("score", bps=1.5)


def test_every_input_source_describes_itself_in_both_languages() -> None:
    from bci_mi_paradigm.velocity_inputs import input_summary

    for kind in FAMILIES["input"].kinds():
        overrides = {"input": kind}
        if kind == "joystick":
            overrides["input_devices"] = {"joystick": {"port": "COM4"}}
        for language in ("zh", "en"):
            config = make_resolved(language=language, **overrides).config
            text = input_summary(config)
            assert text and "{" not in text


def test_framework_command_keeps_its_own_name(capsys) -> None:
    from bci_mi_paradigm.app.cli import main

    with pytest.raises(SystemExit) as info:
        main(["--help"])
    assert info.value.code == 0
    assert capsys.readouterr().out.startswith("usage: bcimi")


def test_per_paradigm_command_pins_its_paradigm(capsys) -> None:
    from bci_mi_paradigm.paradigms.web_grid import cli as webgrid

    with pytest.raises(SystemExit) as info:
        webgrid.main(["--help"])
    assert info.value.code == 0
    assert capsys.readouterr().out.startswith("usage: webgrid")

    with pytest.raises(SystemExit) as info:
        webgrid.main(["--version"])
    assert info.value.code == 0
    assert "webgrid 0.1.0" in capsys.readouterr().out
