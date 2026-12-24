"""The auto-repair module (PartId.AUTO_REPAIR): it mends a ship's damaged
modules from inside, also in a fight: one at a time, the worst off first and
then to the end, for a PU of the capacitor's charge a point. Knocked out
itself, it mends nothing; hull and armor are the workshop's (workshop.py)."""
from __future__ import annotations

from typing import TYPE_CHECKING

from . import protocol as P
from .ships import PARTS, PartId

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim

PU_PER_POINT = 1.0
RESERVE = 0.10                 # of the capacitor it leaves to the rest of the ship


def step(sim: Sim, s: Ship) -> None:
    """One step of its work, if s has one and anything to mend."""
    fitted = s.hull.by_part.get(PartId.AUTO_REPAIR)
    if not fitted or s.docked is not None or s.blackout or s.destroyed or s.hull.dead:
        return
    points = sum(m.tech.rate * m.efficiency for m in s.hull.working(PartId.AUTO_REPAIR)) * sim.dt
    spare = s.capacitor - RESERVE * s.hull.stats.capacitor
    points = min(points, spare / PU_PER_POINT)
    if points <= 0:
        return
    mods = s.hull.modules
    m = mods[s.mending] if 0 <= s.mending < len(mods) else None
    if m is None or m.hp >= m.max_hp:
        hurt = [i for i, x in enumerate(mods) if x.hp < x.max_hp]
        if not hurt:
            s.mending = -1
            return
        s.mending = min(hurt, key=lambda i: mods[i].hp / mods[i].max_hp)
        m = mods[s.mending]
    was = m.hp
    m.hp = min(m.max_hp, m.hp + points)
    s.capacitor -= (m.hp - was) * PU_PER_POINT
    if was <= 0 and s.is_player:
        sim.send(s.id, P.Msg(P.Channel.SYSTEM, f"Auto-repair: {PARTS[m.part].name.lower()} back online."))


__all__ = ["PU_PER_POINT", "RESERVE", "step"]
