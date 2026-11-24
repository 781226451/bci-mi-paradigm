"""Session data files: config snapshot, event log, trial table and summary.

The recorder is paradigm-agnostic.  Events are free-form (their payload lives
in ``detail``); the trial table is the one place where a paradigm contributes
its own columns, passed as ``trial_fields`` when the recorder is created.  The
paradigm therefore owns the columns and the recorder owns the files.
"""

from __future__ import annotations

import csv
import json
import platform
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

from ..core.config import BaseConfig
from ..core.protocols import LabelledCell

_EVENT_FIELDS = [
    "subject",
    "session_id",
    "utc",
    "monotonic_s",
    "event",
    "block",
    "target_index",
    "cell",
    "row",
    "col",
    "x_norm",
    "y_norm",
    "button",
    "detail",
]

_BASE_TRIAL_FIELDS = ["subject", "session_id", "block"]

_REWARD_FIELDS = [
    "subject",
    "session_id",
    "block",
    "trial_index",
    "reward_id",
    "utc",
    "monotonic_s",
    "magnitude",
    "unit",
    "device_id",
    "payload",
    "wire",
    "description",
    "payload_schema",
    "status",
    "error",
    "reason",
]


_REWARD_DELIVERY_FIELDS = [
    "subject",
    "session_id",
    "block",
    "device_id",
    "reward_id",
    "status",
    "error",
    "latency_ms",
    "utc",
]


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _payload_text(payload: object) -> str:
    if payload is None:
        return ""
    if isinstance(payload, str):
        return payload
    return json.dumps(payload, ensure_ascii=False, default=str)


class SessionRecorder:
    """Writes one self-contained directory per session."""

    def __init__(
        self,
        config: BaseConfig,
        *,
        trial_fields: Sequence[str] = (),
        paradigm: str = "",
        psychopy_version: str = "",
        session_id: str | None = None,
        created_utc: str | None = None,
        sources: Mapping[str, str] | None = None,
        config_files: Mapping[str, str] | None = None,
    ) -> None:
        self.config = config
        self.sources = dict(sources or {})
        self.config_files = dict(config_files or {})
        self.trial_fields = tuple(trial_fields)
        self.session_id = session_id or config.session_id
        self.start_utc = created_utc or _utc_now()
        self.dir = self._allocate_dir(
            config.output_dir / config.subject / f"ses-{self.session_id}"
        )
        self.dir.mkdir(parents=True, exist_ok=False)

        meta = {
            "session_id": self.session_id,
            "created_utc": self.start_utc,
            "paradigm": paradigm,
            "python_version": sys.version,
            "psychopy_version": psychopy_version,
            "platform": platform.platform(),
            "config": config.to_dict(),
            "config_sources": self.sources,
            "config_files": self.config_files,
        }
        (self.dir / "config.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        self.events_path = self.dir / "events.csv"
        self.trials_path = self.dir / "trials.csv"
        self.rewards_path = self.dir / "rewards.csv"
        self.reward_delivery_path = self.dir / "reward_delivery.csv"
        self.summary_path = self.dir / "summary.json"

        self._events_file = self.events_path.open("w", newline="", encoding="utf-8-sig")
        self._trials_file = self.trials_path.open("w", newline="", encoding="utf-8-sig")
        self._rewards_file = self.rewards_path.open(
            "w", newline="", encoding="utf-8-sig"
        )
        self._reward_delivery_file = self.reward_delivery_path.open(
            "w", newline="", encoding="utf-8-sig"
        )
        self._events = csv.DictWriter(self._events_file, fieldnames=_EVENT_FIELDS)
        self._trials = csv.DictWriter(
            self._trials_file,
            fieldnames=[*_BASE_TRIAL_FIELDS, *self.trial_fields],
        )
        self._rewards = csv.DictWriter(self._rewards_file, fieldnames=_REWARD_FIELDS)
        self._reward_delivery = csv.DictWriter(
            self._reward_delivery_file, fieldnames=_REWARD_DELIVERY_FIELDS
        )
        self._events.writeheader()
        self._trials.writeheader()
        self._rewards.writeheader()
        self._reward_delivery.writeheader()
        self._events_file.flush()
        self._trials_file.flush()
        self._rewards_file.flush()
        self._reward_delivery_file.flush()
        self._closed = False
        self.closed_utc = ""
        self.block = 1  # current block, written into every row

    @staticmethod
    def _allocate_dir(preferred: Path) -> Path:
        if not preferred.exists():
            return preferred
        for index in range(2, 1000):
            candidate = preferred.with_name(f"{preferred.name}-{index}")
            if not candidate.exists():
                return candidate
        raise RuntimeError(
            f"could not allocate a session directory next to {preferred}"
        )

    # ------------------------------------------------------------------
    def event(
        self,
        name: str,
        t: float,
        *,
        x: float | None = None,
        y: float | None = None,
        button: int | None = None,
        cell: LabelledCell | None = None,
        target_index: int | None = None,
        detail: dict[str, Any] | str | None = None,
    ) -> None:
        if self._closed:
            return
        if isinstance(detail, dict):
            detail_text = json.dumps(detail, ensure_ascii=False)
        else:
            detail_text = detail or ""
        self._events.writerow(
            {
                "subject": self.config.subject,
                "session_id": self.session_id,
                "utc": _utc_now(),
                "monotonic_s": f"{t:.6f}",
                "event": name,
                "block": self.block,
                "target_index": target_index if target_index is not None else "",
                "cell": cell.label if cell else "",
                "row": cell.row + 1 if cell else "",
                "col": cell.col + 1 if cell else "",
                "x_norm": f"{x:.6f}" if x is not None else "",
                "y_norm": f"{y:.6f}" if y is not None else "",
                "button": button if button is not None else "",
                "detail": detail_text,
            }
        )
        self._events_file.flush()

    def trial(self, row: Mapping[str, Any]) -> None:
        """One row of ``trials.csv``; ``row`` supplies the paradigm's columns."""
        if self._closed:
            return
        payload = {
            "subject": self.config.subject,
            "session_id": self.session_id,
            "block": self.block,
            **row,
        }
        self._trials.writerow(payload)
        self._trials_file.flush()

    def reward(
        self,
        t: float,
        *,
        magnitude: float,
        unit: str,
        device_id: str,
        payload: object,
        wire: str,
        description: str,
        payload_schema: str,
        status: str,
        error: str | None,
        reason: str = "",
        trial_index: int | None = None,
        reward_id: int = 0,
    ) -> None:
        """One row per reward attempt (including immediate failures)."""
        if self._closed:
            return
        self._rewards.writerow(
            {
                "subject": self.config.subject,
                "session_id": self.session_id,
                "block": self.block,
                "trial_index": trial_index if trial_index is not None else "",
                "reward_id": reward_id,
                "utc": _utc_now(),
                "monotonic_s": f"{t:.6f}",
                "magnitude": magnitude,
                "unit": unit,
                "device_id": device_id,
                "payload": _payload_text(payload),
                "wire": wire,
                "description": description,
                "payload_schema": payload_schema,
                "status": status,
                "error": error or "",
                "reason": reason,
            }
        )
        self._rewards_file.flush()

    def reward_delivery(
        self,
        *,
        device_id: str,
        reward_id: int,
        status: str,
        error: str | None,
        latency_ms: float | None,
        utc: str,
    ) -> None:
        """Asynchronous backend outcome for one reward, keyed by ``reward_id``."""
        if self._closed:
            return
        self._reward_delivery.writerow(
            {
                "subject": self.config.subject,
                "session_id": self.session_id,
                "block": self.block,
                "device_id": device_id,
                "reward_id": reward_id,
                "status": status,
                "error": error or "",
                "latency_ms": (
                    f"{latency_ms:.3f}" if latency_ms is not None else ""
                ),
                "utc": utc,
            }
        )
        self._reward_delivery_file.flush()

    def write_summary(self, summary: dict[str, Any]) -> Path:
        self.closed_utc = _utc_now()
        payload = {
            "session_id": self.session_id,
            "created_utc": self.start_utc,
            "closed_utc": self.closed_utc,
            "config": self.config.to_dict(),
            "results": summary,
        }
        self._write_json(self.summary_path, payload)
        return self.summary_path

    def _write_json(self, path: Path, payload: dict[str, Any]) -> None:
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._events_file.close()
        self._trials_file.close()
        self._rewards_file.close()
        self._reward_delivery_file.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
