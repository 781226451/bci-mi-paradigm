"""The Web Grid event log uses actual stimulus times and only scored trials end."""

import csv
import json

import pytest

from bci_mi_paradigm.paradigms.web_grid.geometry import Layout
from bci_mi_paradigm.paradigms.web_grid.reporting import Reporter
from bci_mi_paradigm.paradigms.web_grid.session import SessionEngine
from bci_mi_paradigm.paradigms.web_grid.settings import TRIAL_FIELDS
from bci_mi_paradigm.recording.recorder import SessionRecorder
from conftest import make_config


@pytest.mark.parametrize("result", ["hit", "timeout", "aborted"])
def test_block_and_trial_events(tmp_path, result):
    cfg = make_config(trials=1, selection="click", trial_timeout=1., reward="off")
    layout = Layout.create(800, 600, cfg.rows, cfg.cols)
    engine = SessionEngine(cfg, layout)
    onset = 1.0123456789
    with SessionRecorder(cfg, directory=tmp_path, session_id="test", trial_fields=TRIAL_FIELDS) as rec:
        reporter = Reporter(cfg, layout, rec)
        try:
            target = engine.begin(1.)
            reporter.block_start(1., 1)
            engine.retime_onset(onset)
            reporter.target_onset(onset, block=1, target=target, cursor_px=(0., 0.))
            if result == "aborted":
                engine.abort(1.2)
            else:
                trial = engine.update(1.2 if result == "hit" else 2.3, *target.centre_px,
                                      [1] if result == "hit" else []).trial
                assert trial is not None
                reporter.trial(trial, block=1, next_phase="done", block_elapsed=trial.rt)
            reporter.block_end(2.3, 1, engine.summary(2.3), aborted=result == "aborted")
        finally:
            reporter.close()
        with rec.events_path.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
    names = [r["event"] for r in rows]
    assert names[:2] == ["block_start", "trial_start"] and names[-1] == "block_end"
    assert float(rows[1]["time_s"]) == onset
    assert rows[1]["trial"] == rows[1]["block"] == "1"
    assert json.loads(rows[1]["detail"])["target_position"] == list(target.centre_px)
    if result == "aborted":
        assert "trial_end" not in names and rows[-1]["status"] == "aborted"
        assert rec.trials_written == 0
    else:
        assert names[2:-1] == ["trial_end"] and rows[-1]["status"] == "finished"
        end = rows[2]
        assert end["trial"] == "1" and end["cell"] == target.cell.label
        assert end["outcome"] == result and end["reason"] == trial.reason
        assert float(end["time_s"]) == trial.offset
        assert float(end["rt"]) == round(trial.rt, 4) and end["misclicks"] == "0"
        if trial.end_px is not None:
            assert json.loads(end["end_position"]) == list(trial.end_px)
        assert rec.trials_written == 1
