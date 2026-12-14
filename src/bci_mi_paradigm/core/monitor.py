"""The monitoring interface the session start and the renderer publish to.

The core does not depend on the web panel: it only knows this protocol, which
``panel`` implements.  :class:`NullMonitor` is the "no panel" implementation.

A session starts in three steps (see :func:`bci_mi_paradigm.app.session.start_session`):

1. **locked** - the configuration is frozen, the snapshot written and the data
   files open (:meth:`SessionMonitor.session_locked`);
2. **streams** - the LSL state stream is opened
   (:meth:`SessionMonitor.streams_opened`);
3. **paradigm** - the paradigm opens its window and runs.

Before steps 2 and 3 the session asks :meth:`SessionMonitor.wait_step`; the
panel holds it there until the experimenter allows the step, while the
"no panel" monitor lets it through at once.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

STREAMS = "streams"
PARADIGM = "paradigm"
STEPS = (STREAMS, PARADIGM)


@runtime_checkable
class SessionMonitor(Protocol):
    """Live state sink used by the session start and the paradigm renderers."""

    @property
    def stop_requested(self) -> bool:
        """True when the experimenter asked to abort from the panel."""

    def session_locked(self, recorder: Any) -> None:
        """Step 1 done: the snapshot is written and the data files are open.

        ``recorder`` exposes ``dir``, ``session_id``, ``now()`` and
        ``event(name, t, detail=...)``.
        """

    def wait_step(self, step: str) -> bool:
        """Block until ``step`` (``"streams"`` or ``"paradigm"``) may start.

        Returns False when the session was aborted while waiting.
        """

    def streams_opened(self) -> Mapping[str, str | None]:
        """Step 2: the panel opens its LSL state stream here.

        Returns the streams the monitor opened (``{"state": name}``), recorded
        in the ``streams_opened`` event.  Raises when a wanted stream cannot be
        created: the session then fails before the paradigm opens.  The stream
        is opened from the locked configuration and cannot be switched for the
        rest of the run.
        """

    def update(self, **fields: Any) -> None: ...

    def cursor(self, x_px: float, y_px: float, fps: float | None = None) -> None: ...

    def add_trial(self, row: dict[str, Any], **fields: Any) -> None:
        """Publish the result and any associated live state together."""
        ...

    def set_blocks(self, blocks: list[dict[str, Any]]) -> None: ...

    def close(self) -> None: ...


class NullMonitor:
    """Monitoring disabled: accepts everything, publishes nothing, never waits."""

    stop_requested = False

    def session_locked(self, recorder: Any) -> None:
        return None

    def wait_step(self, step: str) -> bool:
        return True

    def streams_opened(self) -> Mapping[str, str | None]:
        return {}

    def update(self, **fields: Any) -> None:
        return None

    def cursor(self, x_px: float, y_px: float, fps: float | None = None) -> None:
        return None

    def add_trial(self, row: dict[str, Any], **fields: Any) -> None:
        return None

    def set_blocks(self, blocks: list[dict[str, Any]]) -> None:
        return None

    def close(self) -> None:
        return None
