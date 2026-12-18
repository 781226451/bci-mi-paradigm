"""Validate the fields used to pair Web Grid state snapshots."""

import sys


def validate_sample(sample: dict, number: int) -> None:
    """Report the one-based sample position and the offending JSON field."""
    def require(condition: bool, field: str, expected: str) -> None:
        if not condition:
            raise ValueError(f"sample {number}: {field} must be {expected}")

    def string(value, field: str) -> None:
        require(isinstance(value, str) and bool(value.strip()), field, "a nonempty string")

    def count(value, field: str, minimum: int = 0) -> None:
        require(type(value) is int and value >= minimum, field, f"an integer >= {minimum}")

    def time(value, field: str) -> None:
        if value is not None:
            require(type(value) in (int, float) and 0 <= value <= sys.float_info.max,
                    field, "a finite nonnegative time in seconds")

    require(isinstance(sample, dict), "sample", "an object")
    if "schema" in sample:
        require(sample["schema"] == "bcimi.state/3", "schema", "bcimi.state/3")
    string(sample.get("run_id"), "run_id")
    string(sample.get("session_id"), "session_id")
    require(isinstance(sample.get("state"), dict), "state", "an object")
    require(type(sample.get("final")) is bool, "final", "a boolean")

    target = sample["state"].get("target")
    if target is not None:
        require(isinstance(target, dict), "state.target", "an object or null")
        require(isinstance(sample.get("progress"), dict), "progress", "an object")
        count(sample["progress"].get("block"), "progress.block", 1)
        count(target.get("index"), "state.target.index", 1)
        string(target.get("label"), "state.target.label")
        time(target.get("onset_s"), "state.target.onset_s")

    result = sample.get("last_trial")
    if result is not None:
        require(isinstance(result, dict), "last_trial", "an object or null")
        count(result.get("block"), "last_trial.block", 1)
        count(result.get("trial"), "last_trial.trial", 1)
        string(result.get("cell"), "last_trial.cell")
        string(result.get("reason"), "last_trial.reason")
        require(result.get("outcome") in ("hit", "timeout"), "last_trial.outcome", "hit or timeout")
        time(result.get("offset_s"), "last_trial.offset_s")
        time(result.get("rt"), "last_trial.rt")
        if result.get("misclicks") is not None:
            count(result["misclicks"], "last_trial.misclicks")

    if sample["final"]:
        require(isinstance(sample.get("metrics"), dict), "metrics", "an object")
        for field in ("attempts", "hits", "timeouts", "misclicks"):
            if field in sample["metrics"]:
                count(sample["metrics"][field], f"metrics.{field}")
        if "status" in sample:
            string(sample["status"], "status")
        if sample.get("error") is not None:
            require(isinstance(sample["error"], str), "error", "a string or null")
