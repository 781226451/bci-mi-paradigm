"""Send run and log updates using independent cursors per HTTP connection."""

import json
import time
from collections.abc import Callable
from threading import Event

from ..core.control import RunQuery
from .log_buffer import LogBuffer

PUSH_INTERVAL = 0.1
LOG_POLL = 0.2
KEEPALIVE = 15.0


def stream(station: RunQuery, logs: LogBuffer, closed: Event, write: Callable[[bytes], None]) -> None:
    version = run_counter = -1
    offset = log_seq = 0
    lsl_key = None
    first = True
    heartbeat = time.monotonic() + KEEPALIVE
    while not closed.is_set():
        lines, newest = logs.since(log_seq)
        update = station.read_update(
            version, run_counter, offset, lsl_key, reset=first, log_changed=newest != log_seq,
        )
        if update is None:
            return
        version, run_counter, offset, lsl_key, payload = update
        if payload is not None:
            body = json.dumps({**payload, "logs": lines}, ensure_ascii=False, default=str)
            write(f"data: {body}\n\n".encode())
            log_seq = newest
            first = False
            heartbeat = time.monotonic() + KEEPALIVE
            if closed.wait(PUSH_INTERVAL):
                return
        elif time.monotonic() >= heartbeat:
            write(b": keepalive\n\n")
            heartbeat = time.monotonic() + KEEPALIVE
        station.wait_for_change(version, LOG_POLL)
