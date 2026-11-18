"""Stimulus construction for the center-out window.

One :class:`Stimuli` instance owns every PsychoPy visual object.  It is built
once per session; the renderer only moves, colours and draws them.
"""

from __future__ import annotations

import math

from psychopy import visual
from psychopy.colors import Color

from ...core.i18n import Strings
from ...presentation.themes import Theme
from .config import CenterOutConfig
from .geometry import Field


def _rgb(color: str) -> list[float]:
    """Convert a hex colour to PsychoPy's -1..1 RGB space."""
    return list(Color(color, space="rgb").rgb)


def _arc_vertices(
    radius: float, progress: float
) -> list[tuple[float, float]]:
    """Clockwise arc from the top, ``progress`` of a full circle."""
    steps = max(2, int(64 * progress))
    points = []
    for i in range(steps + 1):
        angle = math.pi / 2 - 2 * math.pi * progress * i / steps
        points.append((radius * math.cos(angle), radius * math.sin(angle)))
    return points


class Stimuli:
    """All visual objects of the center-out screen, plus the intro page."""

    def __init__(
        self,
        win: visual.Window,
        field_geometry: Field,
        ui: float,
        font: str,
        strings: Strings,
        theme: Theme,
    ) -> None:
        self.win = win
        self.field = field_geometry
        self.ui = ui
        self.strings = strings
        self.theme = theme
        self.palette = theme.palette
        self.target_radius = field_geometry.target_radius_px
        cursor = theme.cursor
        self.cursor_radius = max(
            4.0 * ui,
            min(
                cursor.radius_max,
                max(cursor.radius_min, field_geometry.min_dim * 0.012),
            ),
        )

        self.center_ring = visual.Circle(
            win,
            radius=field_geometry.start_radius_px,
            edges=64,
            units="pix",
            lineColor=self.palette.muted,
            lineWidth=2.0 * ui,
            fillColor=None,
        )
        self.target_rings = [
            visual.Circle(
                win,
                radius=self.target_radius,
                edges=64,
                units="pix",
                pos=target.centre_px,
                lineColor=self.palette.muted,
                lineWidth=2.0 * ui,
                fillColor=None,
            )
            for target in field_geometry.targets
        ]
        self.target_fills = [
            visual.Circle(
                win,
                radius=self.target_radius * 0.92,
                edges=64,
                units="pix",
                pos=target.centre_px,
                fillColor=self._target_color(),
                lineColor=None,
                opacity=0.0,
            )
            for target in field_geometry.targets
        ]
        self.cursor_glow = visual.Circle(
            win,
            radius=self.cursor_radius * cursor.glow_radius_factor,
            edges=48,
            units="pix",
            fillColor=cursor.glow_color,
            lineColor=None,
            opacity=cursor.glow_opacity,
        )
        self.cursor = visual.Circle(
            win,
            radius=self.cursor_radius,
            edges=48,
            units="pix",
            fillColor=cursor.color,
            lineColor=cursor.edge,
            lineWidth=cursor.line_width,
        )
        self.dwell_arc = visual.ShapeStim(
            win,
            vertices=[(0.0, 0.0), (0.0, 0.0)],
            units="pix",
            closeShape=False,
            fillColor=None,
            lineColor=theme.dwell.line,
            lineWidth=4.0 * ui,
        )
        self.hint = visual.TextStim(
            win,
            text="",
            font=font,
            color=self.palette.text,
            height=18 * ui,
            units="pix",
            pos=(0.0, field_geometry.start_radius_px * 1.9),
        )
        self.countdown = visual.TextStim(
            win,
            text="",
            font=font,
            color=self.palette.text,
            height=30 * ui,
            units="pix",
            pos=(0.0, 0.0),
        )

        self.intro_title = self._text(font, 46 * ui, self.palette.text, (0, 260 * ui), bold=True)
        self.intro_subtitle = self._text(font, 22 * ui, self.palette.muted, (0, 210 * ui))
        self.intro_instructions = self._text(
            font, 19 * ui, self.palette.text, (0, 80 * ui), wrap=900 * ui
        )
        self.intro_formula = self._text(font, 16 * ui, self.palette.muted, (0, -60 * ui))
        self.intro_mode = self._text(font, 16 * ui, self.palette.muted, (0, -110 * ui))
        self.intro_start = self._text(font, 18 * ui, self.palette.accent, (0, -220 * ui))

    # ------------------------------------------------------------------
    def _target_color(self) -> list[float]:
        return _rgb(self.theme.target.colors[1])

    def _text(
        self,
        font: str,
        height: float,
        color: str,
        pos: tuple[float, float],
        *,
        wrap: float | None = None,
        bold: bool = False,
    ) -> visual.TextStim:
        return visual.TextStim(
            self.win,
            text="",
            font=font,
            color=color,
            height=height,
            units="pix",
            pos=pos,
            wrapWidth=wrap,
            bold=bold,
        )

    # ------------------------------------------------------------------
    def configure_intro_texts(self, config: CenterOutConfig) -> None:
        strings = self.strings
        instruction = (
            strings["instr_dwell"]
            if config.selection == "dwell"
            else strings["instr_click"]
        )
        self.intro_title.text = strings["title"]
        self.intro_subtitle.text = strings["subtitle"]
        self.intro_instructions.text = instruction
        self.intro_formula.text = strings["instr_metrics"]
        mode = config.input
        if mode == "mouse":
            self.intro_mode.text = strings["mode_mouse"]
        elif mode == "demo":
            self.intro_mode.text = strings["mode_demo"]
        elif mode == "joystick":
            self.intro_mode.text = strings.format("mode_joystick", port=config.joystick_port)
        elif mode == "lsl":
            self.intro_mode.text = strings.format(
                "mode_lsl", stream=config.lsl_velocity_stream
            )
        else:  # pragma: no cover - config validation rejects this
            self.intro_mode.text = ""
        self.intro_start.text = strings["start_hint"]

    # ------------------------------------------------------------------
    def show_target(self, index: int, *, active: bool, progress: float = 0.0) -> None:
        """Colour the ring for one target; hide every other fill."""
        for i, fill in enumerate(self.target_fills):
            if i == index:
                fill.opacity = 1.0 if active else 0.25
                fill.draw()
            else:
                fill.opacity = 0.0
        arc = self.dwell_arc
        target = self.field.targets[index]
        arc.pos = target.centre_px
        if active and progress > 0.01:
            arc.vertices = _arc_vertices(
                self.target_radius * 1.18, min(1.0, progress)
            )
            arc.draw()

    # ------------------------------------------------------------------
    def draw_centre(self, waiting: bool) -> None:
        ring = self.center_ring
        ring.lineColor = self.palette.accent if waiting else self.palette.muted
        ring.lineWidth = (3.5 if waiting else 2.0) * self.ui
        ring.draw()

    def draw_targets(self) -> None:
        for ring in self.target_rings:
            ring.draw()

    def draw_cursor(self, position: tuple[float, float], *, flash: bool = False) -> None:
        self.cursor_glow.pos = position
        self.cursor_glow.draw()
        self.cursor.pos = position
        if flash:
            self.cursor.fillColor = self.theme.cursor.flash
        else:
            self.cursor.fillColor = self.theme.cursor.color
        self.cursor.draw()

    def draw_intro(self) -> None:
        for stimulus in (
            self.intro_title,
            self.intro_subtitle,
            self.intro_instructions,
            self.intro_formula,
            self.intro_mode,
            self.intro_start,
        ):
            stimulus.draw()

    def draw_countdown(self, seconds: float) -> None:
        self.countdown.text = f"{math.ceil(seconds)}" if seconds > 0 else ""
        if self.countdown.text:
            self.countdown.draw()
