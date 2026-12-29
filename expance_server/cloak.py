"""The cloaking device (ships.PartId.CLOAK) and who can still find a ship
that uses one.

A cloaked ship is never *seen*: not by another pilot's view or camera, not
in a battle film, not on the website's map. It may still be *found* by
sensors: every CHECK_TICKS each ship in range that has sensors (a pilot's,
a Vex's, a station's) sets its sensors against the cloak (odds). Found, it is
on that ship's sensors until the next check, and can be locked, followed and
shot at by it alone; otherwise that ship knows nothing of it.

Firing drops the cloak: the shot goes, and the ship shows until RECLOAK_TICKS
after its last one. The device needs MIN_HEALTH of its hit points, power, and
a ship neither in warp (the bubble shines) nor docked.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from . import protocol as P
from .clock import ticks
from .ships import PartId
from .tech import StatId

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim

MIN_HEALTH = 0.25
RECLOAK_TICKS = ticks(6)       # after its last shot
CHECK_TICKS = ticks(8)
ODDS_MAX = 0.9
RANGE_LEVEL = 0.5              # a sensor array's strength: 1, and this more a RANGE level
MIN_CHARGE = 0.05              # of the capacitor: below, the field collapses
# a ship the server flies fights in rushes: this long in sight, then hidden for a while
RUSH_TICKS = ticks(3)
LURK_TICKS = ticks(4)


def sensor_strength(s: Ship) -> float:
    """0 without a sensor array, 1 with a plain one at full power."""
    from .protocol import System
    levels = sum(m.efficiency * (1.0 + RANGE_LEVEL * s.design.level(m.section, m.slot, StatId.RANGE))
                 for m in s.hull.working(PartId.SENSOR))
    return levels * s.eff(System.SENSORS)


def device(s: Ship):
    """The ship's cloaking device, if one works (its best)."""
    ok = [m for m in s.hull.by_part.get(PartId.CLOAK, ()) if m.online and m.health >= MIN_HEALTH]
    return max(ok, key=lambda m: m.tech.strength, default=None)


def odds(sensors: float, cloak: float) -> float:
    """The chance a check finds the ship: none for a single plain array,
    then rising with every array and level."""
    over = sensors - 1.0
    return 0.0 if over <= 0 else min(ODDS_MAX, 1.2 * over / (over + cloak))


def sees(viewer: Ship, o: Ship) -> bool:
    """Is o on viewer's sensors, as far as its cloak goes?"""
    return not o.cloaked or o is viewer or viewer.scans.get(o.id, (0, False))[1]


def draw(s: Ship) -> float:
    m = device(s) if s.cloaked else None
    return m.tech.draw if m is not None else 0.0


def problem(s: Ship) -> str:
    """Why the ship cannot be cloaked now ('' if it can)."""
    m = device(s)
    if m is None:
        return "Cloak: no working device." if not s.hull.by_part.get(PartId.CLOAK) else \
            "Cloak: the device is switched off." if any(m.off for m in s.hull.by_part[PartId.CLOAK]) else \
            "Cloak: the device is too damaged."
    if s.docked is not None:
        return "Cloak: not while docked."
    if s.warp:
        return "Cloak: not in warp."
    if s.blackout or s.capacitor < s.hull.stats.capacitor * MIN_CHARGE:
        return "Cloak: not enough power."
    return ""


def toggle(sim: Sim, s: Ship) -> None:
    def say(text: str) -> None:
        sim.send(s.id, P.Msg(P.Channel.SYSTEM, text))
    if s.cloak_on:
        s.cloak_on = False
        _show(sim, s)
        return say("Cloak off.")
    why = problem(s)
    if why:
        return say(why)
    s.cloak_on = True
    if _cooling(sim, s):
        return say("Cloak: ready once the guns are cold.")
    _hide(sim, s)
    say("Cloaked. Firing drops it.")


def _cooling(sim: Sim, s: Ship) -> bool:
    return sim.ticks - s.last_fire < RECLOAK_TICKS


def _hide(sim: Sim, s: Ship) -> None:
    s.cloaked, s.cloak_at = True, sim.ticks
    for o in sim.ships.values():
        o.scans.pop(s.id, None)               # everyone has to find it again


def _show(sim: Sim, s: Ship) -> None:
    if s.cloaked:
        s.cloaked, s.cloak_at = False, sim.ticks


def may_fire(sim: Sim, s: Ship) -> bool:
    """A ship the server flies keeps its rhythm; a pilot fires when they like."""
    if s.is_player or not s.cloak_on:
        return True
    since = sim.ticks - s.cloak_at
    return since >= LURK_TICKS if s.cloaked else since <= RUSH_TICKS


def fired(sim: Sim, s: Ship) -> None:
    if s.cloaked:
        _show(sim, s)
        sim.send(s.id, P.Msg(P.Channel.SYSTEM, "Cloak down: firing."))


def step(sim: Sim) -> None:
    """Every step: fields up and down, and the checks that are due."""
    hidden = []
    for s in sim.ships.values():
        if not s.cloak_on:
            continue
        why = "destroyed" if s.destroyed else problem(s)
        if why:
            _show(sim, s)
            if s.is_player:                   # (the server's own ships try again)
                s.cloak_on = False
                if not s.destroyed and s.docked is None:
                    sim.send(s.id, P.Msg(P.Channel.ALERT, f"{why} It is down."))
        elif not s.cloaked and not _cooling(sim, s):
            _hide(sim, s)
        if s.cloaked:
            hidden.append(s)
    for s in hidden:
        strength = device(s).tech.strength
        for v in sim.ships.values():
            if v is s or v.destroyed or not sim.near(v, s.sx, s.sy):
                continue
            due, _ = v.scans.get(s.id, (0, False))
            if sim.ticks < due or not v.hull.by_part.get(PartId.SENSOR):
                continue
            p = odds(sensor_strength(v), strength) \
                if sim.dist(v, s) <= sim.detect_range(v) else 0.0
            v.scans[s.id] = (sim.ticks + CHECK_TICKS, sim.rng.random() < p)


def forget(sim: Sim, sid: int) -> None:
    """Ship sid is gone (its id will be used again)."""
    for o in sim.ships.values():
        o.scans.pop(sid, None)


__all__ = ["CHECK_TICKS", "LURK_TICKS", "MIN_HEALTH", "RECLOAK_TICKS", "RUSH_TICKS", "device",
           "draw", "fired", "forget", "may_fire", "odds", "problem", "sees", "sensor_strength",
           "step", "toggle"]
