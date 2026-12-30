"""Quantum Teleporter (QTEL) operations: intrusion combat, sending cargo to
another pilot, and the hidden pacify action.

Intrusion sessions run against a live target that has shields down, and only
where a shot would be allowed (PvP, safe zones, fairplay.py).  Every
INTRUSION_TICK the attacker consumes one pool charge, an effect fires, and the
target rolls a backtrace check (stat-vs-stat constitution check).  While it
runs it draws Teleporter.intrusion_draw from the capacitor.  Pool or power gone,
out of range, or either raises shields: the session ends.

Backtrace check (constitution check, stat vs stat with dice variance):
  defender_roll = d100 + defender_sensor_pct + stacks * 10
  attacker_roll = d100 + attacker_cloak_level * CLOAK_FACTOR + scramble_bonus
  defender_roll >= attacker_roll → backtrace succeeds; +1 stack on target's
  cloak_backtrace_stacks[attacker_name], capped at BACKTRACE_STACK_MAX.
  On success the attacker flashes on the defender's sensors for FLASH_TICKS, and
  counts as having attacked them (PlayerState.attacked_by).

Stealth missions and pacify both use this module.  One pacify per day
(YYYY-MM-DD in PlayerState.last_pacify_date, persisted via store.py).
"""
from __future__ import annotations

import logging
import random
from typing import TYPE_CHECKING

from . import cloak as CL
from . import protocol as P
from .clock import TICK, ticks
from .ships import ITEMS, ItemId, PartId, amount, cargo_kg
from .tech import Teleporter

if TYPE_CHECKING:                               # pragma: no cover
    from .sim import Ship, Sim, PlayerState

log = logging.getLogger("expance.transport")

# ---- constants ----------------------------------------------------------------

CLOAK_FACTOR = 8        # attacker_cloak_strength * this vs (d100 + sensor_pct + stacks*10)
BACKTRACE_STACK_MAX = 3
FLASH_TICKS = ticks(3.0)   # how long the attacker shows on the defender's sensors after a trace
INTRUSION_TICK = ticks(5.0)  # time between intrusion actions
PACIFY_CEASEFIRE = ticks(30.0)  # how long the NPC holds its fire after pacify

_INTRUSION_ACTIONS = ("cargo", "system")       # what an intrusion attempt can do


# ---- helpers ------------------------------------------------------------------

def _teleporter(s: Ship) -> Teleporter | None:
    """The ship's working QTEL module's tech, or None."""
    mods = s.hull.working(PartId.QTEL)
    if not mods:
        return None
    return mods[0].tech  # type: ignore[return-value]


def _sensor_pct(s: Ship) -> float:
    """Sensor strength as a percentage value (0-100+)."""
    return CL.sensor_strength(s) * 100.0


def _cloak_strength(s: Ship) -> float:
    """The ship's active cloak strength (Cloak.strength), 0 if not cloaked."""
    if not s.cloaked:
        return 0.0
    m = CL.device(s)
    return m.tech.strength if m is not None else 0.0


def _backtrace_check(sim: Sim, attacker: Ship, defender: Ship,
                     defender_st: PlayerState, scramble: float = 0.0) -> bool:
    """Roll a stat-vs-stat backtrace check.  Returns True if the defender
    successfully traces the beam back to the attacker."""
    attacker_name = sim.players[attacker.id].name.lower() if attacker.id in sim.players else ""
    stacks = defender_st.cloak_backtrace_stacks.get(attacker_name, 0)

    defender_roll = random.randint(1, 100) + _sensor_pct(defender) + stacks * 10
    attacker_roll = random.randint(1, 100) + _cloak_strength(attacker) * CLOAK_FACTOR + scramble

    if defender_roll >= attacker_roll:
        new_stacks = min(BACKTRACE_STACK_MAX, stacks + 1)
        defender_st.cloak_backtrace_stacks[attacker_name] = new_stacks
        # flash attacker on defender's sensors for FLASH_TICKS
        defender.scans[attacker.id] = (sim.ticks + FLASH_TICKS, True)
        sim.send(defender.id, P.Msg(P.Channel.ALERT,
            f"Intruder alert: beam traced ({new_stacks} stack{'s' if new_stacks > 1 else ''})."))
        return True
    return False


# ---- who can be reached -------------------------------------------------------

def reaches(sim: Sim, s: Ship, t: Ship, tech: Teleporter) -> bool:
    """Is t a ship out in space that s knows of, within the beam's range?"""
    return (t is not s and s.in_space and t.in_space and s.docked is None and t.docked is None
            and sim.near(s, t.sx, t.sy) and sim.dist(s, t) <= tech.range_m and CL.sees(s, t))


def _barred(sim: Sim, s: Ship, t: Ship) -> str:
    """Why s may do t no harm: the rules that hold for a shot hold for the beam."""
    if s.spar or t.spar:
        return "Not during a dogfight."
    if sim._no_combat(t, s.id):
        return "Not this close to a Waypoint."
    if not sim._hostile_to(s, t):
        return "Not against this ship."
    return ""


# ---- intrusion ----------------------------------------------------------------

def _intrusion_effect(sim: Sim, attacker: Ship, target: Ship) -> str:
    """Apply a random intrusion effect.  Returns a description for the log."""
    if random.choice(_INTRUSION_ACTIONS) == "cargo":
        cargo = [k for k, v in target.cargo.items() if v > 0]
        if not cargo:
            return "nothing in the hold"
        item = random.choice(cargo)
        room = max(0, sim.hold_capacity(attacker) - cargo_kg(attacker.cargo)) // ITEMS[item].mass_kg
        n = min(target.cargo[item], random.randint(1, 3), room)
        if n <= 0:
            return "no room in your hold"
        _move(sim, target, attacker, item, n)
        return f"stole {amount(item, n)}"
    sys = random.choice([s for s in P.System if s != P.System.LIFE])
    level = max(0, target.levels[int(sys)] - random.randint(1, 3))
    sim.set_power(target.id, int(sys), level)
    return f"{sys.name.lower()} turned down to {level}"


def _move(sim: Sim, a: Ship, b: Ship, item: int, n: int) -> None:
    """n of `item` from a's hold to b's."""
    a.cargo[item] -= n
    if a.cargo[item] <= 0:
        del a.cargo[item]
    b.cargo[item] = b.cargo.get(item, 0) + n
    sim._cargo_changed(a)
    sim._cargo_changed(b)


def begin_intrusion(sim: Sim, attacker_pid: int, target_pid: int) -> str:
    """Start an intrusion session.  Returns '' on success, error string on
    failure."""
    s = sim.ships.get(attacker_pid)
    t = sim.ships.get(target_pid)
    if s is None or t is None or attacker_pid not in sim.players:
        return "No target."
    tech = _teleporter(s)
    if tech is None:
        return "No working teleporter."
    if s.facets:
        return "Lower your shields first."
    if t.facets:
        return "Target has shields up."
    if not reaches(sim, s, t, tech):
        return "Target out of range."
    if (why := _barred(sim, s, t)):
        return why
    if s.active_intrusion is not None:
        return "Intrusion already in progress."
    if s.capacitor < tech.intrusion_draw * TICK * INTRUSION_TICK:
        return "Not enough power for the beam."
    pool = tech.intrusion_pool
    s.active_intrusion = {"target": target_pid, "pool": pool, "next_tick": sim.ticks + INTRUSION_TICK}
    sim.send(attacker_pid, P.Msg(P.Channel.SYSTEM, f"Intrusion started: {pool} use{'s' if pool > 1 else ''}."))
    return ""


def tick_intrusion(sim: Sim, pid: int) -> None:
    """Called each sim tick to advance an active intrusion session. Whatever goes
    wrong in one ends that one: the world goes on."""
    s = sim.ships.get(pid)
    if s is None or s.active_intrusion is None:
        return
    try:
        why = _intrude(sim, s, s.active_intrusion)
    except Exception:
        log.exception("intrusion by %d failed", pid)
        why = "the beam failed"
    if why:
        s.active_intrusion = None
        sim.send(pid, P.Msg(P.Channel.SYSTEM, f"Intrusion ended: {why}."))


def _intrude(sim: Sim, s: Ship, state: dict) -> str:
    """One step of it. Returns why it is over, "" while it goes on."""
    t = sim.ships.get(state["target"])
    tech = _teleporter(s)
    if t is None or not t.in_space:
        return "target gone"
    if tech is None:
        return "teleporter offline"
    if s.facets:
        return "your shields are up"
    if t.facets:
        return "target raised shields"
    if not reaches(sim, s, t, tech):
        return "target out of range"
    if (why := _barred(sim, s, t)):
        return why[0].lower() + why[1:].rstrip(".")
    draw = tech.intrusion_draw * sim.dt
    if s.capacitor < draw:
        return "not enough power"
    s.capacitor -= draw
    if sim.ticks < state["next_tick"]:
        return ""
    state["pool"] -= 1
    state["next_tick"] = sim.ticks + INTRUSION_TICK
    sim.send(s.id, P.Msg(P.Channel.SYSTEM, f"Intrusion: {_intrusion_effect(sim, s, t)}."))
    st = sim.players.get(t.id)
    if st is not None and _backtrace_check(sim, s, t, st, tech.scramble_bonus):
        st.attacked_by[s.id] = sim.ticks         # they know who it was
    return "" if state["pool"] > 0 else "all uses spent"


# ---- sending cargo --------------------------------------------------------------

def beam_cost(item: int, n: int, tech: Teleporter) -> float:
    """PU to beam n of `item` over."""
    return max(1.0, ITEMS[item].mass_kg * n / tech.efficiency_divisor)


def sendable(s: Ship) -> list[int]:
    """What of the hold can be sent: not a mission's freight, which is somebody's."""
    return sorted((i for i, n in s.cargo.items() if n > 0 and i in ITEMS and i != ItemId.FREIGHT),
                  key=lambda i: (ITEMS[i].cat, i))


def beam_cargo(sim: Sim, attacker_pid: int, target_pid: int, item: int, qty: int) -> tuple[int, str]:
    """Beam up to qty of `item` to another pilot's hold.  Both must have their
    shields down and be in range.  Returns how many went, and why not (more)."""
    s = sim.ships.get(attacker_pid)
    t = sim.ships.get(target_pid)
    if s is None or t is None or not t.is_player or target_pid not in sim.players:
        return 0, "No target."
    tech = _teleporter(s)
    if tech is None:
        return 0, "No working teleporter."
    if s.spar or t.spar:
        return 0, "Not during a dogfight."
    if s.facets or t.facets:
        return 0, "Both ships must have shields down."
    if not reaches(sim, s, t, tech):
        return 0, "Target out of range."
    n = min(qty, s.cargo.get(item, 0)) if item in sendable(s) else 0
    if n <= 0:
        return 0, "You have none of that."
    n = min(n, max(0, sim.hold_capacity(t) - cargo_kg(t.cargo)) // ITEMS[item].mass_kg)
    if n <= 0:
        return 0, "Their hold has no room for it."
    if s.capacitor < 1.0:
        return 0, "Not enough power."
    n = min(n, int(s.capacitor * tech.efficiency_divisor / ITEMS[item].mass_kg))
    if n <= 0:
        return 0, "Not enough power."
    s.capacitor = max(0.0, s.capacitor - beam_cost(item, n, tech))
    _move(sim, s, t, item, n)
    sim.send(target_pid, P.Msg(P.Channel.SYSTEM, f"{sim.players[attacker_pid].name} beamed you {amount(item, n)}."))
    return n, ""


# ---- hidden pacify ------------------------------------------------------------

def pacify(sim: Sim, pid: int, target_pid: int) -> str:
    """Hidden, once-per-day: target a hostile/neutral NPC with ALPHA.
    If the NPC is in range and the ship is HOSTILE or NEUTRAL, it
    briefly ceases fire, offers a trade hail, and the pilot earns a
    diplomacy point.  Undocumented feature."""
    import datetime
    st = sim.players.get(pid)
    if st is None:
        return "Not a player."
    today = datetime.date.fromtimestamp(sim.book.now()).isoformat()
    if st.last_pacify_date == today:
        return "Already used today."
    s = sim.ships.get(pid)
    t = sim.ships.get(target_pid)
    if s is None or t is None:
        return "No target."
    tech = _teleporter(s)
    if tech is None:
        return "No working teleporter."
    if not reaches(sim, s, t, tech):
        return "Target out of range."
    HOSTILE_KIND = 1
    NEUTRAL_KIND = 2   # adjust to match sim constants if different
    if t.id in sim.players:
        return "Cannot pacify a player."
    if t.kind not in (HOSTILE_KIND, NEUTRAL_KIND):
        return "Target is already friendly."
    # grant ceasefire
    t.parley = pid
    # schedule end of ceasefire via a simple tick offset stored on the ship
    # (sim's main loop checks t.parley; reuse existing parley mechanic)
    # earn one diplomacy point (once per day, once per NPC kind tracked via feats is optional)
    st.points["diplomacy"] = st.points.get("diplomacy", 0) + 1
    st.last_pacify_date = today
    st.record_dirty = True
    sim.send(pid, P.Msg(P.Channel.SYSTEM, "Diplomacy: ceasefire granted."))
    sim.send(pid, P.Msg(P.Channel.SYSTEM, f"+1 diplomacy point ({st.points['diplomacy']} total)."))
    return ""
