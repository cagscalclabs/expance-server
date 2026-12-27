"""Magnetar sectors (SectorInfo.env == MAGNETAR, one in each ring): a dead star
with a magnetic field that knocks out electronics, and those who live by it.

Every FLARE_TICKS the star bursts. The pulse is electric damage (combat.py): it
harms nothing, but a module charged past what it holds is scrambled, offline for
some seconds. It weakens with distance (surge()). The shield facing the star
takes it first; what is left goes into the side facing the star, and half of
that into all the others. Behind a planet or a moon there is none. Pilots are
warned WARN_S ahead. Ships in warp and docked ones feel nothing.

Magnars hunt pilots who stay out of warp there, in waves, and then comes the
Dynamo (as void.py's hunt goes). Flares do nothing to them, and refill the
Dynamo's shields. Its arc cannons carry several times the charge of a pilot's
(sim.Boss.surge).
"""
from __future__ import annotations

import dataclasses
import math
from typing import TYPE_CHECKING

from . import protocol as P
from . import vec as V
from .clock import TICK_RATE, ticks
from .combat import DK_ELECTRIC, HitReport, section_hit
from .galaxy import HOME, LS, MAGNETAR, SECTOR_HALF, danger
from .protocol import BodyKind
from .ships import MAGNAR_DESIGN
from .void import Voids

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim

MAGNAR, DYNAMO = "Magnar", "Magnar Dynamo"
FLARE_TICKS = ticks(150)
WARN_S = 10
FLASH_TICKS = ticks(1.5)       # space lights up this long (glow.py)
PEAK, PEAK_R = 90.0, 60.0 * LS  # the charge of a flare this close in, and nearer ...
LEAST = 5.0                    # ... past which it falls with the square root of the distance, to nothing here
ALL_ROUND = 0.5                # of what reaches the side facing the star: the other sides' share
FEED = 0.35                    # of its shields the Dynamo gets back from a flare
SURGE_BANKS = 2                # capacitor banks a pilots' station needs to take a flare (stations.py)


def surge(d: float) -> float:
    """The charge of a flare d metres from the star."""
    a = PEAK * math.sqrt(PEAK_R / max(PEAK_R, d))
    return a if a >= LEAST else 0.0


def flash(sim: Sim, env: str) -> float:
    """How much brighter the star is just now (0..1): it has burst."""
    if env != MAGNETAR or sim.ticks < FLARE_TICKS:
        return 0.0
    return max(0.0, 1.0 - sim.ticks % FLARE_TICKS / FLASH_TICKS)


def dynamo(sx: int, sy: int, pos=(0.0, 0.0, 0.0)):
    """The Dynamo of a magnetar sector, met at pos: (its sim.Boss, the damage it does)."""
    from .sim import DYNAMO_BOSS
    level, might = danger(sx, sy, pos)
    k = level / danger(HOME[0] + 1, HOME[1], (SECTOR_HALF, 0.0, 0.0))[0]
    return dataclasses.replace(DYNAMO_BOSS, key=f"{MAGNETAR}:{sx},{sy}", toughness=DYNAMO_BOSS.toughness * k,
                               bounty=round(DYNAMO_BOSS.bounty * k)), might


def way_to(sim: Sim, s: Ship) -> V.Vec | None:
    """The way from s to the first body of its sector (what bursts there); None: a
    planet, a moon or another star is in between."""
    info, where = sim.galaxy.sector(s.sx, s.sy), sim.where(s.sx, s.sy)
    to = V.sub(where[0], s.pos)
    far = V.length(to)
    way = V.mul(to, 1.0 / max(1.0, far))
    for i, b in enumerate(info.bodies):
        if b.kind == BodyKind.PLANET or i and b.kind == BodyKind.STAR:
            rel = V.sub(where[i], s.pos)
            along = V.dot(rel, way)
            if 0.0 < along < far and V.length(V.sub(rel, V.mul(way, along))) < b.radius:
                return None
    return to


class Magnetars(Voids):
    ENV, KIND = MAGNETAR, MAGNETAR
    WAVES, ESCORT = ((1, 1), (2, 2), (2, 3)), 1
    ARRIVE_TICKS = ticks(60)           # (time for a first flare)
    CLOAKED = False
    HELLO = "Magnetar: its flares knock modules offline. Shields up, or keep a planet in between."
    COMING, BOSS = "Contacts closing: Magnars!", "A Magnar Dynamo! Its arcs shut ships down."
    OVER = "The last of the Magnars is gone, for now. The star is not."

    def __init__(self, sim: Sim) -> None:
        super().__init__(sim)
        self.flares = self.warned = 0      # how many the clock has come to

    def _spawn(self, key: tuple[int, int], p: Ship) -> Ship:
        level, might = danger(*key, p.pos)
        return self.sim.spawn_vex(*key, V.ZERO, level=level, name=MAGNAR, design=MAGNAR_DESIGN, might=might)

    def _boss(self, key: tuple[int, int], p: Ship):
        return dynamo(*key, p.pos)

    def step(self) -> None:
        """Once a second."""
        super().step()
        now = self.sim.ticks
        n, w = now // FLARE_TICKS, (now + WARN_S * TICK_RATE) // FLARE_TICKS
        if w > self.warned:
            self.warned = w
            for s in self._there():
                if s.is_player and self._felt(s) > 0:
                    self.sim.send(s.id, P.Msg(P.Channel.ALERT, f"Magnetar flare in {WARN_S} seconds!"))
        if n > self.flares:
            self.flares = n
            for s in self._there():
                self._flare(s)

    def _there(self) -> list[Ship]:
        sim = self.sim
        return [s for s in list(sim.ships.values()) if s.in_space and s.docked is None and not s.warp
                and not s.ally and not s.drill and sim.galaxy.sector(s.sx, s.sy).env == MAGNETAR]

    def _felt(self, s: Ship) -> float:
        to = way_to(self.sim, s)
        return surge(V.length(to)) if to is not None else 0.0

    def _flare(self, s: Ship) -> None:
        sim = self.sim
        if s.clan == MAGNAR or s.boss is not None:
            for sec, most in s.facet_max().items() if s.boss is not None else ():
                s.facets[sec] = min(most, s.facets.get(sec, 0.0) + FEED * most)
            return
        to = way_to(sim, s)
        charge = surge(V.length(to)) if to is not None else 0.0
        if charge <= 0:
            return
        st = sim.station_ships.get(s.id)
        if st is not None:
            from .stations import takes_flare
            if takes_flare(sim, st, s):
                return
        body = s.frame.to_body(V.norm(to))
        facet = s.facet_for(body) if s.shield > 0 else None
        soak = min(charge, s.facets.get(facet, 0.0)) if facet is not None else 0.0
        if soak > 0:
            s.facets[facet] -= soak
        s.shield_cd = max(s.shield_cd, TICK_RATE)
        side = section_hit(body)
        rep = HitReport(side, DK_ELECTRIC)
        for sec in range(len(s.hull.sections)):
            s.hull.surge(sec, (charge - soak) * (1.0 if sec == side else ALL_ROUND), rep, spread=1.0)
        if s.is_player:
            sim.send(s.id, P.Msg(P.Channel.ALERT, "Flare! The shields took it." if soak >= charge
                                 else "Flare!" if rep.scrambled else "Flare! Your systems held."))
        sim._after_damage(s, rep, None)


__all__ = ["DYNAMO", "MAGNAR", "Magnetars", "dynamo", "flash", "surge", "way_to"]
