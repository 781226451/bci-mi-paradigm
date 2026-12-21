"""Send independent run and log increments to each connected browser."""

import json
import time
from collections.abc import Callable
from threading import Event

from ..core.control import RunQuery, TrialCursor
from .log_buffer import LogBuffer

PUSH_INTERVAL = 0.1
LOG_POLL = 0.2
KEEPALIVE = 15.0


def stream(
    query: RunQuery, logs: LogBuffer, closed: Event, write: Callable[[bytes], None], *, read_only: bool = False,
) -> None:
    version = -1
    cursor: TrialCursor | None = None
    log_seq = 0
    last_lsl = None
    last_sent = time.monotonic()
    while not closed.is_set():
        snapshot = query.snapshot(trials_from=cursor)
        if snapshot["closing"]:
            return
        lines, newest = logs.since(log_seq)
        lsl = snapshot["lsl"]
        sent = lsl["sent"] // max(1, int(lsl["rate"])) if lsl["live"] else lsl["sent"]
        lsl_key = (sent, lsl["consumers"], lsl["error"], lsl.get("cursor"))
        observed = snapshot["version"]
        if version != observed or newest != log_seq or lsl_key != last_lsl:
            log_seq, last_lsl = newest, lsl_key
            if read_only:
                snapshot = {**snapshot, "control": False}
            try:
                body = json.dumps(
                    {**snapshot, "reset": cursor is None, "logs": lines, "sse_error": None},
                    ensure_ascii=False, allow_nan=False,
                ).encode()
            except (TypeError, ValueError, RecursionError) as exc:
                body = json.dumps({"sse_error": str(exc), "logs": lines}).encode()
            else:
                cursor = (snapshot["run_id"], snapshot["trial_offset"] + len(snapshot["trials"]))
            write(b"data: " + body + b"\n\n")
            last_sent = time.monotonic()
            if closed.wait(PUSH_INTERVAL):
                return
        elif time.monotonic() - last_sent >= KEEPALIVE:
            write(b": keepalive\n\n")
            last_sent = time.monotonic()
        version = observed
        query.wait_for_change(version, LOG_POLL)
