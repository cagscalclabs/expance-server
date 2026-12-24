"""The QI Drive (Quantum Interposition): the ship is where it was, and then it is
near its mark, anywhere on the map.

The mark is the course the pilot has set (a body, a station, a sector, a ship
they are after). A jump takes all its energy at once from the capacitor, more
than a ship without extra banks can hold, and lands at random within the
drive's radius of the mark, clear of every body. Unlike a warp field it does
not mind a gravity well. It needs cold guns, as warp does.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from . import protocol as P
from . import vec as V
from .clock import ticks
from .protocol import BodyKind, EventKind, WarpDrop
from .ships import PartId

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim

GUNS_COLD = ticks(3.0)         # after a shot
TRIES = 64
CLEAR = 1.5                    # body radii: no nearer to one than this
SHUNNED = (BodyKind.STAR, BodyKind.BLACK_HOLE)   # ... and of these, no nearer than the autopilot goes


def drive_of(s: Ship):
    """The best QI Drive aboard that works, or None."""
    return min(s.hull.working(PartId.QI_DRIVE), key=lambda m: m.tech.radius, default=None)


def jump(sim: Sim, s: Ship) -> bool:
    def no(text: str) -> bool:
        sim.send(s.id, P.Msg(P.Channel.SYSTEM, text))
        return False
    if not s.design.count(PartId.QI_DRIVE):
        return no("No QI Drive aboard.")
    m = drive_of(s)
    if m is None or s.blackout:
        return no("QI Drive offline.")
    c = s.course
    if c is None or c.follow:
        return no("QI Drive: set a course first. It takes you there.")
    if sim.ticks - s.last_fire < GUNS_COLD:
        return no("QI Drive: weapons hot.")
    if s.hull.stats.capacitor < m.tech.energy:
        return no(f"QI Drive: a jump takes {m.tech.energy:.0f} PU at once. You store "
                  f"{s.hull.stats.capacitor:.0f}.")
    if s.capacitor < m.tech.energy:
        return no(f"QI Drive: charging, {s.capacitor:.0f} of {m.tech.energy:.0f} PU.")
    to = _landing(sim, s, m.tech.radius)
    if to is None:
        return no("QI Drive: no clear space at the mark.")
    sx, sy, pos = to
    s.capacitor -= m.tech.energy
    sim._leave_orbit(s)
    if s.warp:
        sim._drop_warp(s, WarpDrop.PILOT)
    moved = (sx, sy) != (s.sx, s.sy)
    s.course, s.ap_warp, s.dock_req = None, None, None
    s.docked, s.berth, s.target = None, 0, 0
    s.sx, s.sy, s.pos = sx, sy, pos
    s.vel, s.fall, s.set_speed, s.ref = V.ZERO, V.ZERO, 0.0, -2
    if moved:
        sim.arrived(s)
    off = V.length(sim.rel_to(s, c.sx, c.sy, c.pos)) / 1000.0
    sim.send(s.id, P.Event(EventKind.COURSE_COMPLETE, c.body, 0))
    sim.send(s.id, P.Msg(P.Channel.ALERT, f"Interposition. You are {off:,.0f} km from your mark."))
    return True


def _landing(sim: Sim, s: Ship, radius: float) -> tuple[int, int, V.Vec] | None:
    """A random clear point within `radius` of the course's mark (and as far
    from it as the autopilot would stop, where that is far: a star)."""
    c = s.course
    if c.ship and (t := sim.ships.get(c.ship)) is not None:
        c.sx, c.sy, c.pos = t.sx, t.sy, t.pos
    info, where = sim.galaxy.sector(c.sx, c.sy), sim.where(c.sx, c.sy)
    if not c.ship and c.body != 0xFF and c.body < len(info.bodies):
        c.pos = sim.body_arrival(info, c.body)
    rng = sim.rng
    for _ in range(TRIES):
        off = V.norm(tuple(rng.gauss(0.0, 1.0) for _ in range(3)), (1.0, 0.0, 0.0))
        near = c.stop if c.stop > radius else 0.0
        at = V.add(c.pos, V.mul(off, near + radius * max(0.02, rng.random()) ** (1.0 / 3.0)))
        if all(b.mass <= 0 or V.dist(at, w) >= (sim.star_stop(b) * 0.99 if b.kind in SHUNNED
                                                else CLEAR * b.radius)
               for b, w in zip(info.bodies, where)):
            return c.sx, c.sy, at
    return None


__all__ = ["drive_of", "jump"]
