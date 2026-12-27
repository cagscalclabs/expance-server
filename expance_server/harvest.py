"""Reactors that live off what is around them (tech.Collector) instead of fuel:

* HEAT (Thermal reactor): starlight, falling with the distance as it does for a
  solar pulse: x1 in Earth's sunlight, x3 where the autopilot stops at the Sun, more
  inside the heat that burns a ship;
* FIELD (Induction core): magnetic fields and charged gas: a magnetar, a gas giant,
  a nebula, and a little by a rocky world big enough to have a field;
* PULL (Gravity reactor): gravity: a planet's orbit, a big planet's better, a black
  hole's best.

gain() is how many times its rated output one makes where a ship or a station is. In
open space all of them make Collector.trickle and no more, whatever their state: enough
for life support and, slowly, to come back from a power failure. A docked ship gets the
rated output at least (the station's supply).
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from . import physics as PH
from . import vec as V
from .galaxy import MAGNETAR
from .gas import CLOUD_REACH, GIANT_REACH
from .magnetar import PEAK, surge
from .protocol import BodyKind
from .tech import FIELD, HEAT, PULL, Collector

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim

STAR_FIELD = 4.0               # x by a magnetar (60 ls away or nearer: magnetar.surge)
GIANT_FIELD, ROCK_FIELD = 1.5, 0.5     # x in a gas giant's orbit, in a rocky world's ...
ROCK_FIELD_R = 3_000e3         # ... of this radius (m) at least: a smaller core has gone cold
CLOUD_FIELD = 1.0              # x inside a nebula
PULL_REF = 1.0                 # m/s^2 for x1 (Earth's in high orbit: 1.1)


def _heat(sim: Sim, s: Ship) -> float:
    info, where = sim.galaxy.sector(s.sx, s.sy), sim.where(s.sx, s.sy)
    f = sum(PH.flux(info.bodies[i].lum, max(1.0, V.dist(s.pos, where[i]))) for i in info.hot)
    return math.sqrt(f / PH.SOLAR_CONSTANT)


def _field(sim: Sim, s: Ship) -> float:
    info, where = sim.galaxy.sector(s.sx, s.sy), sim.where(s.sx, s.sy)
    best = 0.0
    if info.env == MAGNETAR:
        best = STAR_FIELD * surge(V.dist(s.pos, where[0])) / PEAK
    for i, b in enumerate(info.bodies):
        if b.kind == BodyKind.NEBULA:
            if V.dist(s.pos, where[i]) <= b.radius * CLOUD_REACH:
                best = max(best, CLOUD_FIELD)
        elif b.kind == BodyKind.PLANET and b.radius >= ROCK_FIELD_R:
            near = b.radius * GIANT_REACH
            k = GIANT_FIELD if b.radius > PH.GAS_GIANT_R else ROCK_FIELD
            best = max(best, k * (near / max(near, V.dist(s.pos, where[i]))) ** 1.5)
    return best


def _pull(sim: Sim, s: Ship) -> float:
    return math.sqrt(V.length(sim.gravity(s)[0]) / PULL_REF)


_GAINS = {HEAT: _heat, FIELD: _field, PULL: _pull}


def gain(sim: Sim, s: Ship, tech) -> float:
    """x its rated output that a Collector makes where s is."""
    k = min(tech.most, _GAINS[tech.source](sim, s))
    return max(1.0, k) if s.docked is not None else k


def output(sim: Sim, s: Ship, tech) -> float:
    """PU/s that makes, undamaged."""
    return max(tech.trickle, tech.output * gain(sim, s, tech))


def now(sim: Sim, s: Ship | None, tech) -> list[tuple[str, str]]:
    """The line of its stats that says what it makes here."""
    return [("Here", f"{output(sim, s, tech):.1f} PU/s")] if s is not None and isinstance(tech, Collector) else []


__all__ = ["gain", "now", "output"]
