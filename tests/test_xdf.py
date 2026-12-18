"""Regression tests for the standalone Web Grid XDF tools."""

import csv
import json
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from tools.xdf import extract_trials, load_trials, state_samples, write_trials_csv


def chunk(tag, stream_id, payload):
    return struct.pack("<BIHI", 4, len(payload) + 6, tag, stream_id) + payload


def snapshot(index, *, outcome=None, final=False):
    start = float(index)
    target = {"label": "r1c2", "index": index, "onset_s": start}
    sample = {
        "schema": "bcimi.state/3", "run_id": "run-1", "session_id": "test",
        "progress": {"block": 1}, "state": {"target": target}, "final": final,
    }
    if outcome:
        sample["last_trial"] = {
            "block": 1, "trial": index, "cell": target["label"], "outcome": outcome,
            "reason": "click" if outcome == "hit" else "trial_timeout",
            "misclicks": 1, "rt": 0.25, "offset_s": start + 0.25,
        }
    if final:
        sample["state"]["target"] = None
        sample["status"] = "finished"
        sample["metrics"] = {"attempts": 2, "hits": 1, "timeouts": 1, "misclicks": 2}
    return sample


@pytest.fixture
def recording(tmp_path):
    header = (
        b"<info><type>BciMiState</type><channel_count>1</channel_count>"
        b"<channel_format>string</channel_format>"
        b"<desc><session><paradigm>web_grid</paradigm></session></desc></info>"
    )
    samples = [
        snapshot(1), snapshot(1, outcome="hit"), snapshot(1, outcome="hit"),
        snapshot(2), snapshot(2, outcome="timeout", final=True),
    ]
    payload = bytearray([1, len(samples)])
    for sample in samples:
        encoded = json.dumps(sample).encode()
        payload.extend(struct.pack("<BdBI", 8, 1234.0, 4, len(encoded)))
        payload.extend(encoded)
    path = tmp_path / "state.xdf"
    path.write_bytes(
        b"XDF:" + chunk(2, 1, header) + chunk(2, 2, b"<info><type>EEG</type></info>")
        + chunk(3, 2, b"unrelated data") + chunk(3, 1, payload)
    )
    return path


def test_load_and_filter_trials(recording):
    hits, warnings = load_trials(str(recording), strict=True)
    assert not warnings
    assert len(hits) == 1
    assert hits[0]["start_s"] == 1.0
    assert hits[0]["end_s"] == 1.25
    assert hits[0]["duration_ms"] == 250.0
    assert hits[0]["misclicks"] == 1
    rows, warnings = extract_trials(state_samples(recording), include_failures=True)
    assert not warnings
    assert rows == load_trials(recording, include_failures=True)[0]
    assert [row["outcome"] for row in rows] == ["hit", "timeout"]
    assert rows[1]["reason"] == "trial_timeout"


def test_missing_and_conflicting_snapshots():
    rows, warnings = extract_trials([snapshot(1), snapshot(2, outcome="timeout", final=True)],
                                    include_failures=True)
    assert not rows
    assert any("missing onset_s" in warning for warning in warnings)
    assert any("no recorded result" in warning for warning in warnings)
    with pytest.raises(ValueError, match="conflicting results"):
        extract_trials([snapshot(1, outcome="hit"), snapshot(1, outcome="timeout")])


def test_reject_truncated_recording(recording):
    recording.write_bytes(recording.read_bytes()[:-1])
    with pytest.raises(ValueError, match="truncated"):
        load_trials(recording)


def test_legacy_import_outside_checkout(recording):
    src = Path(__file__).resolve().parents[1] / "src"
    code = """
import sys
sys.path.insert(0, sys.argv[1])
before = sys.path.copy()
from bci_mi_paradigm.paradigms.web_grid.xdf import load_trials
assert sys.path == before
assert len(load_trials("state.xdf")[0]) == 1
"""
    subprocess.run([sys.executable, "-I", "-S", "-c", code, str(src)],
                   cwd=recording.parent, check=True)


@pytest.mark.parametrize("include_failures", [False, True])
def test_export_and_command_line(recording, include_failures):
    root = Path(__file__).resolve().parents[1]
    rows, _ = load_trials(recording, include_failures=include_failures)
    expected = recording.with_suffix(".expected.csv")
    write_trials_csv(expected, iter(rows), include_misclicks=include_failures)
    with pytest.raises(FileExistsError):
        write_trials_csv(expected, rows)
    with expected.open(encoding="utf-8-sig", newline="") as file:
        exported = list(csv.DictReader(file))
    assert len(exported) == (2 if include_failures else 1)
    assert ("misclicks" in exported[0]) == include_failures
    assert exported[0]["start_s"] == "1.000000000"

    for name, entry in (
        ("module", ["-m", "tools.xdf.cli"]),
        ("legacy", [str(root / "scripts" / "extract_successful_trials.py")]),
    ):
        output = recording.with_suffix(f".{name}.csv")
        cmd = [sys.executable, "-S", *entry, str(recording), "--strict", "-o", str(output)]
        if include_failures:
            cmd.append("--include-failures")
        subprocess.run(cmd, cwd=root, check=True, capture_output=True)
        assert output.read_bytes() == expected.read_bytes()


def test_timeout_validated_before_filtering(recording):
    samples = list(state_samples(recording))
    result = samples[-1]["last_trial"]
    result["rt"] = 0.2501
    rows, warnings = extract_trials(samples)
    assert len(rows) == 1 and "last_trial.rt" in warnings[0]
    with pytest.raises(ValueError, match="last_trial.rt"):
        extract_trials(samples, strict=True)
    result["offset_s"] = 1.0
    with pytest.raises(ValueError, match="time range"):
        extract_trials(samples)
    result.pop("offset_s")
    with pytest.raises(ValueError, match="missing onset_s or offset_s"):
        extract_trials(samples, strict=True)


@pytest.mark.parametrize("field", ["attempts", "hits", "timeouts", "misclicks"])
def test_final_counts_use_all_unique_results(recording, field):
    samples = list(state_samples(recording))
    samples[-1]["metrics"][field] += 1
    rows, warnings = extract_trials(samples)
    assert len(rows) == 1 and field in warnings[0]
    with pytest.raises(ValueError, match=field):
        extract_trials(samples, strict=True, include_failures=True)


@pytest.mark.parametrize("field,value", [("status", "aborted"), ("error", "device disconnected")])
def test_unfinished_run(recording, field, value):
    samples = list(state_samples(recording))
    samples[-1][field] = value
    with pytest.raises(ValueError, match=value):
        extract_trials(samples, strict=True)


@pytest.mark.parametrize("field,value", [
    ("state", None), ("progress.block", True), ("state.target.index", 0),
    ("state.target.onset_s", float("nan")), ("last_trial", []),
    ("last_trial.outcome", "unknown"), ("last_trial.misclicks", -1),
    ("last_trial.offset_s", "invalid"), ("last_trial.rt", float("inf")),
])
def test_invalid_sample_identifies_field(recording, field, value):
    samples = list(state_samples(recording))
    obj = samples[1]
    *parents, name = field.split(".")
    for part in parents:
        obj = obj[part]
    obj[name] = value
    with pytest.raises(ValueError, match=f"sample 2: {field}"):
        extract_trials(samples)


def test_strict_cli_leaves_no_csv(recording):
    # Replace the final flag without changing any XDF chunk lengths.
    recording.write_bytes(recording.read_bytes().replace(b'"final": true', b'"final":false'))
    output = recording.with_suffix(".csv")
    root = Path(__file__).resolve().parents[1]
    cmd = [sys.executable, "-S", "-m", "tools.xdf.cli", str(recording), "-o", str(output)]
    failed = subprocess.run([*cmd, "--strict"], cwd=root, capture_output=True, text=True)
    assert failed.returncode == 2 and "no final sample" in failed.stderr
    assert not output.exists()
    normal = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=True)
    assert "no final sample" in normal.stderr and output.exists()
