"""Electrum: a mineral found only where a dead star's magnetic field has gathered
it, near magnetars and black holes (SOURCES: a pulsar would be another entry).

Collecting is automatic, like gas (gas.py): any pilot's ship out of warp within
reach of one takes a piece into its hold every PIECE_S. Reach goes well past where
the autopilot stops. Nobody sells the mineral; what it makes, electrum plate, is an
alloy of it and titanium (fabricator.RECIPES).
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from . import protocol as P
from . import vec as V
from .galaxy import MAGNETAR
from .protocol import BodyKind
from .ships import ITEMS, ItemId, cargo_kg

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim

PIECE_S = 15                   # s to collect one
REACH = 1.5                    # x where the autopilot stops (Sim.star_stop)


def magnetic(info, i: int) -> bool:
    """Does body i of a sector have a field that strong?"""
    b = info.bodies[i]
    return b.kind == BodyKind.BLACK_HOLE or (b.kind == BodyKind.STAR and info.env == MAGNETAR and i == 0)


def source(sim: Sim, s: Ship) -> int | None:
    """The body whose electrum the ship is in reach of."""
    info = sim.galaxy.sector(s.sx, s.sy)
    found = [i for i in range(len(info.bodies)) if magnetic(info, i)]
    if not found:
        return None
    where = sim.where(s.sx, s.sy)
    return next((i for i in found if V.dist(s.pos, where[i]) <= REACH * sim.star_stop(info.bodies[i])), None)


def step(sim: Sim, s: Ship) -> None:
    """Once a second for a pilot's ship."""
    from .gas import _practising
    from .sim import body_name
    at = None if s.warp or s.docked is not None or s.destroyed or _practising(sim, s) else source(sim, s)
    if at is None:
        if s.ore_got:
            _say(sim, s, f"Collected {s.ore_got} electrum.")
        s.ore_from, s.ore_got, s.ore_s, s.ore_full = None, 0, 0, False
        return
    if s.ore_from != at:
        s.ore_from = at
        _say(sim, s, f"Collecting electrum: {body_name(sim.galaxy.sector(s.sx, s.sy), at)}.")
    s.ore_s += 1
    if s.ore_s < PIECE_S:
        return
    s.ore_s = 0
    if cargo_kg(s.cargo) + ITEMS[ItemId.ELECTRUM].mass_kg > sim.hold_capacity(s):
        if not s.ore_full:
            s.ore_full = True
            _say(sim, s, "No room in the hold for electrum.")
        return
    s.ore_full = False
    s.ore_got += 1
    s.cargo[ItemId.ELECTRUM] = s.cargo.get(ItemId.ELECTRUM, 0) + 1
    sim._cargo_changed(s)


def _say(sim: Sim, s: Ship, text: str) -> None:
    sim.send(s.id, P.Msg(P.Channel.SYSTEM, text))


__all__ = ["PIECE_S", "REACH", "magnetic", "source", "step"]
