"""What ship technology does: the functions tech.py's objects refer to.

A weapon's tech says *which* of these fires it (``tech.fire``) and a bolt's
or round's tech *which* applies its hit (``tech.hit``); the simulation only
calls them. Each takes the Sim and works through its public-ish helpers
(rel, near, damage, ...), so a new behaviour is a new function here and a
reference to it in tech.py / ships.py.

Firing arcs: a weapon aims inside a cone (its tech's ``arc``, a half-angle)
about the facing of the section it is mounted in: fore guns forward, port
guns to port, dorsal guns up, and so on (:func:`mount_axis`). Dorsal and
ventral mounts see a wider cone (:func:`mount_arc`).
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from . import physics as PH
from . import wake as WK
from . import vec as V
from .clock import TICK, fticks

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim, Weapon

WEAPON_ARC = 45.0         # deg: every weapon's half-angle (a 90 deg cone) ...
VERTICAL_ARC = 1.5        # ... x this on a dorsal or ventral mount (67.5: a 135 deg cone)
ASSIST_DEG = 2.5          # an unlocked shot still finds a hostile this close to the facing
SALVO_TICKS = fticks(0.2)  # fire at will: a round (or shot) every this many ticks
PLASMA_BURN = 0.3         # of a plasma bolt's damage is blast; it also leaves heat:
PLASMA_HEAT = 0.5         # heat per point of damage, into the section it hit
DISRUPT_PIERCE = 0.5      # of a disruptor bolt passes through shields
DISRUPT_JOLT = 0.6        # x its damage, straight into the modules of the section hit
SOLAR_HEAT = 0.75         # of a solar pulse is pure heat (no armor stops it), the rest thermal
ARC_ELECTRIC = 0.7        # of an arc is electric charge, the rest thermal
OVERCHARGE_PIERCE, OVERCHARGE_LEAP = 0.5, 0.4    # a magnetar boss's arcs (hit_arc)
STAR_GAIN_MIN, STAR_GAIN_MAX = 0.25, 5.0   # a solar pulse's power, far from any star .. close in

# a section's facing in body axes (fwd, right, up); sections in wire order
SECTION_AXES = ((1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, -1.0, 0.0),
                (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, -1.0))


def mount_axis(frame: V.Frame, section: int) -> V.Vec:
    """World direction a weapon in `section` faces."""
    return frame.to_world(SECTION_AXES[section])


def off_axis(sim: Sim, s: Ship, section: int, o: Ship) -> tuple[float, float]:
    """(distance, degrees off the mount's facing) of ship o from ship s."""
    rel = sim.rel(s, o)
    return V.length(rel), math.degrees(V.angle_between(mount_axis(s.frame, section), rel))


def mount_arc(section: int, arc: float) -> float:
    """A weapon's half-angle on a mount in `section`: the dorsal and
    ventral mounts (sections 4, 5) see VERTICAL_ARC times wider."""
    return arc * VERTICAL_ARC if section in (4, 5) else arc


def in_arc(sim: Sim, s: Ship, section: int, arc: float, o: Ship | None,
           reach: float = math.inf) -> bool:
    """Is o inside a weapon's arc (`arc` as the tech gives it; the mount
    widens it, mount_arc) and within `reach`? Its silhouette counts."""
    from .cloak import sees
    from .protocol import ContactKind
    # a station's turrets turn all round; a ship's mounts see their arc
    arc = 180.0 if s.kind == ContactKind.STARBASE else mount_arc(section, arc)
    if o is None or not o.in_space or not sim.near(s, o.sx, o.sy) or not sees(s, o) \
            or not WK.reaches(s, o):
        return False
    d, ang = off_axis(sim, s, section, o)
    if d > reach:
        return False
    return ang <= arc + math.degrees(math.atan2(o.radius, max(d, 1.0)))


def round_of(w: Weapon, gain: float = 1.0):
    """The round a launcher fires, as fast as its upgrades make it (None:
    not loaded with any). `gain`: its ship's sensors' (Ship.reach_gain)."""
    from .ships import MUNITIONS
    from .tech import aimed
    mun = MUNITIONS.get(w.munition)
    if mun is None:
        return None
    mun = mun.faster(w.tech.speed)
    return aimed(mun, gain) if gain != 1.0 and mun.guided else mun


def weapon_reach(w: Weapon, gain: float = 1.0) -> float:
    """How far a weapon can hit: an emitter's range, a round's lock range
    (unguided rounds: their flight)."""
    if w.tech.energy_weapon:
        return w.tech.range * gain
    mun = round_of(w, gain)
    if mun is None:
        return 0.0
    return mun.lock_range if mun.guided else mun.max_speed * mun.ttl * TICK


def sharpened(s: Ship, e):
    """Emitter e as s fires it: reaching as far as its sensors help it aim."""
    from .tech import aimed
    return e if s.reach_gain == 1.0 else aimed(e, s.reach_gain)


def can_engage(sim: Sim, s: Ship, w: Weapon, o: Ship | None) -> bool:
    """Weapon w could put a shot or a round on o now (arc and reach)."""
    return o is not None and sim._hostile_to(s, o) and in_arc(
        sim, s, w.section, w.tech.arc, o, weapon_reach(w, s.reach_gain))


def has_target(sim: Sim, s: Ship, w: Weapon) -> bool:
    """Would a shot from w now be aimed at anything? The trigger ([2nd])
    holds the fire of a mount with nothing in its arc."""
    if s.extra and any(can_engage(sim, s, w, t) for t in sim.locks(s)):
        return True
    if w.tech.energy_weapon:
        return aim_at(sim, s, w.section, sharpened(s, w.tech)) is not None
    return any(can_engage(sim, s, w, o) for o in _hostiles(sim, s))


def aim_at(sim: Sim, s: Ship, section: int, e) -> Ship | None:
    """What a bolt from the mount in `section` flies at: the locked target if
    it is in the arc (with several locked, the one this shot is for: Ship.aim),
    else a hostile within ASSIST_DEG of the facing."""
    t = sim.ships.get(s.aim or s.target)
    if t is not None and sim._hostile_to(s, t) and in_arc(sim, s, section, e.arc, t, e.range):
        return t
    best, best_ang = None, math.inf
    for o in _hostiles(sim, s):
        d, ang = off_axis(sim, s, section, o)
        if d <= e.range and ang <= ASSIST_DEG + math.degrees(math.atan2(o.radius, d)) \
                and ang < best_ang:
            best, best_ang = o, ang
    return best


def _hostiles(sim: Sim, s: Ship):
    from .cloak import sees
    for o in sim.ships.values():
        if o is not s and o.in_space and sim._hostile_to(s, o) and sim.near(s, o.sx, o.sy) \
                and sees(s, o) and WK.reaches(s, o):
            yield o


def _shot_cooldown(sim: Sim, s: Ship, w: Weapon, cooldown: float, salvo: bool) -> None:
    """Set w's cooldown after a shot; fractions carry over (an upgraded fire
    rate of 4.5 ticks fires every 4.5 ticks on average)."""
    from .protocol import System
    m = s.hull.modules[w.module_index]
    slow = (1 if m.efficiency >= 1.0 else 2) / max(1e-3, s.eff(System.WEAPONS))
    w.cooldown = min(0.0, w.cooldown) + (SALVO_TICKS if salvo else cooldown * slow)


# ---- energy weapons -------------------------------------------------------------------


def fire_emitter(sim: Sim, s: Ship, w: Weapon, salvo: bool = False) -> bool:
    """One shot from an energy weapon: a charge from the capacitor, heat
    into its section, a bolt from its mount. False if it cannot fire now."""
    e = w.tech
    if not sim._weapon_ready(s, w) or WK.silent(sim, s) or s.capacitor < e.energy:
        return False
    m = s.hull.modules[w.module_index]
    s.capacitor -= e.energy
    _shot_cooldown(sim, s, w, e.cooldown, salvo)
    s.hull.add_heat(m.section, e.heat)
    s.last_fire = sim.ticks
    emit_bolt(sim, s, w.section, sharpened(s, e), name=sim.part_name(w.part))
    sim._fight_shot(s, w.part)
    return True


def emit_bolt(sim: Sim, s: Ship, section: int, e, name: str = "laser") -> None:
    """A bolt from the mount in `section`: at what it bears on (aim_at),
    else straight out along the facing (a miss)."""
    from . import fx as FX
    from .sim import Bolt
    best = aim_at(sim, s, section, e)
    muzzle = sim._muzzle(s, section)
    team = FX.TEAM_PLAYER if s.is_player or s.ally else FX.TEAM_VEX
    bolt = Bolt(sim._alloc_id(), s.id, team, s.sx, s.sy, muzzle, mount_axis(s.frame, section),
                0, V.ZERO, 0.0, spec=e, name=name, ref=sim.ref_of(s),
                section=section, reach=e.range, wake=WK.field_of(sim, s))
    st = sim.players.get(s.id) if s.is_player else None
    if st is not None:
        st.combat["shots"] += 1
        st.combat["on_target"] += best is not None
    if best is not None:
        rel = sim.rel(s, best)
        d = V.length(rel)
        k = 0.0 if d <= e.full else min(1.0, (d - e.full) / max(1.0, e.range - e.full))
        bolt.target = best.id
        bolt.offset = V.mul(V.norm(rel), -best.radius * 0.6)    # the near side
        bolt.amount = e.damage - (e.damage - e.damage_far) * k
        if e.gain is not None:
            bolt.amount *= e.gain(sim, s)
        # the bolt first moves next tick, the target once before that
        # (bolts step before ships): lead from where it will be then
        vel = best.seen_vel if bolt.wake else best.vel
        start = V.add(V.sub(rel, V.sub(muzzle, s.pos)), V.mul(vel, sim.dt))
        bolt.dir = sim._lead_dir(start, vel, e.speed)
        bolt.reach = max(1.0, V.length(start))
    sim.bolts[bolt.id] = bolt


def hit_laser(sim: Sim, target: Ship, from_world: V.Vec, tech, amount: float, attacker: int,
              name: str):
    """Laser: all heat (thermal)."""
    from .combat import Damage
    return sim.damage(target, from_world, Damage(thermal=amount), attacker, name)


def hit_plasma(sim: Sim, target: Ship, from_world: V.Vec, tech, amount: float, attacker: int,
               name: str):
    """Plasma: mostly heat, part blast, and it leaves the struck section hot."""
    from .combat import Damage
    rep = sim.damage(target, from_world, Damage(thermal=amount * (1 - PLASMA_BURN),
                                                explosive=amount * PLASMA_BURN), attacker, name)
    if rep is not None and not rep.flags & 0x08 and not target.hull.dead:   # (not all shielded)
        target.hull.add_heat(rep.section, amount * PLASMA_HEAT)
    return rep


def hit_disruptor(sim: Sim, target: Ship, from_world: V.Vec, tech, amount: float, attacker: int,
                  name: str):
    """Disruptor: kinetic, half of it through the shields, and a jolt that
    hurts the modules of the section it hits directly."""
    from .combat import Damage
    return sim.damage(target, from_world, Damage(kinetic=amount), attacker, name,
                      pierce=DISRUPT_PIERCE, jolt=amount * DISRUPT_JOLT)


def star_gain(sim: Sim, s: Ship) -> float:
    """A solar pulse is charged by starlight: x1 in Earth's sunlight, in
    proportion to 1 / distance (the square root of the flux), so x2.6 at
    Mercury and x3 where the autopilot stops at the Sun; STAR_GAIN_MIN with
    no star near, at most STAR_GAIN_MAX."""
    info = sim.galaxy.sector(s.sx, s.sy)
    if not info.hot:
        return STAR_GAIN_MIN
    where = sim.where(s.sx, s.sy)
    f = max(PH.flux(info.bodies[i].lum, V.dist(s.pos, where[i])) for i in info.hot)
    return max(STAR_GAIN_MIN, min(STAR_GAIN_MAX, math.sqrt(f / PH.SOLAR_CONSTANT)))


def hit_solar(sim: Sim, target: Ship, from_world: V.Vec, tech, amount: float, attacker: int,
              name: str):
    """Solar pulse: SOLAR_HEAT of it heats the struck section, whatever its
    armor; the rest is thermal. Radiators are the answer to it."""
    from .combat import Damage
    return sim.damage(target, from_world, Damage(thermal=amount * (1 - SOLAR_HEAT),
                                                 heat=amount * SOLAR_HEAT), attacker, name)


def hit_arc(sim: Sim, target: Ship, from_world: V.Vec, tech, amount: float, attacker: int,
            name: str):
    """Arc cannon: ARC_ELECTRIC of it charges the modules it strikes, and scrambles
    them past what they hold (combat.Hull.surge). The rest is thermal. A boss
    built for it (Boss.surge) sends that much more charge, OVERCHARGE_PIERCE of
    it past the shields, and it leaps on into every other section, OVERCHARGE_LEAP
    as strong."""
    from .combat import DK_ELECTRIC, Damage, HitReport
    by = sim.ships.get(attacker)
    k = by.boss.surge if by is not None and by.boss is not None else 1.0
    electric = amount * ARC_ELECTRIC * k
    rep = sim.damage(target, from_world, Damage(thermal=amount * (1 - ARC_ELECTRIC), electric=electric), attacker,
                     name, pierce=OVERCHARGE_PIERCE if k > 1.0 else 0.0)
    if k > 1.0 and rep is not None and not target.hull.dead:
        more = HitReport(rep.section, DK_ELECTRIC)
        for sec in range(len(target.hull.sections)):
            if sec != rep.section:
                target.hull.surge(sec, electric * OVERCHARGE_LEAP, more)
        if more.scrambled:
            sim._after_damage(target, more, None)
    return rep


# ---- launchers -----------------------------------------------------------------------


def fire_launcher(sim: Sim, s: Ship, w: Weapon, salvo: bool = False) -> bool:
    """One round from a launcher's magazine. False if it cannot fire now."""
    mun = round_of(w, s.reach_gain)
    if mun is None or not sim._weapon_ready(s, w) or WK.silent(sim, s) or w.mag <= 0:
        return False
    w.mag -= 1
    _shot_cooldown(sim, s, w, w.tech.cooldown, salvo)
    s.last_fire = sim.ticks
    launch_round(sim, s, w.section, w.tech.arc, mun, name=sim.part_name(w.part))
    sim._fight_shot(s, w.part)
    return True


def launch_round(sim: Sim, s: Ship, section: int, arc: float, mun, name: str = "launcher"):
    """Send a round out of the mount in `section`. A guided round locks the
    locked target if it is in the arc and lock range, else the nearest
    hostile there; an unguided one flies straight."""
    from .protocol import ContactKind
    from .sim import Rocket
    target = 0
    if mun.guided:
        t = sim.ships.get(s.aim or s.target)
        if t is not None and sim._hostile_to(s, t) and in_arc(sim, s, section, arc, t,
                                                              mun.lock_range):
            target = t.id
        else:
            best = None
            for o in _hostiles(sim, s):
                if in_arc(sim, s, section, arc, o, mun.lock_range):
                    d = sim.dist(s, o)
                    if best is None or d < best[0]:
                        best = (d, o.id)
            target = best[1] if best else 0
    axis = mount_axis(s.frame, section)
    if s.kind == ContactKind.STARBASE and (t := sim.ships.get(target or s.target)) is not None:
        axis = sim._lead_dir(sim.rel(s, t), V.sub(t.vel, s.vel), mun.max_speed)     # (its tubes turn)
    pos = V.add(sim._muzzle(s, section), V.mul(axis, s.radius * 0.5 + 4))
    wake = WK.field_of(sim, s)
    base = s.seen_vel if wake else s.vel
    vel = V.add(base, V.mul(axis, mun.launch_speed))
    r = Rocket(sim._alloc_id(), s.id, s.kind, s.sx, s.sy, pos, vel, base, target,
               fuel=mun.burn, ttl=mun.ttl, trail=[(s.sx, s.sy, pos)], spec=mun, name=name,
               ref=sim.ref_of(s), wake=wake, side=s.ally)
    sim.rockets[r.id] = r
    return r


def hit_warhead(sim: Sim, target: Ship, from_world: V.Vec, mun, amount: float, attacker: int,
                name: str):
    """A round's warhead: its casing (kinetic) and charge (explosive)."""
    from .combat import Damage
    return sim.damage(target, from_world, Damage(kinetic=mun.kinetic * amount,
                                                 explosive=mun.explosive * amount), attacker, name)


def hit_temporal(sim: Sim, target: Ship, from_world: V.Vec, mun, amount: float, attacker: int,
                 name: str):
    """A temporal charge: a warhead, and time may slip (temporal.py)."""
    from .temporal import hit
    return hit(sim, target, from_world, mun, amount, attacker, name)


GRAV_SHARE = 0.35         # of a grav torpedo's yield that goes straight to the ship (hit_grav)


def hit_grav(sim: Sim, target: Ship, from_world: V.Vec, mun, amount: float, attacker: int,
             name: str):
    """A grav torpedo: GRAV_SHARE of its yield is a gravitational wave. Neither
    shields nor armor stop that: it wrings the whole frame, every section alike."""
    from .combat import NSECT
    rep = hit_warhead(sim, target, from_world, mun, amount * (1.0 - GRAV_SHARE), attacker, name)
    if rep is None or not target.in_space or target.hull.dead:
        return rep
    by = sim.ships.get(attacker)
    wave = (mun.kinetic + mun.explosive) * amount * GRAV_SHARE * (by.might if by is not None else 1.0)
    more = target.hull.strain(wave / NSECT)
    if more is not None:
        sim._after_damage(target, more, attacker)
    return rep


__all__ = ["ASSIST_DEG", "SALVO_TICKS", "SECTION_AXES", "VERTICAL_ARC", "WEAPON_ARC",
           "can_engage", "emit_bolt",
           "fire_emitter", "fire_launcher", "hit_arc", "hit_disruptor", "hit_grav", "hit_laser", "hit_plasma",
           "hit_solar", "hit_temporal", "star_gain", "STAR_GAIN_MAX", "STAR_GAIN_MIN",
           "hit_warhead", "in_arc", "launch_round", "mount_arc", "mount_axis", "off_axis", "round_of",
           "weapon_reach"]
