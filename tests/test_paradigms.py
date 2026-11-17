"""The paradigm contract and the registry that exposes it."""

from __future__ import annotations

import argparse
import dataclasses

import pytest

from bci_mi_paradigm.core.config import BaseConfig
from bci_mi_paradigm.core.paradigm import Paradigm
from bci_mi_paradigm.core.protocols import Board, CursorTarget, TrialOutcome
from bci_mi_paradigm.paradigms import (
    DEFAULT_PARADIGM,
    get_paradigm,
    paradigm_names,
)
from bci_mi_paradigm.paradigms.web_grid.config import WebGridConfig
from bci_mi_paradigm.paradigms.web_grid.geometry import Cell, Layout
from bci_mi_paradigm.paradigms.web_grid.reporting import trial_row
from bci_mi_paradigm.paradigms.web_grid.session import Target, TrialResult


def make_trial() -> TrialResult:
    return TrialResult(
        index=1,
        cell=Cell(0, 0),
        required_button=1,
        onset=1.0,
        offset=2.0,
        outcome="hit",
        reason="click",
        correct=True,
        rt=1.0,
        misclicks=0,
        button=1,
        path_px=10.0,
        straight_px=10.0,
        path_efficiency=1.0,
        dwell=False,
    )


def test_registry_exposes_the_grid_task() -> None:
    assert paradigm_names() == ("web_grid", "center_out")
    assert DEFAULT_PARADIGM == "web_grid"
    paradigm = get_paradigm()
    assert isinstance(paradigm, Paradigm)
    assert paradigm.name == "web_grid"
    assert paradigm.title
    assert paradigm.description


@pytest.mark.parametrize("spelling", ["web_grid", "web-grid", " WebGrid "])
def test_paradigm_names_are_normalised(spelling: str) -> None:
    assert get_paradigm(spelling).name == "web_grid"


def test_unknown_paradigm_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown paradigm"):
        get_paradigm("p300")


def test_console_commands_are_accepted_as_paradigm_aliases() -> None:
    assert get_paradigm("centerout").name == "center_out"
    assert get_paradigm("webgrid").name == "web_grid"
    from bci_mi_paradigm.paradigms import canonical_paradigm_name

    assert canonical_paradigm_name("centerout") == "center_out"
    assert canonical_paradigm_name("webgrid") == "web_grid"
    assert canonical_paradigm_name("Center-Out") == "center_out"


def test_cli_paradigm_option_accepts_the_command_alias() -> None:
    from bci_mi_paradigm.app.cli_args import build_parser

    parser = build_parser(get_paradigm("center_out"))
    args = parser.parse_args(["--paradigm", "centerout"])
    assert args.paradigm == "center_out"


def test_config_class_is_a_base_config_subclass() -> None:
    paradigm = get_paradigm()
    assert issubclass(paradigm.config_class, BaseConfig)
    assert paradigm.config_class is WebGridConfig
    config = paradigm.config_class()
    assert config.title == "BCI Web-Grid"
    assert config.n_cells == config.rows * config.cols


def test_base_config_does_not_know_grid_fields() -> None:
    with pytest.raises(TypeError):
        BaseConfig(rows=8)  # type: ignore[call-arg]
    assert "rows" not in {field.name for field in dataclasses.fields(BaseConfig)}


def test_trial_fields_match_the_paradigm_row() -> None:
    paradigm = get_paradigm()
    assert set(paradigm.trial_fields) == set(trial_row(make_trial()))


def test_form_fields_belong_to_the_config_and_scopes() -> None:
    paradigm = get_paradigm()
    names = {field["name"] for field in paradigm.form_fields}
    config_fields = {field.name for field in dataclasses.fields(paradigm.config_class)}
    assert names <= config_fields
    for name in names:
        assert name in paradigm.field_scopes


def test_cli_arguments_round_trip_through_the_paradigm() -> None:
    paradigm = get_paradigm()
    parser = argparse.ArgumentParser()
    paradigm.add_cli_arguments(parser)
    args = parser.parse_args(
        ["--rows", "8", "--cols", "10", "--trials", "12", "--iti", "0.5"]
    )
    overrides = paradigm.cli_overrides(args)
    assert overrides == {
        "rows": 8,
        "cols": 10,
        "targets": 12,
        "iti": 0.5,
    }


def test_cli_accepts_paradigm_alias_spellings() -> None:
    from bci_mi_paradigm.app.cli_args import build_parser, load_config

    parser = build_parser()
    config = load_config(
        parser.parse_args(["--paradigm", "WebGrid", "--rows", "4", "--cols", "5"])
    )
    assert (config.rows, config.cols) == (4, 5)


def test_progress_and_description_come_from_the_paradigm() -> None:
    paradigm = get_paradigm()
    config = WebGridConfig(rows=6, cols=7, blocks=2, targets=3)
    progress = paradigm.progress(config)
    assert progress["blocks"] == 2
    assert progress["trials_per_block"] == 3
    assert progress["rows"] == 6
    description = paradigm.describe(config)
    assert "6x7" in description
    assert "2" in description


def test_web_grid_types_satisfy_the_shared_protocols() -> None:
    layout = Layout.create(1280, 800, 8, 8)
    assert isinstance(layout, Board)
    assert isinstance(make_trial(), TrialOutcome)
    target = Target(
        index=1,
        cell=Cell(0, 0),
        required_button=1,
        onset=0.0,
        start_px=(0.0, 0.0),
        centre_px=(0.0, 0.0),
    )
    assert isinstance(target, CursorTarget)
