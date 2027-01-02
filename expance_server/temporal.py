"""Weapons of the Time-shifters: the temporal charge (ItemId.TEMPORAL, a
torpedo) and bases that turn back time.

A temporal charge always hits like a heavy warhead. If the blast got to the
ship's modules it may also turn one of them back: an upgrade level is gone
for good (REVERT_CHANCE, at most REVERT_MAX times a fight). And now and
then the ship is somewhere else (SHIFT_CHANCE).

A base with `rewinds` set that is under attack tries every REWIND_TICKS to
turn itself back, and regains REWIND_SHARE of its hull when it does.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from . import protocol as P
from . import vec as V
from .clock import ticks
from .ships import PARTS, Alloy
from .tech import STATS

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim

REVERT_CHANCE = 0.25
REVERT_MAX = 3                 # a fight
SHIFT_CHANCE = 0.03
SHIFT_R = (5_000.0, 20_000.0)  # m
REWIND_TICKS = ticks(10)
REWIND_CHANCE = 0.25
REWIND_SHARE = 0.10
UNDER_ATTACK = ticks(10)       # a hit this lately


def hit(sim: Sim, target: Ship, from_world: V.Vec, mun, amount: float, attacker: int, name: str):
    from .actions import hit_warhead
    before = sum(m.hp for m in target.hull.modules)
    rep = hit_warhead(sim, target, from_world, mun, amount, attacker, name)
    if rep is None or target.hull.dead or target.destroyed or target.id not in sim.ships \
            or target.kind == P.ContactKind.STARBASE:
        return rep
    void_hull = target.design.hull_alloy == Alloy.VOIDSTEEL
    rev_p = REVERT_CHANCE * (0.25 if void_hull else 1.0)
    shf_p = SHIFT_CHANCE * (0.25 if void_hull else 1.0)
    if sum(m.hp for m in target.hull.modules) < before:
        r = sim.rng.random()
        if r < rev_p:
            revert(sim, target)
        elif void_hull and r < REVERT_CHANCE and target.is_player:
            sim.send(target.id, P.Msg(P.Channel.SYSTEM, "Voidsteel hull resists the temporal distortion."))
    r2 = sim.rng.random()
    if r2 < shf_p:
        shift(sim, target)
    elif void_hull and r2 < SHIFT_CHANCE and target.is_player:
        sim.send(target.id, P.Msg(P.Channel.SYSTEM, "Voidsteel hull anchors you against temporal displacement."))
    return rep


def revert(sim: Sim, s: Ship) -> bool:
    """One upgrade of s, at random, goes back a level. Not in a practice
    fight, and at most REVERT_MAX times in one fight. Voidsteel modules resist."""
    f, st = sim._fight_of(s), sim.players.get(s.id)
    if not s.design.mods or f is None or st is None or f.practice or f.reverts >= REVERT_MAX:
        return False
    vulnerable = [m for m in s.design.mods if s.design.alloy(m[0], m[1]) != Alloy.VOIDSTEEL]
    if not vulnerable:
        if s.is_player:
            sim.send(s.id, P.Msg(P.Channel.SYSTEM, "Voidsteel plating resists temporal reversion."))
        return False
    f.reverts += 1
    sec, slot, stat, level = sim.rng.choice(vulnerable)
    s.design = s.design.with_level(sec, slot, stat, level - 1)
    s.hull.refresh(s.design)
    sim.rearm(s)
    st.design_dirty = True
    part = PARTS[s.design.slots[sec][slot]].name
    sim.send(s.id, P.Msg(P.Channel.ALERT, f"Time slips: {part} {STATS[stat].name.lower()} "
                                          f"back to level {level - 1}."))
    return True


def shift(sim: Sim, s: Ship) -> bool:
    """s is suddenly a short way off, clear of every body."""
    if s.docked is not None:
        return False
    info, where = sim.galaxy.sector(s.sx, s.sy), sim.where(s.sx, s.sy)
    for _ in range(8):
        off = V.norm(tuple(sim.rng.uniform(-1, 1) for _ in range(3)), (1.0, 0.0, 0.0))
        to = V.add(s.pos, V.mul(off, sim.rng.uniform(*SHIFT_R)))
        if any(b.mass > 0 and V.dist(to, w) < b.radius * 1.5 + 1000.0
               for b, w in zip(info.bodies, where)):
            continue
        d = V.dist(to, s.pos)
        sim._leave_orbit(s)
        s.pos, s.ref = to, -2
        sim.send(s.id, P.Msg(P.Channel.ALERT, f"Displaced: you are {d / 1000:.0f} km "
                                              "from where you were."))
        return True
    return False


def step_base(sim: Sim, s: Ship) -> bool:
    """A base under attack turning itself back (True when it does)."""
    if s.destroyed or not sim.every(REWIND_TICKS, s.id) \
            or sim.ticks - s.last_hit > UNDER_ATTACK or sim.rng.random() >= REWIND_CHANCE:
        return False
    h = s.hull
    for x in h.sections:
        x.structure = min(x.max_structure, max(0.0, x.structure) + x.max_structure * REWIND_SHARE)
        x.armor = min(x.max_armor, x.armor + x.max_armor * REWIND_SHARE)
    h.keel = min(h.max_keel, h.keel + h.max_keel * REWIND_SHARE)
    for m in h.modules:
        m.hp = min(m.max_hp, max(0.0, m.hp) + m.max_hp * REWIND_SHARE)
    for p in sim.players:
        o = sim.ships.get(p)
        if o is not None and sim.near(o, s.sx, s.sy) and sim.dist(o, s) <= 50_000.0:
            sim.send(p, P.Msg(P.Channel.ALERT, f"{s.name} turns back time: its hull heals."))
    return True


__all__ = ["REVERT_CHANCE", "REVERT_MAX", "REWIND_SHARE", "SHIFT_CHANCE", "hit", "revert",
           "shift", "step_base"]
