"""A second, minimal paradigm must plug in without touching the shared layers.

This is the contract the framework promises: a paradigm subclasses
:class:`BaseConfig`, declares each of its fields once with ``param()`` and
lists its form groups; the CLI, the web panel, the resolver and the recorder
compose them automatically.
"""

from __future__ import annotations

import dataclasses

import pytest

from bci_mi_paradigm.app.cli_args import build_parser, normalize_argv, resolve_run
from bci_mi_paradigm.app.families import build_device_families
from bci_mi_paradigm.core.config import BaseConfig
from bci_mi_paradigm.core.config_resolve import resolve
from bci_mi_paradigm.core.params import CONDITION, EXPERIMENT, ConfigError, Form, param
from bci_mi_paradigm.panel import form_groups, form_schema
from bci_mi_paradigm.recording.recorder import SessionRecorder
from conftest import current_view, finish_run, begin_run, make_station

SHARED_TASK_FIELDS = (
    "blocks", "block_rest", "max_seconds", "countdown_seconds", "seed", "require_clean_git",
)


@dataclasses.dataclass(frozen=True)
class DummyConfig(BaseConfig):
    threshold: float = param(
        0.5, scope=EXPERIMENT, replay=CONDITION, min=0, max=1,
        form=Form("阈值", step=0.05), help="demo threshold",
    )

    title = "Dummy Task"


class DummyParadigm:
    name = "dummy"
    title = "Dummy Task"
    command = "dummy"
    description = "A minimal paradigm used to prove the plugin contract."
    config_class = DummyConfig
    trial_fields = ("trial_index", "score")
    form_layout = (("任务", ("threshold", *SHARED_TASK_FIELDS)),)
    webui_package = "webui_stub"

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
FAMILIES = build_device_families()


def test_form_is_composed_from_the_paradigm() -> None:
    groups = form_groups(PARADIGM)
    # The paradigm's own groups come right after the session block.
    assert [title for title, _ in groups][:2] == ["会话", "任务"]
    schema = form_schema(PARADIGM, FAMILIES)
    task = next(group for group in schema["groups"] if group["title"] == "任务")
    threshold = next(field for field in task["fields"] if field["name"] == "threshold")
    assert (threshold["min"], threshold["max"], threshold["step"]) == (0, 1, 0.05)


def test_a_form_field_left_out_of_the_layout_is_rejected() -> None:
    class Incomplete(DummyParadigm):
        form_layout = (("任务", ("threshold",)),)

    with pytest.raises(ValueError, match="no form group"):
        form_groups(Incomplete())


def test_cli_flags_come_from_the_declaration() -> None:
    parser = build_parser(PARADIGM, FAMILIES, pinned=True)
    args = parser.parse_args(normalize_argv(["--threshold", "0.9", "--blocks", "2"]))
    resolved = resolve_run(args, PARADIGM, FAMILIES)
    assert isinstance(resolved.config, DummyConfig)
    assert resolved.config.threshold == 0.9
    assert resolved.config.blocks == 2
    assert resolved.source("threshold").kind == "cli"


def test_the_declared_range_is_enforced() -> None:
    from bci_mi_paradigm.core.config_resolve import Layer

    with pytest.raises(ConfigError, match="threshold"):
        resolve(PARADIGM, FAMILIES, [Layer("cli", {"threshold": 1.5}, "test")])


def test_recorder_accepts_the_paradigm_columns(tmp_path) -> None:
    config = resolve(PARADIGM, FAMILIES).config
    recorder = SessionRecorder(
        config,
        directory=tmp_path / "ses-dummy",
        session_id="dummy",
        trial_fields=PARADIGM.trial_fields,
    )
    try:
        recorder.trial({"trial_index": 1, "score": 0.5})
    finally:
        recorder.close()
    header = recorder.trials_path.read_text(encoding="utf-8-sig").splitlines()[0]
    assert header == "subject,session_id,block,trial_index,score"


def test_panel_composes_and_records_the_paradigm() -> None:
    station = make_station(PARADIGM)
    try:
        payload = station.config_payload()
        assert payload["paradigm"]["name"] == "dummy"
        assert payload["paradigm"]["title"] == "Dummy Task"
        names = [field["name"] for group in payload["schema"]["groups"] for field in group["fields"]]
        assert "threshold" in names
        assert payload["values"]["threshold"] == 0.5

        run_id = begin_run(station, station.draft, "test")
        finish_run(station, run_id, "finished", summary={})  # noqa: SLF001
        record = station.snapshot()["runs"][-1]  # noqa: SLF001
        assert record["paradigm"] == "dummy"
        assert (record["plan"]["blocks"], record["plan"]["trials_per_block"]) == (1, 1)
        assert "rows" not in record
    finally:
        station.close()
