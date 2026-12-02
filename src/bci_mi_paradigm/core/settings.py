"""Framework-wide constants shared by the configuration and the device layers.

Field scopes, replay classes and per-field constraints are declared on the
configuration classes themselves (see :mod:`.params` and :mod:`.config`).
"""

from __future__ import annotations

# Visual themes implemented by the presentation layer.
THEMES = ("dark", "classic")

# Physical range understood by the built-in timed-TTL reward backends.
REWARD_UNIT = "pulse_ms"
MIN_REWARD_MAGNITUDE = 1.0
MAX_REWARD_MAGNITUDE = 65535.0
MIN_REWARD_PIN = 0
MAX_REWARD_PIN = 158
