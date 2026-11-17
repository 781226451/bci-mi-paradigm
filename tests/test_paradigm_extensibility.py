"""A second, minimal paradigm must plug in without touching the shared layers.

This is the contract the framework promises: a paradigm subclasses
:class:`BaseConfig`, declares its field scopes/form entries/CLI flags, and the
CLI, the web panel and the recorder compose them automatically.
"""

from __future__ import annotations

import argparse
import dataclasses

from bci_mi_paradigm.app.cli_args import build_parser, load_config_resolved
from bci_mi_paradigm.core.config import BaseConfig
from bci_mi_paradigm.core.settings import (
    CONFIG_FILE_FIELDS,
    DEVICE_FIELDS,
    FIELD_SCOPES,
    SCOPE_EXPERIMENT,
)
from bci_mi_paradigm.panel import Station, coerce_params, form_groups, form_schema
from bci_mi_paradigm.recording.recorder import SessionRecorder


@dataclasses.dataclass(frozen=True)
class DummyConfig(BaseConfig):
    threshold: float = 0.5

    title = "Dummy Task"
    experiment_fields = CONFIG_FILE_FIELDS | {"threshold"}
    field_scopes = {**FIELD_SCOPES, "threshold": SCOPE_EXPERIMENT}
    config_fields = CONFIG_FILE_FIELDS | {"threshold"}
    device_fields = DEVICE_FIELDS


class DummyParadigm:
    name = "dummy"
    title = "Dummy Task"
    description = "A minimal paradigm used to prove the plugin contract."
    config_class = DummyConfig
    field_scopes = DummyConfig.field_scopes
    config_fields = DummyConfig.config_fields
    device_fields = DummyConfig.device_fields
    trial_fields = ("trial_index", "score")
    form_fields = (
        {"name": "threshold", "label": "阈值", "type": "float", "min": 0,
         "max": 1, "step": 0.05, "group": "任务"},
    )
    form_groups = ("任务",)
    webui_package = "webui_stub"

    def add_cli_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--threshold", type=float, help="demo threshold")

    def cli_overrides(self, args: argparse.Namespace) -> dict[str, float]:
        if args.threshold is None:
            return {}
        return {"threshold": args.threshold}

    def progress(self, config: BaseConfig) -> dict[str, object]:
        assert isinstance(config, DummyConfig)
        return {"blocks": config.blocks, "trials_per_block": 1}

    def describe(self, config: BaseConfig) -> str:
        return f"dummy threshold={config.threshold}"  # type: ignore[attr-defined]

    def run(self, config, recorder, monitor=None):  # noqa: D103 - protocol stub
        raise NotImplementedError

    def preview(self, config, path):  # noqa: D103 - protocol stub
        raise NotImplementedError


PARADIGM = DummyParadigm()


def test_form_is_composed_from_the_paradigm() -> None:
    fields = form_schema(PARADIGM)
    names = [field["name"] for field in fields]
    assert "threshold" in names
    # The paradigm's own groups come right after the session block.
    assert form_groups(PARADIGM)[:2] == ["会话", "任务"]
    threshold = next(field for field in fields if field["name"] == "threshold")
    assert threshold["group"] == "任务"


def test_coerce_params_uses_the_paradigm_config_class() -> None:
    config = coerce_params({"threshold": 0.75}, DummyConfig(), PARADIGM)
    assert isinstance(config, DummyConfig)
    assert config.threshold == 0.75


def test_cli_parser_accepts_the_paradigm_flags() -> None:
    parser = build_parser(PARADIGM)
    resolved = load_config_resolved(
        parser.parse_args(["--threshold", "0.9", "--blocks", "2"]), PARADIGM
    )
    assert isinstance(resolved.config, DummyConfig)
    assert resolved.config.threshold == 0.9
    assert resolved.config.blocks == 2
    assert resolved.sources["threshold"] == "cli"


def test_recorder_accepts_the_paradigm_columns(tmp_path) -> None:
    recorder = SessionRecorder(
        DummyConfig(output_dir=tmp_path, session="dummy"),
        trial_fields=PARADIGM.trial_fields,
        paradigm=PARADIGM.name,
    )
    try:
        recorder.trial({"trial_index": 1, "score": 0.5})
    finally:
        recorder.close()
    header = recorder.trials_path.read_text(encoding="utf-8-sig").splitlines()[0]
    assert header == "subject,session_id,block,trial_index,score"


def test_panel_composes_and_records_the_paradigm() -> None:
    station = Station(
        "127.0.0.1", 0, base_config=DummyConfig(), paradigm=PARADIGM,
        open_browser=False,
    )
    try:
        payload = station.run_config()
        assert payload["paradigm"]["name"] == "dummy"
        assert payload["paradigm"]["title"] == "Dummy Task"
        assert any(field["name"] == "threshold" for field in payload["schema"])
        assert payload["values"]["threshold"] == 0.5

        run_id = station._begin_run(DummyConfig(), "test")  # noqa: SLF001
        station._end_run(run_id, "finished", summary={})  # noqa: SLF001
        record = station._runs[-1]  # noqa: SLF001
        assert record["paradigm"] == "dummy"
        assert (record["blocks"], record["trials_per_block"]) == (1, 1)
        assert "rows" not in record
    finally:
        station.close()
