"""Solar flares from ordinary stars.

Each kind of star flares on its own schedule (FLARES). When one fires, every
ship in the sector within range that has line of sight to the star takes a
burst of heat — the same type as stellar warming but sudden and brief. Armor
does not help; shields soak it first. Ships in warp or docked feel nothing.
Starbases are affected the same way ships are.

Red dwarfs flare every 5 days; most others once a week; blue giants every 4 days.
Pulsars and magnetars are not in FLARES: their own modules handle them.

The timing of each star is deterministic from the sector seed, offset so not
every sector flares at the same moment.
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from . import protocol as P
from . import vec as V
from .clock import TICK_RATE, ticks
from .combat import DK_THERMAL, HitReport, section_hit
from .galaxy import LS
from .protocol import BodyKind

if TYPE_CHECKING:
    from .sim import Ship, Sim

_DAY = 86_400           # seconds in a day

# (period in s, peak heat, peak range in LS) per star look
_DATA = {
    "red":          (5 * _DAY,  18, 300),   # M dwarfs flare often though weakly
    "orange":       (7 * _DAY,  25, 400),
    "yellow":       (7 * _DAY,  30, 500),
    "white":        (7 * _DAY,  40, 600),
    "blue":         (7 * _DAY,  60, 800),
    "white dwarf":  (7 * _DAY,  22, 250),
    "red giant":    (7 * _DAY,  35, 700),
    "blue giant":   (4 * _DAY,  70, 1000),  # very magnetically active
}

FLARES: dict[str, tuple[int, float, float]] = {
    look: (ticks(s), float(heat), float(r) * LS)
    for look, (s, heat, r) in _DATA.items()
}

LEAST_HEAT = 2.0          # below this: nothing felt
WARN_S = 10               # warn this many seconds before the flare
FLASH_TICKS = ticks(2)    # star brightens this long (glow.py)


def flare_heat(look: str, d: float) -> float:
    """Heat delivered to a ship d metres from this kind of star."""
    if look not in FLARES:
        return 0.0
    _, peak, peak_r = FLARES[look]
    h = peak * math.sqrt(peak_r / max(peak_r, d))
    return h if h >= LEAST_HEAT else 0.0


def _offset(info_seed16: int, body_idx: int, period: int) -> int:
    """Phase offset (ticks) for body body_idx in a sector, stable across time."""
    return (info_seed16 * 1_000_003 + body_idx * 7_919) % period


def _flare_n(now: int, seed16: int, bi: int, period: int) -> int:
    """How many flares this star has had by tick `now`."""
    return (now - _offset(seed16, bi, period)) // period


def did_flare(now: int, seed16: int, bi: int, period: int) -> bool:
    """True if the flare fired since the last tick."""
    return _flare_n(now, seed16, bi, period) > _flare_n(now - TICK_RATE, seed16, bi, period)


def will_warn(now: int, seed16: int, bi: int, period: int) -> bool:
    """True if the warning should fire this tick (WARN_S seconds before the flare)."""
    lead = WARN_S * TICK_RATE
    return (_flare_n(now + lead, seed16, bi, period)
            > _flare_n(now + lead - TICK_RATE, seed16, bi, period))


def flash(sim: Sim, s: Ship) -> float:
    """Brightness contribution (0..1) of the brightest currently-flaring star
    in the ship's sector. Used by glow.py."""
    info = sim.galaxy.sector(s.sx, s.sy)
    best = 0.0
    for bi, b in enumerate(info.bodies):
        if b.look not in FLARES:
            continue
        period, _, _ = FLARES[b.look]
        adj = sim.ticks - _offset(info.seed16, bi, period)
        phase = adj % period
        if phase < FLASH_TICKS:
            best = max(best, 1.0 - phase / FLASH_TICKS)
    return best


def _way_to(sim: Sim, s: Ship, bi: int) -> V.Vec | None:
    """Vector from s to star bi; None if another body is in the way."""
    info = sim.galaxy.sector(s.sx, s.sy)
    where = sim.where(s.sx, s.sy)
    to = V.sub(where[bi], s.pos)
    far = V.length(to)
    way = V.mul(to, 1.0 / max(1.0, far))
    for i, b in enumerate(info.bodies):
        if i == bi:
            continue
        if b.kind in (BodyKind.PLANET, BodyKind.STAR):
            rel = V.sub(where[i], s.pos)
            along = V.dot(rel, way)
            if 0.0 < along < far and V.length(V.sub(rel, V.mul(way, along))) < b.radius:
                return None
    return to


class StellarFlares:
    """Applies solar flares from all ordinary stars in occupied sectors."""

    def __init__(self, sim: Sim) -> None:
        self.sim = sim

    def step(self) -> None:
        sim = self.sim
        now = sim.ticks
        # collect ships and their sectors, deduplicated by sector
        by_sector: dict[tuple[int, int], list[Ship]] = {}
        for s in list(sim.ships.values()):
            if s.in_space and s.docked is None and not s.warp and not s.ally and not s.drill:
                key = (s.sx, s.sy)
                by_sector.setdefault(key, []).append(s)
        for (sx, sy), ships in by_sector.items():
            info = sim.galaxy.sector(sx, sy)
            for bi, b in enumerate(info.bodies):
                if b.look not in FLARES:
                    continue
                period, _, _ = FLARES[b.look]
                if will_warn(now, info.seed16, bi, period):
                    for s in ships:
                        if s.is_player:
                            to = _way_to(sim, s, bi)
                            if to is not None:
                                sim.send(s.id, P.Msg(P.Channel.ALERT,
                                                     f"Solar flare from {b.name} in {WARN_S}s!"))
                if did_flare(now, info.seed16, bi, period):
                    for s in ships:
                        self._hit(s, bi)

    def _hit(self, s: Ship, bi: int) -> None:
        sim = self.sim
        to = _way_to(sim, s, bi)
        if to is None:
            return
        info = sim.galaxy.sector(s.sx, s.sy)
        b = info.bodies[bi]
        heat = flare_heat(b.look, V.length(to))
        if heat <= 0:
            return
        body = s.frame.to_body(V.norm(to))
        facet = s.facet_for(body) if s.shield > 0 else None
        charge = s.facets.get(facet, 0.0) if facet is not None else 0.0
        soak = min(charge, heat)
        if soak > 0:
            s.facets[facet] -= soak
        s.shield_cd = max(s.shield_cd, TICK_RATE)
        section = section_hit(body)
        s.hull.add_heat(section, heat - soak)
        s.heat_src, s.heat_at = b.name, sim.ticks
        rep = HitReport(section, DK_THERMAL)
        if s.is_player:
            msg = (f"Solar flare from {b.name}! Shields absorbed it." if soak >= heat
                   else f"Solar flare from {b.name}!")
            sim.send(s.id, P.Msg(P.Channel.ALERT, msg))
        sim._after_damage(s, rep, None)


__all__ = ["FLARES", "LEAST_HEAT", "WARN_S",
           "StellarFlares", "did_flare", "flare_heat", "flash", "will_warn"]
