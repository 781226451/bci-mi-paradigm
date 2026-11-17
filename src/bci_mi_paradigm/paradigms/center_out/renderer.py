"""Drawing routines for the center-out task."""

from __future__ import annotations

from psychopy import visual

from ...presentation.themes import Theme
from .geometry import Field
from .session import Phase, SessionEngine
from .stimuli import Stimuli

MISS_FLASH_S = 0.2


class Renderer:
    """Draws one frame for the current phase."""

    def __init__(
        self,
        win: visual.Window,
        field_geometry: Field,
        stimuli: Stimuli,
        theme: Theme,
    ) -> None:
        self.win = win
        self.field = field_geometry
        self.stimuli = stimuli
        self.theme = theme
        self._miss_until = 0.0
        self._flash_until = 0.0

    # ------------------------------------------------------------------
    def flash_miss(self, now: float) -> None:
        self._miss_until = now + MISS_FLASH_S
        self._flash_until = now + MISS_FLASH_S

    @property
    def cursor_flash_until(self) -> float:
        return self._miss_until

    def reset(self) -> None:
        self._miss_until = 0.0
        self._flash_until = 0.0

    # ------------------------------------------------------------------
    def draw_intro(self) -> None:
        self.stimuli.draw_intro()

    def draw_countdown(self, seconds: float) -> None:
        self.stimuli.draw_targets()
        self.stimuli.draw_centre(waiting=True)
        self.stimuli.draw_countdown(seconds)

    def draw_rest(self) -> None:
        self.stimuli.draw_targets()
        self.stimuli.draw_centre(waiting=False)

    def draw_done(self) -> None:
        return None

    # ------------------------------------------------------------------
    def draw_run(
        self,
        now: float,
        engine: SessionEngine,
        cursor_px: tuple[float, float],
    ) -> None:
        stimuli = self.stimuli
        stimuli.draw_targets()
        target = engine.target
        if target is not None and engine.phase in (Phase.WAIT_CENTER, Phase.RUNNING):
            stimuli.show_target(
                target.target.index,
                active=engine.phase is Phase.RUNNING,
                progress=engine.dwell_progress,
            )
        stimuli.draw_centre(engine.waiting_for_center)
        stimuli.hint.text = (
            stimuli.strings["hint_center"] if engine.waiting_for_center else ""
        )
        if stimuli.hint.text:
            stimuli.hint.draw()
        stimuli.draw_cursor(cursor_px, flash=now < self._flash_until)
