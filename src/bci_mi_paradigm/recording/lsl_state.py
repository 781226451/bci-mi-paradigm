"""LSL state stream publisher: one outlet per run, owned by one thread.

Session startup opens the outlet once per run, in the run's startup step 2 ("开启
LSL"), with the configuration locked at step 1; it cannot be switched during the
run.  The publisher's own thread owns the outlet for its whole life: it creates
it, pushes the periodic snapshots, queries the consumers, pushes the final
sample, gives it time to go out (``FINAL_LINGER_S``, when an inlet is
connected) and closes it.  No other thread ever holds the outlet, so there is no
moment when it exists without an owner - if the thread cannot start, no outlet
was created; if creating it fails, :meth:`start` raises that error.

Other threads read the status the thread caches and ask it to close with
:meth:`close`, which never blocks - the end screen is drawn by the render loop,
which must not wait for liblsl.

The snapshot callable is bound to the run the outlet belongs to and returns
None once that run is over, so an outlet can never carry another run's
samples under its metadata.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from loguru import logger

from ..errors import ErrorEvent, ErrorSink, Severity
from ..recording.lsl import LslStateOutlet

Snapshot = Callable[[], dict[str, Any] | None]

# How long start() waits for the publisher thread to create the outlet.
OPEN_TIMEOUT_S = 10.0
# How long the final sample is given to go out before the outlet is destroyed.
# liblsl sends asynchronously and destroying an outlet drops what it has not
# sent: closing right after the push lost the final sample to a local inlet in
# 4 of 10 trials, with 50 ms in none.  Only waited for when an inlet is
# connected; it runs on the publisher thread, never on the render loop.
FINAL_LINGER_S = 0.3


class LslStatePublisher:
    """Pushes one run's state snapshots over its own LSL outlet."""

    def __init__(
        self,
        snapshot: Snapshot,
        stream_name: str,
        rate: float,
        metadata: Mapping[str, Any] | None = None,
        *,
        source_id: str = "bcimi-state",
        outlet_factory: Callable[..., Any] = LslStateOutlet,
        open_timeout: float = OPEN_TIMEOUT_S,
        final_linger: float = FINAL_LINGER_S,
        error_sink: ErrorSink | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._error_sink = error_sink
        self._clock = clock
        self.stream_name = stream_name
        self.rate = float(rate)
        self.source_id = source_id
        self._snapshot = snapshot
        self._metadata = metadata
        self._outlet_factory = outlet_factory
        self._open_timeout = float(open_timeout)
        self._final_linger = float(final_linger)
        # Status cached by the publisher thread for other threads to read.
        self.sent = 0
        self.consumers = 0
        self.error: str | None = None
        self._final: dict[str, Any] | None = None
        self._open_error: BaseException | None = None
        self._opened = threading.Event()  # the thread created the outlet, or failed to
        self._closing = threading.Event()
        self._closed = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="bcimi-lsl-state", daemon=True
        )

    # --- other threads ---------------------------------------------------
    def start(self) -> None:
        """Start the thread and wait until it has created the outlet.

        Raises whatever kept the outlet from being created (the thread could
        not start, liblsl failed, the metadata was refused), or
        ``TimeoutError`` when creating it takes longer than ``open_timeout``;
        in every case - also when interrupted (Ctrl+C) - no outlet is left
        publishing.
        """
        try:
            self._thread.start()
        except BaseException:
            self._closed.set()  # nothing was created: nothing to wait for
            raise
        try:
            if not self._opened.wait(self._open_timeout):
                raise TimeoutError(
                    f"the LSL state outlet was not created within {self._open_timeout:g} s"
                )
            if self._open_error is not None:
                raise self._open_error
        except BaseException:
            # Timed out, failed, or interrupted while waiting (Ctrl+C):
            # nobody will own this publisher, so its thread closes the outlet
            # - now, or as soon as it appears - instead of publishing.
            self._closing.set()
            raise

    def close(self, final: Mapping[str, Any] | None = None) -> None:
        """Ask the publisher to push ``final`` (if given) and close; returns at once."""
        if final is not None:
            self._final = dict(final)
        self._closing.set()

    def join(self, timeout: float | None = None) -> bool:
        """Wait until the outlet is closed; True when it is."""
        return self._closed.wait(timeout)

    # --- the publisher thread --------------------------------------------
    def _report(self, code: str, exc: Exception, severity: Severity) -> None:
        if self._error_sink is None:
            logger.log(severity.name, "LSL state {}: {}", code, exc)
            return
        accepted = self._error_sink.report(ErrorEvent(
            source="lsl", code=code, message=f"{type(exc).__name__}: {exc}",
            time_s=self._clock(), severity=severity, stage="state", device_id=self.stream_name,
        ))
        if not accepted:
            self._closing.set()

    def _run(self) -> None:
        try:
            outlet = self._outlet_factory(
                self.stream_name, self._metadata, source_id=self.source_id
            )
        except BaseException as exc:  # handed to start(), which raises it
            self._open_error = exc
            self._opened.set()
            self._closed.set()
            return
        self._opened.set()
        period = 1.0 / self.rate
        try:
            while not self._closing.wait(period):
                self._tick(outlet)
            if self._final is not None:
                try:
                    outlet.push(self._final)
                    self.sent = outlet.sent
                    # Let it go out before the outlet is destroyed.
                    if self._final_linger > 0 and outlet.consumers():
                        time.sleep(self._final_linger)
                except Exception as exc:  # noqa: BLE001 - closing anyway
                    self.error = f"{type(exc).__name__}: {exc}"
                    self._report("session_end_failed", exc, Severity.ERROR)
        finally:
            try:
                outlet.close()
            except Exception as exc:  # noqa: BLE001 - teardown must not fail
                self._report("close_failed", exc, Severity.WARNING)
            self.consumers = 0
            self._closed.set()

    def _tick(self, outlet: Any) -> None:
        try:
            document = self._snapshot()
            if self._closing.is_set():
                # Closing was asked for while (or before) this sample was
                # built: the final sample describes that moment, and this one
                # may be newer - pushing it first would put it before the
                # final sample out of order.  The station makes the request
                # under the lock the snapshot needs, so a sample built after
                # the final one always sees it.
                return
            if document is not None:  # None: the run this outlet belongs to is over
                outlet.push(document)
                self.sent = outlet.sent
            self.consumers = outlet.consumers()
            self.error = None
        except Exception as exc:  # noqa: BLE001 - keep publishing
            self.error = f"{type(exc).__name__}: {exc}"
            self._report("state_push_failed", exc, Severity.WARNING)
            self._closing.wait(1.0)
