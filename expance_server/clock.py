"""The game clock: one rate for the simulation and the views.

The world advances TICK_RATE times a second and every VIEW is drawn on a
tick (no looking ahead between ticks). Durations and rates in the code are
written in seconds and converted here, so the tick rate is one number:

    RESPAWN_TICKS = ticks(3.0)              # whole ticks, at least 1
    VEX_EVADE_CHANCE = chance(0.34)         # a 34 % chance each second, per tick
    DOCK_REPAIR = 0.2 * TICK                # a per-second rate, per tick

Only this module imports nothing from the package (protocol.py, tech.py and
combat.py use it).
"""
from __future__ import annotations

TICK_RATE = 16                 # ticks (and VIEWs) a second
TICK = 1.0 / TICK_RATE         # s a tick


def ticks(seconds: float) -> int:
    """Whole ticks in `seconds` (at least 1 for anything positive)."""
    if seconds <= 0:
        return 0
    return max(1, round(seconds * TICK_RATE))


def fticks(seconds: float) -> float:
    """Ticks in `seconds`, fractions kept (weapon cooldowns carry them over)."""
    return seconds * TICK_RATE


def seconds(n: float) -> float:
    """Ticks back to seconds."""
    return n / TICK_RATE


def chance(per_second: float) -> float:
    """The per-tick chance of something with a `per_second` chance each
    second (the same odds over a second, whatever the tick rate)."""
    p = min(1.0, max(0.0, per_second))
    return 1.0 - (1.0 - p) ** TICK
