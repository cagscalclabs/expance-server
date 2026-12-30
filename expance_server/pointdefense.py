"""Point defense: lasers that shoot down rounds on their way in (1.39).

A laser (Family.LASER: pulse, burst, beam) with the Efficiency upgrade can do
it (Emitter.intercept). A pilot switches it on and off with
ACTION 20; a pilots' station and a boss (Sim.BOSSES and the sectors' own) always do it.

* Such a gun fires by itself at the nearest round that is a threat, in its arc
  and within REACH of its range, at its usual rate, energy and heat, plus
  COMPUTE_PU a shot for working out where to aim. That comes before the
  pilot's own fire: a gun that shoots at rounds is not shooting at ships.
* No chance is involved: a bolt leaves for the point where it and the round
  would meet if the round flew straight on (meet), keeps that line, and hits if
  it passes through the round (Munition.size). A round still speeding up, or
  bending after a ship that dodges, is not where it was expected: a miss.
* A round has hit points (Munition.tough) and is destroyed, harmless, when they
  are gone. No gun fires at one that the shots under way would finish.
* More Efficiency is more range, so more shots at each round, for less energy.
* A station's turrets turn all round against ships, but a laser stops only what
  comes at its own side (BASE_ARC): a side without one is open to missiles.
* It holds its fire under cloak, docked and at warp. It is not the pilot's
  doing: it neither delays a warp jump nor breaks a truce (Ship.last_fire).
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from . import actions as A
from . import protocol as P
from . import vec as V
from .clock import ticks
from .protocol import Channel, ContactKind

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Rocket, Ship, Sim, Weapon

REACH = 0.5                 # of a laser's range: rounds this close are shot at
COMPUTE_PU = 1.0            # PU a shot, on top of the laser's own
BASE_ARC = 60.0             # deg off its section's facing: what a station's laser covers so (all six: every side)
PASSES = 60.0               # m beyond its fuse: an unguided round that comes this close is a threat
SPARK = 14.0                # m: the flash of a round shot down
SAY_GAP = ticks(2.0)        # between messages to one pilot


def able(s: Ship) -> bool:
    return any(getattr(w.tech, "intercept", 0) for w in s.weapons)


def toggle(sim: Sim, s: Ship) -> None:
    """ACTION 20."""
    if not s.point_defense and not able(s):
        text = "Point defense: upgrade a laser's Efficiency first."
    else:
        s.point_defense = not s.point_defense
        text = f"Point defense {'enabled' if s.point_defense else 'disabled'}."
    sim.send(s.id, P.Msg(Channel.SYSTEM, text))


def _threat(sim: Sim, s: Ship, r: Rocket) -> bool:
    """Is r on its way to s?"""
    if r.owner == s.id or r.wake or not sim.near(s, r.sx, r.sy) or not sim._round_meets(r, s):
        return False
    if s.kind == ContactKind.STARBASE:
        if r.faction == ContactKind.HOSTILE and r.target != s.id:
            return False                    # (it flies through: Sim._step_rockets)
        by = sim.ships.get(r.owner)
        if by is not None and not sim._hostile_to(by, s) and by.id not in sim.station_ships[s.id].foes:
            return False                    # a friend's
    if r.target == s.id and r.fuel > 0:
        return True
    rel, vel = sim.rel(s, r), V.sub(r.vel, s.vel)
    v2, closing = V.dot(vel, vel), -V.dot(rel, vel)
    if closing <= 0 or v2 <= 0:
        return False
    return V.length(V.add(rel, V.mul(vel, closing / v2))) <= s.radius + r.spec.fuse + PASSES


def step(sim: Sim, s: Ship) -> None:
    """Every step of a pilot's ship that has it on, of a pilots' station and of a boss:
    before its other fire, once its weapons have cooled (Sim._reload)."""
    if not sim.rockets or s.warp or s.docked is not None or s.destroyed or s.cloaked \
            or s.cloak_on and s.boss is None:            # (a boss's cloak is always on: it counts while it hides)
        return
    guns = [w for w in s.weapons if getattr(w.tech, "intercept", 0) and sim._weapon_ready(s, w)]
    if not guns:
        return
    near = sorted(((V.length(rel), r.id, rel, r) for r in sim.rockets.values()
                   if _threat(sim, s, r) and (rel := sim.rel(s, r))), key=lambda x: x[:2])
    if not near:
        return
    left = {r.id: r.hp for _, _, _, r in near}      # ... once the shots under way are there
    for b in sim.bolts.values():
        if b.round in left:
            left[b.round] -= b.amount
    for w in guns:
        e = A.sharpened(s, w.tech)
        if s.capacitor < e.energy + COMPUTE_PU:
            continue
        arc = BASE_ARC if s.kind == ContactKind.STARBASE else A.mount_arc(w.section, e.arc)
        axis = A.mount_axis(s.frame, w.section)
        for d, i, rel, r in near:
            if d > e.range * REACH:
                break
            if left[i] > 0 and math.degrees(V.angle_between(axis, rel)) <= arc:
                left[i] -= _shoot(sim, s, w, e, r)
                break


def meet(rel: V.Vec, vel: V.Vec, speed: float) -> V.Vec | None:
    """The way to fire a bolt so that it meets what is at `rel` and flies
    straight on at `vel`; None if it never would."""
    a, b, c = V.dot(vel, vel) - speed * speed, V.dot(rel, vel), V.dot(rel, rel)
    if a >= 0:
        return None                         # (nothing flies as fast as a bolt)
    t = (-b - math.sqrt(b * b - a * c)) / a
    return V.norm(V.add(rel, V.mul(vel, t)))


def _shoot(sim: Sim, s: Ship, w: Weapon, e, r: Rocket) -> float:
    """One shot at r. The damage it does if it hits."""
    from . import fx as FX
    from .sim import Bolt
    muzzle = sim._muzzle(s, w.section)
    # the round moves once more before the bolt first does (bolts step first)
    start = V.add(V.sub(sim.rel(s, r), V.sub(muzzle, s.pos)), V.mul(r.vel, sim.dt))
    way = meet(start, r.vel, e.speed)
    if way is None:
        return 0.0
    s.capacitor -= e.energy + COMPUTE_PU
    A._shot_cooldown(sim, s, w, e.cooldown, False)
    s.hull.add_heat(w.section, e.heat)
    team = FX.TEAM_PLAYER if s.is_player or s.ally else FX.TEAM_VEX
    b = Bolt(sim._alloc_id(), s.id, team, s.sx, s.sy, muzzle, way, 0, V.ZERO,
             e.damage_at(V.length(start)), spec=e, name=sim.part_name(w.part),
             ref=sim.ref_of(s), section=w.section, reach=max(1.0, V.length(start)), round=r.id)
    sim.bolts[b.id] = b
    return b.amount


def fly(sim: Sim, b) -> bool:
    """A step of a shot at a round, before it moves: True if it hit."""
    from . import fx as FX
    from .sim import _seg_dist
    r = sim.rockets.get(b.round)
    if r is None or not sim.near(b, r.sx, r.sy):
        b.round = 0                         # gone: it flies on and fades
        return False
    rel = sim.rel(b, r)
    move = V.sub(V.mul(b.dir, b.spec.speed * sim.dt), V.mul(r.vel, sim.dt))
    if _seg_dist(rel, V.ZERO, move) > r.spec.size:
        if V.dot(V.sub(rel, move), move) <= 0:
            b.round = 0                     # it went past: a miss
        return False
    del sim.bolts[b.id]
    r.hp -= b.amount
    if r.hp <= 0:
        del sim.rockets[r.id]
        sim._effect(r.sx, r.sy, r.pos, FX.BLAST, SPARK, vel=r.base_vel)
        st = sim.players.get(b.owner)
        if st is not None and sim.ticks - st.last_shot_down >= SAY_GAP:
            from .ships import ITEMS
            st.last_shot_down = sim.ticks
            what = ITEMS[r.spec.item].name if r.spec.item in ITEMS else "Round"
            sim.send(b.owner, P.Msg(Channel.SYSTEM, f"Point defense: {what.lower()} shot down."))
    return True
