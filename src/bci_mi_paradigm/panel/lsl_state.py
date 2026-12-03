"""LSL state stream publisher: one outlet per run, owned by one thread.

The panel opens the outlet once per run, in the run's startup step 2 ("开启
LSL"), with the configuration locked at step 1; it cannot be switched during the
run.  From then on only the publisher's own thread touches the outlet: the
periodic pushes, the consumer query, the final sample and closing.  Other
threads read the status it caches and ask it to close with :meth:`close`,
which never blocks - the end screen is drawn by the render loop, which must
not wait for liblsl.

The snapshot callable is bound to the run the outlet belongs to and returns
None once that run is over, so an outlet can never carry another run's
samples under its metadata.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from typing import Any

from loguru import logger

from ..recording.lsl import LslStateOutlet

Snapshot = Callable[[], dict[str, Any] | None]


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
    ) -> None:
        self.stream_name = stream_name
        self.rate = float(rate)
        self.source_id = source_id
        self._snapshot = snapshot
        # Created by the caller (step 2, before the paradigm window opens);
        # used only by this publisher's thread afterwards.
        self._outlet = outlet_factory(stream_name, metadata, source_id=source_id)
        # Status cached by the publisher thread for other threads to read.
        self.sent = 0
        self.consumers = 0
        self.error: str | None = None
        self._final: dict[str, Any] | None = None
        self._closing = threading.Event()
        self._closed = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="bcimi-lsl-state", daemon=True
        )

    # --- other threads ---------------------------------------------------
    def start(self) -> None:
        self._thread.start()

    def close(self, final: Mapping[str, Any] | None = None) -> None:
        """Ask the publisher to push ``final`` (if given) and close; returns at once."""
        if final is not None:
            self._final = dict(final)
        self._closing.set()

    def join(self, timeout: float | None = None) -> bool:
        """Wait until the outlet is closed; True when it is."""
        return self._closed.wait(timeout)

    # --- the publisher thread --------------------------------------------
    def _run(self) -> None:
        period = 1.0 / self.rate
        try:
            while not self._closing.wait(period):
                self._tick()
            if self._final is not None:
                try:
                    self._outlet.push(self._final)
                    self.sent = self._outlet.sent
                except Exception as exc:  # noqa: BLE001 - closing anyway
                    logger.debug("final LSL state push failed: {}", exc)
        finally:
            try:
                self._outlet.close()
            except Exception as exc:  # noqa: BLE001 - teardown must not fail
                logger.debug("could not close the LSL state outlet: {}", exc)
            self.consumers = 0
            self._closed.set()

    def _tick(self) -> None:
        try:
            document = self._snapshot()
            if document is not None:  # None: the run this outlet belongs to is over
                self._outlet.push(document)
                self.sent = self._outlet.sent
            self.consumers = self._outlet.consumers()
            self.error = None
        except Exception as exc:  # noqa: BLE001 - keep publishing
            self.error = f"{type(exc).__name__}: {exc}"
            logger.warning("LSL state push failed: {}", exc)
            self._closing.wait(1.0)
