"""Session data files: event log, trial table, reward journals and summary.

Paradigms can opt into structured event columns. Their trial table columns
are passed as ``trial_fields`` when the recorder is created.

The configuration snapshot (``session-config.toml``) is written by the session
start (:mod:`bci_mi_paradigm.app.session`) before this recorder exists; the
summary refers to it by name and hash instead of embedding the values again.
"""

from __future__ import annotations

import csv
import json
import math
import os
import shutil
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

from loguru import logger

from ..core.clicks import DiscardedClick, DiscardReason, UnresolvedClick
from ..core.config import BaseConfig
from ..core.protocols import LabelledCell
from ..errors import ErrorEvent, ReportedError, Severity
from .events import EVENT_FIELDS, SessionBoundaries, event_row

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


def _publish_directory(stage: Path, target: Path) -> None:
    """Rename once, including when a filesystem reports an ambiguous failure."""
    prepared = stage.stat()
    try:
        os.replace(stage, target)
    except OSError:
        # An existing path alone does not prove that this result was published.
        try:
            published = prepared.st_ino != 0 and os.path.samestat(prepared, target.stat())
        except OSError:
            published = False
        if not published:
            raise
        logger.warning("rename reported an error after publishing {}", target)


class SessionRecorder:
    """Writes the data files of one session into an allocated directory."""

    def __init__(
        self,
        config: BaseConfig,
        *,
        directory: Path,
        session_id: str,
        trial_fields: Sequence[str] = (),
        created_utc: str | None = None,
        config_file: str = "",
        config_sha256: str = "",
    ) -> None:
        self.config = config
        self.trial_fields = tuple(trial_fields)
        self.session_id = session_id
        self.start_utc = created_utc or _utc_now()
        self.config_file = config_file
        self.config_sha256 = config_sha256
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)

        self.result_dir = self.dir / "result"
        self.events_path = self.dir / "events.inprogress.csv"
        self.trials_path = self.dir / "trials.csv"
        self.rewards_path = self.dir / "rewards.csv"
        self.reward_delivery_path = self.dir / "reward_delivery.csv"
        self.summary_path = self.result_dir / "summary.json"
        self.finalized = False
        self.startup_error: ErrorEvent | None = None

        if self.result_dir.exists():
            raise FileExistsError(f"session result already exists: {self.result_dir}")
        self._events_file = self.events_path.open("x", newline="", encoding="utf-8-sig")
        self._trials_file = self.trials_path.open("w", newline="", encoding="utf-8-sig")
        self._rewards_file = self.rewards_path.open(
            "w", newline="", encoding="utf-8-sig"
        )
        self._reward_delivery_file = self.reward_delivery_path.open(
            "w", newline="", encoding="utf-8-sig"
        )
        self.event_fields = EVENT_FIELDS if config.structured_events else _EVENT_FIELDS
        self._events = csv.DictWriter(self._events_file, fieldnames=self.event_fields)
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
        self._lock = threading.Lock()  # the panel may log events from its thread
        # Clock of the ``monotonic_s`` column.  The session start sets it to the
        # stimulus clock before anything is written, so events written by the
        # recorder itself or by the panel share the time base of the trial events.
        self.clock: Callable[[], float] = time.monotonic
        self.boundaries = SessionBoundaries(self.now)
        self.trials_written = 0
        self._trial_keys: set[tuple[int, int]] = set()
        self.closed_utc = ""
        self.block = 1  # current block for new events, trials and reward attempts
        self._pending_reward_blocks: dict[int, int] = {}
        self._discarded_clicks: dict[int, Counter[DiscardReason]] = {}

    # ------------------------------------------------------------------
    def now(self) -> float:
        """The current time on this session's event clock."""
        return self.clock()

    def window_opened(self, *, width: int, height: int, screen: int, fullscreen: bool) -> None:
        """Record the window the session actually got (it may differ from the request)."""
        self.event(
            "window_opened",
            self.now(),
            detail={
                "width": int(width),
                "height": int(height),
                "screen": int(screen),
                "fullscreen": bool(fullscreen),
            },
        )

    def startup_failed(self, stage: str, error: BaseException) -> None:
        """Record which component could not be opened."""
        when = self.now()
        source = "lsl" if stage.startswith("lsl") else stage
        self.startup_error = error.event if isinstance(error, ReportedError) else ErrorEvent(
            source=source, code="connection_failed" if source == "input" else "open_failed",
            severity=Severity.CRITICAL, time_s=when, stage=stage,
            message=f"{type(error).__name__}: {error}",
        )
        self.event(
            "startup_failed",
            when,
            detail={"stage": stage, "error": f"{type(error).__name__}: {error}"},
        )

    # ------------------------------------------------------------------
    def input_failed(self, now: float, *, source: str, reason: str, error: str) -> None:
        """Distinguish input loss from a participant or operator abort."""
        self.event(
            "input_failed",
            now,
            detail={"source": source, "reason": reason, "error": error},
        )

    def record_error(self, event: ErrorEvent) -> None:
        """Use the producer's context even if the experiment has since advanced."""
        detail = {k: v for k, v in asdict(event).items()
                  if v is not None and k not in {"block", "trial", "time_s"}}
        if self.config.structured_events:
            self.behavior_event({
                "event": "error", "time_s": event.time_s, "block": event.block,
                "trial": event.trial, "detail": detail,
            })
            return
        with self._lock:
            if self._closed:
                return
            row = self._event_row("error", event.time_s, detail)
            row.update(block=event.block, target_index=event.trial)
            self._events.writerow(row)
            self._events_file.flush()

    def behavior_event(self, event: Mapping[str, Any]) -> None:
        with self._lock:
            if self._closed:
                return
            self._events.writerow(event_row(
                event, subject=self.config.subject, session_id=self.session_id, utc=_utc_now(),
            ))
            self._events_file.flush()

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
        if self.config.structured_events:
            self.behavior_event({
                "event": name, "time_s": t, "block": self.block, "trial": target_index,
                "cell": cell.label if cell else None, "row": cell.row + 1 if cell else None,
                "col": cell.col + 1 if cell else None, "x_norm": x, "y_norm": y,
                "button": button, "detail": detail,
            })
            return
        with self._lock:
            if self._closed:
                return
            row = self._event_row(name, t, detail)
            row.update(
                target_index=target_index, button=button,
                cell=cell.label if cell else "", row=cell.row + 1 if cell else "",
                col=cell.col + 1 if cell else "",
                x_norm=f"{x:.6f}" if x is not None else "",
                y_norm=f"{y:.6f}" if y is not None else "",
            )
            self._events.writerow(row)
            self._events_file.flush()

    def _event_row(self, name: str, t: float, detail: dict[str, Any] | str | None) -> dict[str, Any]:
        return {
            "subject": self.config.subject, "session_id": self.session_id,
            "utc": _utc_now(), "monotonic_s": f"{t:.6f}", "event": name, "block": self.block,
            "detail": json.dumps(detail, ensure_ascii=False) if isinstance(detail, dict) else detail or "",
        }

    def discarded_click(
        self, discarded: DiscardedClick, *, source: str, target_at_read: int | None
    ) -> None:
        """Record a discard without assigning it to the trial in the CSV row."""
        press = discarded.press
        occurred_at = press.timestamp
        if occurred_at is not None and not math.isfinite(occurred_at):
            occurred_at = None
        read_at = discarded.decided_at if press.read_at is None else press.read_at
        self.event(
            "click_discarded",
            discarded.decided_at,
            button=press.button,
            detail={
                "source": source,
                "reason": discarded.reason,
                "occurred_at_s": occurred_at,
                "read_at_s": read_at,
                "read_delay_ms": (
                    round((read_at - occurred_at) * 1000, 3)
                    if occurred_at is not None else None
                ),
                "last_processed_at_s": (
                    press.last_processed_at if isinstance(press, UnresolvedClick) else None
                ),
                "target_at_read": target_at_read,
                "eligible_from_s": discarded.eligible_from,
                "eligible_until_s": discarded.eligible_until,
            },
        )
        self._discarded_clicks.setdefault(self.block, Counter())[discarded.reason] += 1

    def discarded_click_counts(self, block: int) -> dict[DiscardReason, int]:
        counts = self._discarded_clicks.get(block)
        return dict(counts) if counts is not None else {}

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
        with self._lock:
            if self._closed:
                return
            index = row.get("trial_index")
            key = (self.block, index) if isinstance(index, int) else None
            if key is not None and key in self._trial_keys:
                raise ValueError(f"duplicate trial {key}")
            self._trials.writerow(payload)
            self._trials_file.flush()
            self.trials_written += 1
            if key is not None:
                self._trial_keys.add(key)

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
        with self._lock:
            if self._closed:
                return
            block = self.block
            self._rewards.writerow(
                {
                    "subject": self.config.subject,
                    "session_id": self.session_id,
                    "block": block,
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
            if status == "queued":
                self._pending_reward_blocks[reward_id] = block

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
        """Record the asynchronous outcome, leaving the block blank if unknown."""
        if self._closed:
            return
        with self._lock:
            if self._closed:
                return
            self._reward_delivery.writerow(
                {
                    "subject": self.config.subject,
                    "session_id": self.session_id,
                    "block": self._pending_reward_blocks.get(reward_id),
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
            self._pending_reward_blocks.pop(reward_id, None)

    def publish_result(
        self, summary: Mapping[str, Any], *, now: float | None = None,
        metrics: Mapping[str, Any] | None = None,
    ) -> None:
        """Seal the journals and publish events and summary in one directory rename.

        Web Grid always records the final session outcome, including startup
        failures and cancellations. Other paradigms supply their own end time.
        """
        with self._lock:
            if self._closed:
                raise RuntimeError("session recorder is already closed")
            try:
                self._close_files()
                self._publish(summary, now, metrics)
            except Exception as exc:
                # Retry from the original journal, never from the possibly
                # partial terminal event in the abandoned staging directory.
                error = f"{type(exc).__name__}: {exc}"
                if "lsl_frame" in summary:
                    # The experiment outcome is already sealed and may have
                    # reached LSL. Keep its status and timestamp on retry.
                    retry = dict(summary, publication_error=error)
                else:
                    retry = dict(summary, status="failed", error=summary.get("error") or error)
                try:
                    self._publish(retry, now, metrics)
                except Exception:
                    logger.exception("could not publish failure result; keeping the event journal")
                raise
            finally:
                self.finalized = True

    def _publish(
        self, summary: Mapping[str, Any], now: float | None, metrics: Mapping[str, Any] | None,
    ) -> None:
        closed_utc = _utc_now()
        payload = {
            "session_id": self.session_id,
            "created_utc": self.start_utc,
            "closed_utc": closed_utc,
            "config_file": self.config_file,
            "config_sha256": self.config_sha256,
            "results": summary,
        }
        journal = self.events_path
        stage = Path(tempfile.mkdtemp(dir=self.dir, prefix=".result-"))
        events = stage / "events.csv"
        document = stage / "summary.json"
        try:
            with document.open("x", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)
                handle.flush()
                os.fsync(handle.fileno())
            original = journal.stat()
            shutil.copyfile(journal, events)
            if events.stat().st_size != original.st_size:
                raise OSError("event journal changed or was incompletely copied")
            with events.open("a", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=self.event_fields)
                if self.config.structured_events:
                    terminal = {
                        **self.boundaries.event(final=True), "status": summary["status"],
                        "detail": {**(metrics or {}), "error": summary.get("error")},
                    }
                    writer.writerow(event_row(
                        terminal, subject=self.config.subject, session_id=self.session_id, utc=_utc_now(),
                    ))
                elif now is not None:
                    status = summary["status"]
                    event = {"finished": "run_end", "failed": "run_failed"}.get(status, "abort")
                    detail = {**(metrics or {}), "status": status, "error": summary.get("error")}
                    writer.writerow(self._event_row(event, now, detail))
                handle.flush()
                os.fsync(handle.fileno())
            # Both files are closed before renaming, including on Windows.
            _publish_directory(stage, self.result_dir)
        except BaseException:
            try:
                events.unlink(missing_ok=True)
                document.unlink(missing_ok=True)
                stage.rmdir()
            except OSError:
                logger.exception("could not remove unpublished result {}", stage)
            raise

        self.closed_utc = closed_utc
        self.events_path = self.result_dir / "events.csv"
        try:
            current = journal.stat()
            if (os.path.samestat(original, current) and original.st_size == current.st_size
                    and original.st_mtime_ns == current.st_mtime_ns):
                journal.unlink()
            else:
                logger.warning("keeping externally modified event journal {}", journal)
        except OSError:
            logger.warning("result published, but could not remove {}", journal)

    def _close_files(self) -> None:
        self._closed = True
        with ExitStack() as stack:
            for handle in (self._events_file, self._trials_file, self._rewards_file, self._reward_delivery_file):
                stack.callback(handle.close)

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._close_files()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


@contextmanager
def startup_stage(recorder: SessionRecorder | None, stage: str) -> Iterator[None]:
    """Record ``startup_failed`` with ``stage`` when opening a component fails.

    The paradigm runners open the window, input device and reward backend;
    wrapping each in this context manager tells the session's ``events.csv``
    which one could not be opened.
    """
    try:
        yield
    except Exception as exc:
        if recorder is not None:
            try:
                recorder.startup_failed(stage, exc)
            except Exception:
                logger.exception("could not record {} startup failure", stage)
        raise
