"""Declarations, the resolver and configuration files."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from bci_mi_paradigm.app.families import build_device_families
from bci_mi_paradigm.core.config_io import (
    check_complete,
    snapshot_table,
    classify_table,
    device_file_layer,
    dumps_toml,
    experiment_file_layer,
    parse_session_document,
    session_document,
    split_table,
    write_session_config,
)
from bci_mi_paradigm.core.config_resolve import (
    CLI,
    PANEL_SCOPES,
    WEBUI,
    Layer,
    Source,
    resolve,
)
from bci_mi_paradigm.core.params import (
    BOOTSTRAP,
    DEVICE,
    REPLAY_CLASSES,
    SCOPES,
    ConfigError,
    Param,
    config_params,
)
from bci_mi_paradigm.paradigms import get_paradigm
from bci_mi_paradigm.paradigms.web_grid.config import WebGridConfig
from conftest import make_config, make_resolved

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = ROOT / "configs"
GRID = get_paradigm("web_grid")
FAMILIES = build_device_families()


def cli(values: dict) -> Layer:
    return Layer(CLI, values, "test")


# --- declarations --------------------------------------------------------
@pytest.mark.parametrize("name", ["web_grid", "center_out"])
def test_every_field_declares_scope_and_replay_class(name: str) -> None:
    for item in config_params(get_paradigm(name).config_class):
        assert item.scope in SCOPES
        assert item.replay in REPLAY_CLASSES


def test_every_device_parameter_declares_its_replay_class() -> None:
    for family in FAMILIES:
        for spec in family.devices.values():
            for item in spec.params:
                assert item.scope == DEVICE
                assert item.replay in REPLAY_CLASSES


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        ("bool", "false"),
        ("bool", 0),
        ("int", 3.7),
        ("int", 3.0),
        ("int", True),
        ("int", "3"),
        ("float", "1.5"),
        ("float", True),
        ("float", float("nan")),
        ("float", float("inf")),
        ("str", 3),
        ("path", 1),
    ],
)
def test_coercion_is_strict(kind: str, value: object) -> None:
    item = Param("x", kind, None, "condition")
    with pytest.raises(ConfigError, match="^x: "):
        item.coerce(value)


def test_coercion_accepts_ints_for_floats_and_strings_for_paths() -> None:
    assert Param("x", "float", 1.0, "condition").coerce(2) == 2.0
    assert isinstance(Param("x", "float", 1.0, "condition").coerce(2), float)
    assert Param("p", "path", "data", "archive").coerce("out") == Path("out")


def test_declared_ranges_patterns_and_choices_are_enforced() -> None:
    for values in (
        {"rows": 41},
        {"seed": -1},
        {"window_width": 320},
        {"subject": "bad label"},
        {"lsl_state_stream": "  "},
        {"selection": "hover"},
        {"input": "trackpad"},
        {"reward": "pump"},
    ):
        with pytest.raises(ConfigError):
            resolve(GRID, FAMILIES, [cli(values)])


def test_errors_name_the_path_and_the_origin() -> None:
    with pytest.raises(ConfigError) as info:
        resolve(GRID, FAMILIES, [Layer(CLI, {"fullscreen": "no"}, "--fullscreen")])
    assert info.value.path == "fullscreen"
    assert "--fullscreen" in str(info.value)


def test_cross_field_rules_still_apply() -> None:
    with pytest.raises(ConfigError, match="trial_timeout"):
        make_config(selection="dwell", dwell_time=2.0, trial_timeout=1.0)


def test_block_limit_is_specific_to_center_out() -> None:
    assert "max_seconds" not in make_config("web_grid").to_dict()
    with pytest.raises(ConfigError, match="unknown configuration key"):
        make_config("web_grid", max_seconds=300)
    assert make_config("center_out").to_dict()["max_seconds"] == 300.0
    assert make_config("center_out", max_seconds=45).to_dict()["max_seconds"] == 45.0


def test_the_removed_marker_stream_keys_are_unknown() -> None:
    # The LSL event-marker stream was removed without a compatibility shim.
    for key, value in (("lsl", True), ("lsl_stream", "BcimiMarkers")):
        with pytest.raises(ConfigError, match="unknown configuration key"):
            make_config(**{key: value})


# --- resolver --------------------------------------------------------------
def test_defaults_resolve_and_expand_the_selected_devices() -> None:
    resolved = make_resolved()
    config = resolved.config
    assert config.input == "mouse" and dict(config.device("input")) == {}
    assert dict(config.device("reward")) == {"port": "COM3", "baud": 115200, "pin": 13}
    assert resolved.source("reward_devices.serial.baud") == Source("device_default")
    assert resolved.source("reward_magnitude") == Source("device_default")
    assert resolved.source("rows") == Source("default")


def test_unresolved_configs_refuse_device_access() -> None:
    with pytest.raises(RuntimeError, match="resolve"):
        WebGridConfig().device("reward")


def test_each_device_parameter_keeps_its_own_source(tmp_path: Path) -> None:
    devices = tmp_path / "devices.toml"
    devices.write_text("[reward_devices.serial]\nbaud = 38400\n", encoding="utf-8")
    resolved = resolve(
        GRID,
        FAMILIES,
        [device_file_layer(devices), cli({"reward_devices": {"serial": {"port": "COM9"}}})],
    )
    assert dict(resolved.config.device("reward")) == {"port": "COM9", "baud": 38400, "pin": 13}
    assert resolved.source("reward_devices.serial.port").kind == "cli"
    baud = resolved.source("reward_devices.serial.baud")
    assert baud.kind == "device"
    assert resolved.files[baud.file].path == str(devices.resolve())
    assert resolved.source("reward_devices.serial.pin").kind == "device_default"


def test_inactive_devices_keep_explicit_values_and_drop_defaults() -> None:
    resolved = make_resolved(reward="test", reward_devices={"serial": {"port": "COM9"}})
    assert dict(resolved.config.reward_devices["serial"]) == {"port": "COM9"}
    assert resolved.source("reward_devices.serial.port").kind == "cli"
    # Switching away from a selected device drops its expanded defaults.
    switched = resolve(GRID, FAMILIES, [cli({"reward": "test"})], base=make_resolved())
    assert "serial" not in switched.config.reward_devices
    assert "reward_devices.serial.baud" not in switched.sources


def test_inactive_device_values_are_still_type_checked() -> None:
    with pytest.raises(ConfigError, match="reward_devices.serial.baud"):
        make_config(reward="off", reward_devices={"serial": {"baud": "fast"}})
    with pytest.raises(ConfigError, match="unknown parameter"):
        make_config(reward="off", reward_devices={"serial": {"speed": 1}})


def test_selected_device_validators_run() -> None:
    with pytest.raises(ConfigError, match="joystick.port"):
        make_config(input="joystick")
    assert make_config(input="joystick", input_devices={"joystick": {"port": "COM4"}})


@pytest.mark.parametrize("kind", ["serial", "test"])
def test_active_reward_devices_check_an_explicit_magnitude(kind: str) -> None:
    with pytest.raises(ConfigError, match="outside"):
        make_config(reward=kind, reward_magnitude=0.0)
    assert make_config(reward=kind, reward_magnitude=80.0).reward_magnitude == 80.0


def test_off_accepts_any_finite_explicit_magnitude(tmp_path: Path) -> None:
    experiment = tmp_path / "exp.toml"
    experiment.write_text("reward_magnitude = 50.0\n", encoding="utf-8")
    resolved = resolve(GRID, FAMILIES, [experiment_file_layer(experiment), cli({"reward": "off"})])
    assert resolved.config.reward_magnitude == 50.0
    assert make_config(reward="off").reward_magnitude == 0.0


def test_magnitude_default_follows_the_selected_device() -> None:
    base = make_resolved()
    assert base.config.reward_magnitude == 50.0
    off = resolve(GRID, FAMILIES, [cli({"reward": "off"})], base=base)
    assert off.config.reward_magnitude == 0.0
    assert off.source("reward_magnitude").kind == "device_default"


def test_layer_scopes_reject_misplaced_fields() -> None:
    with pytest.raises(ConfigError, match="device"):
        resolve(GRID, FAMILIES, [Layer("config", {"lsl_state": True}, "exp.toml",
                                       frozenset({"experiment", BOOTSTRAP}))])
    with pytest.raises(ConfigError, match="startup"):
        resolve(GRID, FAMILIES, [Layer(WEBUI, {"dashboard_port": 1}, "web form", PANEL_SCOPES)])
    with pytest.raises(ConfigError, match="unknown configuration key"):
        resolve(GRID, FAMILIES, [cli({"no_such_field": 3})])


def test_replay_classes_limit_a_layer() -> None:
    base = make_resolved()
    layer = Layer("replay_override", {"rows": 3}, "cli", replay_classes=frozenset({"host", "archive"}))
    with pytest.raises(ConfigError, match="replaying"):
        resolve(GRID, FAMILIES, [layer], base=base)


def test_a_base_keeps_its_sources_under_new_layers() -> None:
    base = make_resolved(rows=5)
    edited = resolve(GRID, FAMILIES, [Layer(WEBUI, {"cols": 6}, "web form", PANEL_SCOPES)], base=base)
    assert (edited.config.rows, edited.config.cols) == (5, 6)
    assert edited.source("rows").kind == "cli"
    assert edited.source("cols").kind == "webui"


# --- files -------------------------------------------------------------------
def test_device_files_must_not_overlap(tmp_path: Path) -> None:
    first = tmp_path / "a.toml"
    second = tmp_path / "b.toml"
    first.write_text("lsl_state = true\n", encoding="utf-8")
    second.write_text("lsl_state = false\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="both"):
        resolve(GRID, FAMILIES, [device_file_layer(first), device_file_layer(second)])


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("lsl_state = true\n", "device"),
        ("[input_devices.demo]\nspeed = 2.0\n", "device"),
        ("unknown_key = 1\n", "unknown"),
        ("[web_grid]\nrows = 3\n", "unknown"),
    ],
)
def test_experiment_files_hold_experiment_and_startup_keys(
    tmp_path: Path, body: str, message: str
) -> None:
    path = tmp_path / "exp.toml"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        resolve(GRID, FAMILIES, [experiment_file_layer(path)])


def test_device_files_hold_device_keys_only(tmp_path: Path) -> None:
    path = tmp_path / "devices.toml"
    path.write_text("rows = 3\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="experiment"):
        resolve(GRID, FAMILIES, [device_file_layer(path)])


def test_invalid_toml_reports_the_file(tmp_path: Path) -> None:
    path = tmp_path / "broken.toml"
    path.write_text("rows = = 3\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="broken.toml"):
        experiment_file_layer(path)


def test_shipped_examples_resolve() -> None:
    layers = [experiment_file_layer(CONFIGS / "default.toml")]
    layers += [
        device_file_layer(CONFIGS / name)
        for name in ("velocity_input.example.toml", "reward.example.toml", "lsl_outputs.example.toml")
    ]
    resolved = resolve(GRID, FAMILIES, layers)
    assert resolved.config.trials == 40
    centre = resolve(get_paradigm("center_out"), FAMILIES,
                     [experiment_file_layer(CONFIGS / "center_out.example.toml")])
    assert centre.config.target_count == 8


@pytest.mark.parametrize(
    "text",
    ["line\nbreak", 'quote " inside', "back\\slash", "C:\\data\\sub-01", "tab\there", "中文"],
)
def test_snapshot_round_trips_awkward_strings(tmp_path: Path, text: str) -> None:
    resolved = make_resolved(font=text.replace("\n", " ").strip() or "x",
                             lsl_state_stream=text.replace("\n", "_"),
                             output_dir=text.replace("\n", "_"))
    path = tmp_path / "session-config.toml"
    write_session_config(path, resolved, {"kind": "session", "id": "x"})
    document = parse_session_document(path.read_bytes(), str(path))
    assert document.config["lsl_state_stream"] == text.replace("\n", "_")
    assert document.config["output_dir"] == text.replace("\n", "_")


def test_snapshot_holds_typed_values_only(tmp_path: Path) -> None:
    resolved = make_resolved(rows=5, reward_magnitude=80.0, fullscreen=False)
    data = tomllib.loads(dumps_toml(session_document(resolved, {"kind": "session", "id": "x"})))
    assert data["session"]["schema_version"] == 1
    assert data["session"]["paradigm"] == "web_grid"
    config = data["config"]
    assert "dashboard_host" not in config
    assert type(config["rows"]) is int and type(config["reward_magnitude"]) is float
    assert config["fullscreen"] is False
    assert config["reward_devices"]["serial"]["port"] == "COM3"
    # The snapshot is for reproduction: metadata and values, no provenance.
    assert set(data) == {"session", "config"}


def test_dumps_rejects_values_toml_cannot_hold() -> None:
    with pytest.raises(ConfigError):
        dumps_toml({"x": None})


def test_session_documents_are_checked(tmp_path: Path) -> None:
    resolved = make_resolved()
    path = tmp_path / "s.toml"
    write_session_config(path, resolved, {"kind": "session", "id": "x"})
    text = path.read_text(encoding="utf-8")
    with pytest.raises(ConfigError, match="schema_version"):
        parse_session_document(text.replace("schema_version = 1", "schema_version = 2").encode(), "s")
    with pytest.raises(ConfigError, match=r"\[config\]"):
        parse_session_document(b"[session]\nschema_version = 1\n", "s")


def test_replayed_tables_must_be_complete() -> None:
    table = snapshot_table(make_config())
    del table["rows"]
    with pytest.raises(ConfigError, match="rows"):
        check_complete(WebGridConfig, table, {}, "s")
    full = snapshot_table(make_config())
    del full["reward_devices"]["serial"]["pin"]
    with pytest.raises(ConfigError, match="reward_devices.serial.pin"):
        check_complete(WebGridConfig, full, {"reward_devices": ("serial", "port", "baud", "pin")}, "s")


def test_snapshots_leave_out_start_up_settings() -> None:
    table = snapshot_table(make_config(dashboard_host="0.0.0.0"))
    assert not {"dashboard", "dashboard_host", "dashboard_port", "dashboard_open"} & set(table)
    # They are not session fields, so a snapshot holding them is rejected.
    with pytest.raises(ConfigError, match="unknown field"):
        check_complete(WebGridConfig, make_config().to_dict(), {}, "s")


def test_split_and_classify_tables() -> None:
    table = make_config(input="demo").to_dict()
    experiment, device = split_table(WebGridConfig, table)
    assert "rows" in experiment and "dashboard" in experiment and "lsl_state" not in experiment
    assert "lsl_state" in device and device["input_devices"] == {"demo": {"speed": 2.2}}
    assert classify_table(WebGridConfig, experiment) == "experiment"
    assert classify_table(WebGridConfig, device) == "device"
    assert classify_table(WebGridConfig, {"config": {}}) == "session"
    with pytest.raises(ConfigError, match="mixes"):
        classify_table(WebGridConfig, {"rows": 3, "lsl_state": True})


def test_serial_ports_with_surrounding_whitespace_are_rejected() -> None:
    # The snapshot must hold exactly the port the backend opens.
    with pytest.raises(ConfigError, match="whitespace"):
        make_config(reward_devices={"serial": {"port": " COM7 "}})
    assert make_config(reward="test", reward_devices={"serial": {"port": ""}})


def test_unknown_device_in_a_section_names_the_section_path() -> None:
    with pytest.raises(ConfigError) as info:
        make_config(reward_devices={"unknown": {}})
    assert info.value.path == "reward_devices.unknown"



def test_device_names_that_would_clash_as_flags_are_rejected() -> None:
    from bci_mi_paradigm.core.devices import DeviceFamily, DeviceSpec

    pin = Param("pin", "int", 1, "host")
    box_pin = Param("box_pin", "int", 1, "host")
    with pytest.raises(ValueError, match="--reward-ttl-box-pin"):
        DeviceFamily("reward", {
            "ttl_box": DeviceSpec("ttl_box", (pin,)),
            "ttl": DeviceSpec("ttl", (box_pin,)),
        })
    for bad in ("my__dev", "dev_", "Dev"):
        with pytest.raises(ValueError, match="invalid device name"):
            DeviceSpec(bad)
    with pytest.raises(ValueError, match="invalid parameter name"):
        DeviceSpec("dev", (Param("a__b", "int", 1, "host"),))


def test_a_device_flag_clashing_with_a_field_flag_is_rejected() -> None:
    import dataclasses

    from bci_mi_paradigm.app.cli_args import build_parser
    from bci_mi_paradigm.core.devices import DeviceFamilies, DeviceFamily, DeviceSpec
    from bci_mi_paradigm.core.params import param

    @dataclasses.dataclass(frozen=True)
    class Shadowed(WebGridConfig):
        input_dev_x: int = param(1, scope="experiment", replay="condition")

    class ShadowParadigm(type(GRID)):
        config_class = Shadowed

    shadow = DeviceFamily("input", {
        **FAMILIES["input"].devices,
        "dev": DeviceSpec("dev", (Param("x", "int", 1, "host"),)),
    })
    families = DeviceFamilies({"input": shadow, "reward": FAMILIES["reward"]})
    with pytest.raises(ValueError, match="--input-dev-x"):
        build_parser(ShadowParadigm(), families)


def test_sources_are_reported_as_kind_or_kind_and_file(tmp_path: Path) -> None:
    experiment = tmp_path / "exp.toml"
    experiment.write_text("rows = 5\n", encoding="utf-8")
    resolved = resolve(GRID, FAMILIES, [experiment_file_layer(experiment), cli({"cols": 6})])
    assert resolved.source("rows").text() == "config:exp"
    assert resolved.source("cols").text() == "cli"
    assert resolved.source("seed").text() == "default"


def test_every_source_kind_is_one_the_system_produces(tmp_path: Path) -> None:
    """No reserved kinds: each declared source kind occurs in a real resolution."""
    from bci_mi_paradigm.core.config_resolve import (
        IMPORT,
        REPLAY,
        REPLAY_OVERRIDE,
        SOURCE_KINDS,
        replace_sources,
    )

    experiment = tmp_path / "exp.toml"
    experiment.write_text("rows = 5" + chr(10), encoding="utf-8")
    devices = tmp_path / "devices.toml"
    devices.write_text("lsl_state = true" + chr(10), encoding="utf-8")
    run = resolve(GRID, FAMILIES, [
        experiment_file_layer(experiment),
        device_file_layer(devices),
        cli({"cols": 6}),
        Layer(WEBUI, {"trials": 3}, "web form", PANEL_SCOPES),
        Layer(IMPORT, {"blocks": 2}, "imported.toml"),
    ])
    replayed = resolve(
        GRID, FAMILIES, [Layer(REPLAY_OVERRIDE, {"subject": "sub-02"}, "cli")],
        base=replace_sources(run, REPLAY),
    )
    produced = {source.kind for source in (*run.sources.values(), *replayed.sources.values())}
    assert produced == set(SOURCE_KINDS)
