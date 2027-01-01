"""Pulsar sectors: a neutron star spinning fast enough to sweep a narrow beam
of radiation across the sector once every SWEEP_PERIOD seconds.

The beam rotates in the top-down (x-z) plane. Ships in the beam's arc take a
burst of heat as it passes through; armor does not help but shields do — the
facing shield soaks first, then the hull section heats up. Ships behind a
planet, moon, or companion star take nothing. Players are warned WARN_S seconds
before the beam reaches them.

Pulsars carry no garrison. The beam is the only hazard.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import protocol as P
from . import vec as V
from .clock import TICK_RATE, ticks
from .combat import DK_THERMAL, HitReport, section_hit
from .galaxy import LS
from .protocol import BodyKind

if TYPE_CHECKING:
    from .galaxy import SectorInfo
    from .sim import Ship, Sim

SWEEP_PERIOD = ticks(30)         # ticks for one full rotation
BEAM_HALF = math.radians(8.0)    # half-angle of the beam arc (~16° total)
PEAK_HEAT = 55.0                 # heat per pass at PEAK_R or closer
PEAK_R = 100.0 * LS              # reference distance (closest safe approach)
LEAST_HEAT = 2.0                 # below this: nothing felt
WARN_S = 5                       # warn this many seconds before the beam arrives

_TWO_PI = 2.0 * math.pi
# angular distance the beam sweeps each second (radians/s)
_SWEEP_RATE = _TWO_PI / (SWEEP_PERIOD / TICK_RATE)


def _beam_angle(now: int) -> float:
    return _TWO_PI * (now % SWEEP_PERIOD) / SWEEP_PERIOD


def _ship_angle(to: V.Vec) -> float:
    """Angular bearing from the pulsar to the ship in the x-z plane (0..2π)."""
    return math.atan2(to[0], -to[2]) % _TWO_PI


def _gap(a: float, b: float) -> float:
    """Signed angular distance from a to b (positive = b is ahead of sweep direction)."""
    d = (b - a) % _TWO_PI
    return d if d <= math.pi else d - _TWO_PI


def _crossed(prev: float, now: float, target: float) -> bool:
    """True if the angle advanced from prev to now swept through target."""
    if now >= prev:
        return prev <= target < now
    return target >= prev or target < now   # wrapped around 2π


def beam_heat(d: float) -> float:
    """Heat delivered per beam pass at distance d metres from the pulsar."""
    h = PEAK_HEAT * math.sqrt(PEAK_R / max(PEAK_R, d))
    return h if h >= LEAST_HEAT else 0.0


def _is_pulsar_sector(info) -> bool:
    return bool(info.bodies) and info.bodies[0].look == "pulsar"


def _way_to(sim: Sim, s: Ship) -> V.Vec | None:
    """Vector from s to the pulsar (body 0); None if any body is in the way."""
    info = sim.galaxy.sector(s.sx, s.sy)
    where = sim.where(s.sx, s.sy)
    to = V.sub(where[0], s.pos)
    far = V.length(to)
    way = V.mul(to, 1.0 / max(1.0, far))
    for i, b in enumerate(info.bodies):
        if i == 0:
            continue
        if b.kind in (BodyKind.PLANET, BodyKind.STAR):
            rel = V.sub(where[i], s.pos)
            along = V.dot(rel, way)
            if 0.0 < along < far and V.length(V.sub(rel, V.mul(way, along))) < b.radius:
                return None
    return to


def flash(sim: Sim, s: Ship) -> float:
    """Brightness contribution (0..1) of the pulsar to this ship's view right now.

    Returns non-zero only when the beam is sweeping through the ship's angle from
    the pulsar. Used by glow.py to brighten the star in the view.
    """
    info = sim.galaxy.sector(s.sx, s.sy)
    if not _is_pulsar_sector(info):
        return 0.0
    to = _way_to(sim, s)
    if to is None:
        return 0.0
    ship_ang = _ship_angle(to)
    beam_ang = _beam_angle(sim.ticks)
    gap = abs(_gap(beam_ang, ship_ang))
    fade = BEAM_HALF + math.radians(10.0)
    return max(0.0, 1.0 - gap / fade) if gap < fade else 0.0


class Pulsars:
    """Tracks the sweeping beam and applies heat hits once per second."""

    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self._warned: dict[int, int] = {}   # ship id -> tick of last warning sent

    def step(self) -> None:
        sim = self.sim
        now = sim.ticks
        beam_now = _beam_angle(now)
        beam_prev = _beam_angle(now - TICK_RATE)
        # radians the beam travels in WARN_S seconds
        warn_lead = _SWEEP_RATE * WARN_S

        for s in self._there():
            to = _way_to(sim, s)
            if to is None:
                continue
            dist = V.length(to)
            heat = beam_heat(dist)
            if heat <= 0:
                continue
            ship_ang = _ship_angle(to)

            # warn when the beam is WARN_S seconds behind the ship's angle
            warn_ang = (ship_ang - warn_lead) % _TWO_PI
            if (_crossed(beam_prev, beam_now, warn_ang)
                    and now - self._warned.get(s.id, -SWEEP_PERIOD) >= SWEEP_PERIOD // 2
                    and s.is_player):
                self._warned[s.id] = now
                sim.send(s.id, P.Msg(P.Channel.ALERT,
                                     f"Pulsar beam sweeping close — {WARN_S}s!"))

            if _crossed(beam_prev, beam_now, ship_ang):
                self._hit(s, to, heat)

    def _there(self) -> list[Ship]:
        sim = self.sim
        return [s for s in list(sim.ships.values())
                if s.in_space and s.docked is None and not s.warp
                and not s.ally and not s.drill
                and _is_pulsar_sector(sim.galaxy.sector(s.sx, s.sy))]

    def _hit(self, s: Ship, to: V.Vec, heat: float) -> None:
        sim = self.sim
        body = s.frame.to_body(V.norm(to))
        facet = s.facet_for(body) if s.shield > 0 else None
        charge = s.facets.get(facet, 0.0) if facet is not None else 0.0
        soak = min(charge, heat)
        if soak > 0:
            s.facets[facet] -= soak
        s.shield_cd = max(s.shield_cd, TICK_RATE)
        section = section_hit(body)
        s.hull.add_heat(section, heat - soak)
        s.heat_src, s.heat_at = sim.galaxy.sector(s.sx, s.sy).bodies[0].name, sim.ticks
        rep = HitReport(section, DK_THERMAL)
        if s.is_player:
            msg = ("Pulsar beam! The shields absorbed it." if soak >= heat
                   else "Pulsar beam! Turn the heated side to a radiator.")
            sim.warn_heat(s, "pulsar", msg)     # (the next passes: only the warning ahead of each)
        sim._after_damage(s, rep, None)


__all__ = ["Pulsars", "SWEEP_PERIOD", "BEAM_HALF", "WARN_S",
           "beam_heat", "flash", "_beam_angle", "_ship_angle", "_gap", "_crossed"]
