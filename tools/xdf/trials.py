"""Pair Web Grid target onsets and results across state snapshots."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple, TypedDict

from .reader import state_samples
from .validation import validate_sample

TrialKey = tuple[str, int, int]  # run ID, block, trial


class Trial(TypedDict):
    run_id: str
    session_id: str
    block: int
    trial: int
    cell: str
    start_s: float
    end_s: float
    duration_ms: float
    outcome: str
    reason: str
    misclicks: int | None


class TrialResult(NamedTuple):
    cell: str
    outcome: str
    reason: str
    end_s: float | None
    misclicks: int | None
    rt: float | None


def load_trials(
    path: str | Path, *, include_failures: bool = False, strict: bool = False,
) -> tuple[list[Trial], list[str]]:
    """Load hits or all completed trials. Strict mode rejects any warnings."""
    return extract_trials(state_samples(path), include_failures=include_failures, strict=strict)


def extract_trials(
    samples: Iterable[dict], *, include_failures: bool = False, strict: bool = False,
) -> tuple[list[Trial], list[str]]:
    """Validate all trials before filtering. Times use the PsychoPy clock.

    Missing times skip the affected trial. Incomplete runs and inconsistent
    statistics produce warnings. With strict=True these raise ValueError.
    Malformed samples and contradictory trial records always raise ValueError.
    """
    onsets: dict[TrialKey, tuple[str, float] | None] = {}
    results: dict[TrialKey, TrialResult] = {}
    sessions: dict[str, str] = {}
    finals: dict[str, dict] = {}

    for number, sample in enumerate(samples, 1):
        validate_sample(sample, number)
        run_id = sample["run_id"]
        session_id = sample["session_id"]
        if sessions.setdefault(run_id, session_id) != session_id:
            raise ValueError(f"sample {number}: conflicting session IDs for run {run_id}")

        if target := sample["state"].get("target"):
            key = run_id, sample["progress"]["block"], target["index"]
            if (start_s := target.get("onset_s")) is None:
                onsets.setdefault(key, None)
            else:
                onset = target["label"], float(start_s)
                if onsets.get(key) not in (None, onset):
                    raise ValueError(f"sample {number}: conflicting onset snapshots for trial {key}")
                onsets[key] = onset

        last_trial: dict | None = sample.get("last_trial")
        if last_trial is not None:
            key = run_id, last_trial["block"], last_trial["trial"]
            offset: float | None = last_trial.get("offset_s")
            result = TrialResult(
                last_trial["cell"], last_trial["outcome"], last_trial["reason"],
                float(offset) if offset is not None else None, last_trial.get("misclicks"),
                last_trial.get("rt"),
            )
            if results.setdefault(key, result) != result:
                raise ValueError(f"sample {number}: conflicting results for trial {key}")

        if sample["final"]:
            if run_id in finals and finals[run_id] != sample:
                raise ValueError(f"sample {number}: conflicting final snapshots for run {run_id}")
            finals[run_id] = sample

    if not sessions:
        raise ValueError("Web Grid BciMiState streams contain no samples")

    rows: list[Trial] = []
    warnings: list[str] = []
    counts = {run_id: Counter() for run_id in sessions}
    for key, result in sorted(results.items()):
        run_id, block, trial = key
        totals = counts[run_id]
        totals["attempts"] += 1
        totals["hits" if result.outcome == "hit" else "timeouts"] += 1
        misclicks = result.misclicks
        if misclicks is None:
            totals["missing_misclicks"] += 1
        else:
            totals["misclicks"] += misclicks
        onset, end_s = onsets.get(key), result.end_s
        if onset is None or end_s is None:
            warnings.append(
                f"skipped {result.outcome} {run_id} block {block} trial {trial}: "
                "missing onset_s or offset_s"
            )
            continue
        cell, start_s = onset
        duration = end_s - start_s
        if cell != result.cell or duration < 0 or not math.isfinite(duration * 1000):
            raise ValueError(f"invalid target or time range for trial {key}")
        # Web Grid reports rt rounded to four decimal places in seconds.
        rt = result.rt
        if rt is not None and not math.isclose(duration, rt, rel_tol=0, abs_tol=0.000050001):
            warnings.append(f"trial {key}: duration {duration:.9f}s disagrees with last_trial.rt {rt}s")
        if result.outcome != "hit" and not include_failures:
            continue
        rows.append({
            "run_id": run_id,
            "session_id": sessions[run_id],
            "block": block,
            "trial": trial,
            "cell": cell,
            "start_s": start_s,
            "end_s": end_s,
            "duration_ms": duration * 1000,
            "outcome": result.outcome,
            "reason": result.reason,
            "misclicks": misclicks,
        })

    if missing_results := sum(key not in results for key in onsets):
        warnings.append(f"{missing_results} observed targets have no recorded result")
    for run_id, totals in counts.items():
        warnings.extend(_run_warnings(run_id, totals, finals.get(run_id)))
    if strict and warnings:
        raise ValueError("XDF validation failed: " + "; ".join(warnings))
    return rows, warnings


def _run_warnings(run_id: str, totals: Counter, final: dict | None) -> list[str]:
    if final is None:
        return [f"run {run_id} has no final sample; the export may be incomplete"]
    warnings = []
    status, error = final.get("status"), final.get("error")
    if status not in (None, "finished") or error:
        warnings.append(f"run {run_id} ended with status={status}, error={error}")
    for field in ("attempts", "hits", "timeouts", "misclicks"):
        expected = final["metrics"].get(field)
        if expected is None:
            continue
        if field == "misclicks" and totals["missing_misclicks"]:
            warnings.append(f"run {run_id}: missing trial misclicks, cannot verify total")
        elif expected != totals[field]:
            warnings.append(f"run {run_id} reported {expected} {field}, recorded {totals[field]}")
    return warnings
