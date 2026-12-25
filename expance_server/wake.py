"""Ghosts: what hunts ships at warp in the space between sectors.

A pilot who crosses a border at warp, or comes within galaxy.BORDER of one,
may pick one up (CHANCE, one roll a crossing): it comes a few seconds later,
wherever the ship has got to, unless that has left warp. It slips into the ship's wake and rides it: it
holds its place behind the ship, however that turns, and fires at its stern.
Ship and Ghost share one warp field, so these two (and nobody else) can fire
at each other at warp, and only what bears aft reaches a Ghost.

It stays until it is destroyed, or outrun (TOP_WARP), or the ship leaves warp:

* a ship that drops out by itself loses it. On its way again within BACK_TICKS,
  it has the same Ghost behind it, as damaged as it was;
* a ship shot out of warp (its drive or its power gone) has it alongside, to
  finish the job: from there it fights like any raider.

Within a wake everything is kept relative to the pilot's ship: `carry` moves
the Ghost and the bolts, rounds and explosions of the fight on with it, and a
ship's velocity there is `Ship.drift` (Ship.seen_vel).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import protocol as P
from . import vec as V
from .clock import ticks
from .galaxy import BORDER, SECTOR_HALF, danger, ring_of
from .protocol import WarpDrop

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim

GHOST = "Ghost"
CHANCE = 0.25                  # a crossing
COME_TICKS = (ticks(1), ticks(6))      # after that roll: when it comes (at warp 12 a sector
#                                is only 12 s across)
BACK_TICKS = ticks(90)         # out of warp this long, a pilot has lost it
REJOIN_TICKS = ticks(6)        # back at warp: how soon it is there again
TOP_WARP = (12.0, 0.5)         # the factor it keeps up with: in ring 1, and a ring more (any one
#                                drive fit for trips between sectors; only stacked Corona drives beat it)
FAR = 8000.0                   # m behind: where it comes in
NEAR = (1500.0, 2400.0)        # ... and where it holds
SWAY = 0.45                    # to the sides: this share of the distance
CLOSE_SPEED, SWAY_SPEED = 1200.0, 220.0       # m/s, relative to the ship
MOVE_TICKS = (ticks(3), ticks(7))      # it picks another place this often
BURST_TICKS, REST_TICKS = ticks(6), ticks(5)     # it fires in bursts
GUN_TICKS = ticks(3.0)         # between shots of one gun
TOUGH = 2.0                    # its hull: x the ring's level (galaxy.danger)
LEFT = 200_000.0               # m: one left behind further off than this is gone
FORCED = (WarpDrop.POWER, WarpDrop.ENGINE)


@dataclass
class Chase:
    ghost: Ship
    until: int = 0             # out of the wake: when it gives up
    hidden: bool = False       # ... and it is nowhere to be seen meanwhile
    back: int = 0              # ... the pilot is at warp again: when it is there


def linked(a: Ship, b: Ship) -> bool:
    """Do these two share a warp field?"""
    return a.warp and b.warp and (a.wake == b.id or b.wake == a.id)


def silent(sim: Sim, s: Ship) -> bool:
    """At warp with nothing in the same field: no weapon of its fires."""
    return s.warp and not any(linked(s, o) for o in sim.ships.values())


def reaches(s: Ship, o: Ship) -> bool:
    """Can s, at warp or not, aim at o as far as warp goes?"""
    return not s.warp or linked(s, o)


def field_of(sim: Sim, s: Ship) -> int:
    """The pilot whose wake a shot from s flies in (0: none)."""
    return 0 if not s.warp else s.wake or (0 if silent(sim, s) else s.id)


def between(sim: Sim, s: Ship) -> tuple[int, int] | None:
    """In the space between two sectors: the one across the border."""
    for axis in (0, 1):
        if SECTOR_HALF - abs(s.pos[axis]) <= BORDER:
            step = 1 if s.pos[axis] > 0 else -1
            to = (s.sx + step, s.sy) if axis == 0 else (s.sx, s.sy + step)
            if sim.galaxy.valid(*to):
                return to
    return None


class Wakes:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self.chases: dict[int, Chase] = {}         # pilot -> the Ghost after them
        self.sector: dict[int, tuple[int, int]] = {}     # pilot at warp -> where, a second ago
        self.crossing: set[int] = set()            # pilots at a border who have had their roll
        self.coming: dict[int, tuple[int, int]] = {}     # pilot -> when one comes, and its ring

    # ---- once a second: who picks one up, and who has lost theirs
    def step(self) -> None:
        sim = self.sim
        for pid in [p for p in self.chases if p not in sim.players]:
            self._forget(pid)
        for pid in [p for p in self.sector if p not in sim.players]:
            self._calm(pid)
        for pid in sim.players:
            s = sim.ships.get(pid)
            if s is None or s.destroyed or not s.warp:
                self._calm(pid)
            else:
                self._cross(s)
            if s is not None and pid in self.chases:
                self._follow_up(s, self.chases[pid])

    def _calm(self, pid: int) -> None:
        """Not at warp: nothing is on its way."""
        self.sector.pop(pid, None)
        self.crossing.discard(pid)
        self.coming.pop(pid, None)

    def _cross(self, s: Ship) -> None:
        sim, pid, here = self.sim, s.id, (s.sx, s.sy)
        was = self.sector.get(pid, here)
        self.sector[pid] = here
        to = between(sim, s) or (was if was != here else None)     # (a fast ship is across, and far
        if to is None:                                             # from the border, within a second)
            self.crossing.discard(pid)
        elif pid not in self.crossing:
            self.crossing.add(pid)
            if pid not in self.chases and pid not in self.coming and sim.rng.random() < CHANCE \
                    and not sim.tempers.spared(pid, GHOST):
                self.coming[pid] = (sim.ticks + sim.rng.randint(*COME_TICKS),
                                    max(ring_of(*here), ring_of(*to)))
                return
        if pid in self.coming and sim.ticks >= self.coming[pid][0]:
            ring = self.coming.pop(pid)[1]
            if pid not in self.chases:
                self.haunt(s, ring)

    def haunt(self, s: Ship, ring: int) -> Ship:
        """A Ghost comes after s."""
        from .galaxy import HOME
        level, might = danger(HOME[0] + ring, HOME[1], (SECTOR_HALF, 0.0, 0.0))
        g = self.sim.spawn_ghost(s.sx, s.sy, s.pos, level * TOUGH, might)
        g.warp_top = TOP_WARP[0] + TOP_WARP[1] * (ring - 1)
        self.chases[s.id] = Chase(g)
        self._ride(s, g)
        return g

    def _ride(self, s: Ship, g: Ship) -> None:
        """g slips into s's wake, FAR behind."""
        self.sim.ships[g.id] = g
        self.chases[s.id].hidden = False
        g.wake, g.warp, g.awake = s.id, True, True
        g.offset = (-FAR, 0.0, 0.0)
        g.waypoint, g.ai_t, g.ai_age = None, 0, 0
        g.hostile.add(s.id)
        g.target = s.id
        s.target = g.id                      # (a pilot has no time to: their rear guns bear on it)
        self._place(s, g, 0.0)
        self.sim.send(s.id, P.Msg(P.Channel.ALERT, "Something is in your wake! Guard the stern."))

    def _follow_up(self, s: Ship, c: Chase) -> None:
        sim, g = self.sim, c.ghost
        here = sim.ships.get(g.id) is g
        if g.hull.dead or s.destroyed or not (here or c.hidden):
            return self._forget(s.id)
        if g.wake:
            return
        if s.warp and sim.tempers.spared(s.id, GHOST):
            return self._forget(s.id)
        if s.warp and sim.ticks < c.until:
            c.back = c.back or sim.ticks + REJOIN_TICKS
            if sim.ticks >= c.back and sim.warp_rating(g) >= 1.0:
                c.back = 0
                self._ride(s, g)
            return
        c.back = 0
        if here and sim.dist(s, g) <= LEFT:
            c.until = sim.ticks + BACK_TICKS       # still fighting it
        elif sim.ticks >= c.until:
            self._forget(s.id)

    def _forget(self, pid: int) -> None:
        g = self.chases.pop(pid).ghost
        if self.sim.ships.get(g.id) is g:
            self.sim.discard(g.id)

    # ---- every step, once the pilot's ship has moved
    def carry(self, s: Ship, was: tuple[int, int, V.Vec]) -> None:
        """s moved on from `was`: take its Ghost and their fight along."""
        sim, c = self.sim, self.chases.get(s.id)
        if c is None or c.ghost.wake != s.id:
            return
        g = c.ghost
        d = V.mul(sim.rel_to(s, *was), -1.0)
        for group in (sim.bolts.values(), sim.rockets.values(), sim.effects):
            for e in group:
                if e.wake != s.id:
                    continue
                e.pos = V.add(e.pos, d)
                if hasattr(e, "trail"):
                    e.trail = [(x, y, V.add(q, d)) for x, y, q in e.trail]
                sim._wrap(e)
        if g.id not in sim.ships:                 # destroyed
            return self._part(s, g)
        if not s.warp:
            return self._dropped(s, c)
        if sim.warp_rating(g) < 1.0 or sim._warp_effective(s) > g.warp_top:
            why = "is falling behind: you are too fast for it." if sim.warp_rating(g) >= 1.0 \
                else "drops out of warp behind you."
            self._part(s, g)
            sim.discard(g.id)
            del self.chases[s.id]
            sim.send(s.id, P.Msg(P.Channel.SYSTEM, f"The {g.name} {why}"))
            return
        if sim.tempers.relents(g, s):             # it has made its point
            self._part(s, g)
            sim.discard(g.id)
            del self.chases[s.id]
            return
        self._sway(g)
        self._place(s, g, sim.dt)
        self._shoot(s, g)

    def _part(self, s: Ship, g: Ship) -> None:
        """The field they shared is gone; shots in the air fly on."""
        g.wake, g.warp, g.drift = 0, False, V.ZERO
        for group in (self.sim.bolts.values(), self.sim.rockets.values(), self.sim.effects):
            for e in group:
                if e.wake == s.id:
                    e.wake = 0

    def _dropped(self, s: Ship, c: Chase) -> None:
        sim, g = self.sim, c.ghost
        self._part(s, g)
        c.until, c.back = sim.ticks + BACK_TICKS, 0
        if s.dropped in FORCED and not s.destroyed:
            g.vel, g.ref, g.fall = s.vel, -2, V.ZERO
            g.post = (g.sx, g.sy, g.pos)
            sim.send(s.id, P.Msg(P.Channel.ALERT, f"The {g.name} came out of warp with you!"))
            return
        sim.discard(g.id)
        c.hidden = True
        if not s.destroyed:
            sim.send(s.id, P.Msg(P.Channel.SYSTEM, f"The {g.name} shot past. It will not wait for long."))

    def _sway(self, g: Ship) -> None:
        """Where behind the ship it wants to be next."""
        rng = self.sim.rng
        g.ai_t -= self.sim.n
        if g.waypoint is None or g.ai_t <= 0:
            back = rng.uniform(*NEAR)
            g.waypoint = (-back, rng.uniform(-SWAY, SWAY) * back, rng.uniform(-SWAY, SWAY) * back)
            g.ai_t = rng.randint(*MOVE_TICKS)
        x, y, z = g.offset
        to = V.sub(g.waypoint, g.offset)
        along = max(-1.0, min(1.0, to[0] / (CLOSE_SPEED * self.sim.dt))) * CLOSE_SPEED * self.sim.dt
        side = (0.0, to[1], to[2])
        n, most = V.length(side), SWAY_SPEED * self.sim.dt
        if n > most:
            side = V.mul(side, most / n)
        g.offset = (x + along, y + side[1], z + side[2])

    def _place(self, s: Ship, g: Ship, dt: float) -> None:
        sim, f = self.sim, s.frame
        x, y, z = g.offset
        off = V.add(V.add(V.mul(f.fwd, x), V.mul(f.right, y)), V.mul(f.up, z))
        was = g.drift_at
        g.drift = V.mul(V.sub(off, was), 1.0 / dt) if dt > 0 and was is not None else V.ZERO
        g.drift_at = off
        g.sx, g.sy, g.pos = s.sx, s.sy, V.add(s.pos, off)
        g.vel, g.ref, g.fall = s.vel, s.ref, V.ZERO
        sim._wrap(g)
        g.frame = V.Frame(V.mul(off, -1.0), f.up)

    def _shoot(self, s: Ship, g: Ship) -> None:
        sim = self.sim
        g.capacitor, g.ratio = g.hull.stats.capacitor, 1.0     # (it lives off the wake)
        sim._reload(g)
        g.ai_age = (g.ai_age + sim.n) % (BURST_TICKS + REST_TICKS)
        if g.ai_age >= BURST_TICKS or -g.offset[0] > NEAR[1] * 1.2:
            return
        for w in g.weapons:
            if sim._fire(g, w):
                w.cooldown = max(w.cooldown, GUN_TICKS)


__all__ = ["CHANCE", "Chase", "GHOST", "Wakes", "between", "field_of", "linked", "reaches", "silent"]
