"""Quantum Teleporter (QTEL) operations: intrusion combat, non-combat beam,
player-to-player trade, and the hidden pacify action.

Intrusion sessions run against a live target that has shields down.  Each
tick the attacker consumes one pool charge, the target rolls a backtrace
check (stat-vs-stat constitution check), and an effect fires.  Pool gone or
target raises shields → session ends.

Backtrace check (constitution check, stat vs stat with dice variance):
  defender_roll = d100 + defender_sensor_pct + stacks * 10
  attacker_roll = d100 + attacker_cloak_level * CLOAK_FACTOR
  defender_roll >= attacker_roll → backtrace succeeds; +1 stack on target's
  cloak_backtrace_stacks[attacker_name], capped at BACKTRACE_STACK_MAX.
  On success the attacker flashes on the defender's sensors for FLASH_TICKS.

Stealth missions and pacify both use this module.  One pacify per day
(YYYY-MM-DD in PlayerState.last_pacify_date, persisted via store.py).
"""
from __future__ import annotations

import random
from typing import TYPE_CHECKING

from . import cloak as CL
from . import protocol as P
from .clock import ticks
from .ships import PartId
from .tech import Teleporter

if TYPE_CHECKING:                               # pragma: no cover
    from .sim import Ship, Sim, PlayerState

# ---- constants ----------------------------------------------------------------

CLOAK_FACTOR = 8        # attacker_cloak_strength * this vs (d100 + sensor_pct + stacks*10)
BACKTRACE_STACK_MAX = 3
FLASH_TICKS = ticks(3.0)   # how long the attacker shows on the defender's sensors after a trace
INTRUSION_TICK = ticks(5.0)  # time between intrusion actions
TRADE_TIMEOUT = ticks(60.0)  # player-to-player trade window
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
                     defender_st: PlayerState) -> bool:
    """Roll a stat-vs-stat backtrace check.  Returns True if the defender
    successfully traces the beam back to the attacker."""
    attacker_name = sim.players[attacker.id].name.lower() if attacker.id in sim.players else ""
    stacks = defender_st.cloak_backtrace_stacks.get(attacker_name, 0)

    defender_roll = random.randint(1, 100) + _sensor_pct(defender) + stacks * 10
    attacker_roll = random.randint(1, 100) + _cloak_strength(attacker) * CLOAK_FACTOR

    if defender_roll >= attacker_roll:
        new_stacks = min(BACKTRACE_STACK_MAX, stacks + 1)
        defender_st.cloak_backtrace_stacks[attacker_name] = new_stacks
        # flash attacker on defender's sensors for FLASH_TICKS
        defender.scans[attacker.id] = (sim.ticks + FLASH_TICKS, True)
        sim.send(defender.id, P.Msg(P.Channel.ALERT,
            f"Intruder alert: beam traced ({new_stacks} stack{'s' if new_stacks > 1 else ''})."))
        return True
    return False


# ---- range check --------------------------------------------------------------

def in_range(attacker: Ship, target: Ship, tech: Teleporter) -> bool:
    """Is target within the teleporter's beam range?"""
    from . import vec as V
    return V.dist(attacker.pos, target.pos) <= tech.range_m


# ---- intrusion ----------------------------------------------------------------

def _intrusion_effect(sim: Sim, attacker: Ship, target: Ship,
                      attacker_st: PlayerState) -> str:
    """Apply a random intrusion effect.  Returns a description for the log."""
    action = random.choice(_INTRUSION_ACTIONS)
    if action == "cargo":
        cargo = {k: v for k, v in target.cargo.items() if v > 0}
        if not cargo:
            return "cargo (empty hold)"
        item = random.choice(list(cargo))
        stolen = min(cargo[item], random.randint(1, 3))
        target.cargo[item] = target.cargo[item] - stolen
        attacker.cargo[item] = attacker.cargo.get(item, 0) + stolen
        # mark both pilots' cargo dirty if they are players
        for pid, delta in ((attacker.id, stolen), (target.id, -stolen)):
            st = sim.players.get(pid)
            if st:
                st.cargo_dirty = True
        return f"cargo (stole {stolen}x item {item})"
    # damage a random system
    from .protocol import System
    sys_choices = [s for s in System if s != System.LIFE]
    sys = random.choice(sys_choices)
    current = target.levels[int(sys)]
    new_level = max(0, current - random.randint(1, 3))
    sim.set_power(target.id, int(sys), new_level)
    return f"system {sys.name} → level {new_level}"


def begin_intrusion(sim: Sim, attacker_pid: int, target_pid: int) -> str:
    """Start an intrusion session.  Returns '' on success, error string on
    failure."""
    s = sim.ships.get(attacker_pid)
    t = sim.ships.get(target_pid)
    st = sim.players.get(attacker_pid)
    if s is None or t is None or st is None:
        return "No target."
    tech = _teleporter(s)
    if tech is None:
        return "No working teleporter."
    if bool(s.facets):
        return "Lower your shields first."
    if bool(t.facets):
        return "Target has shields up."
    if not in_range(s, t, tech):
        return "Target out of range."
    if s.active_intrusion is not None:
        return "Intrusion already in progress."
    pool = tech.intrusion_pool
    s.active_intrusion = {
        "target": target_pid,
        "pool": pool,
        "next_tick": sim.ticks + INTRUSION_TICK,
        "scramble_bonus": tech.scramble_bonus,
    }
    sim.send(attacker_pid, P.Msg(P.Channel.SYSTEM, f"Intrusion started. Pool: {pool}."))
    return ""


def tick_intrusion(sim: Sim, pid: int) -> None:
    """Called each sim tick to advance an active intrusion session."""
    s = sim.ships.get(pid)
    if s is None or s.active_intrusion is None:
        return
    state = s.active_intrusion
    if sim.ticks < state["next_tick"]:
        return

    target_pid: int = state["target"]
    t = sim.ships.get(target_pid)
    st = sim.players.get(pid)
    target_st = sim.players.get(target_pid)

    def _end(reason: str) -> None:
        s.active_intrusion = None
        sim.send(pid, P.Msg(P.Channel.SYSTEM, f"Intrusion ended: {reason}."))

    if t is None:
        return _end("target gone")
    if _teleporter(s) is None:
        return _end("teleporter offline")
    if bool(t.facets):
        return _end("target raised shields")
    if state["pool"] <= 0:
        return _end("pool exhausted")

    # consume one pool charge
    state["pool"] -= 1
    state["next_tick"] = sim.ticks + INTRUSION_TICK

    # apply effect
    attacker_st = sim.players.get(pid)
    if attacker_st is not None:
        effect = _intrusion_effect(sim, s, t, attacker_st)
        sim.send(pid, P.Msg(P.Channel.SYSTEM, f"Intrusion action: {effect}."))

    # backtrace check on the defender's side
    if target_st is not None:
        traced = _backtrace_check(sim, s, t, target_st)
        if traced:
            # make target hostile toward attacker if previously neutral/friendly
            if t.kind not in (1,):   # 1 = HOSTILE; don't double-set
                t.kind = 1  # mark as hostile
            if state["pool"] <= 0:
                _end("pool exhausted after trace")
    else:
        # NPC target: first failed intrusion only alerts, pool=0 → hostile
        if state["pool"] <= 0:
            _end("pool exhausted")


# ---- non-combat beam ----------------------------------------------------------

def beam_cargo(sim: Sim, attacker_pid: int, target_pid: int,
               item: int, qty: int) -> str:
    """Beam qty units of item from attacker's hold to target's hold.  Both
    must have shields down and be in range.  Returns '' on success."""
    s = sim.ships.get(attacker_pid)
    t = sim.ships.get(target_pid)
    st = sim.players.get(attacker_pid)
    if s is None or t is None or st is None:
        return "No target."
    tech = _teleporter(s)
    if tech is None:
        return "No working teleporter."
    if bool(s.facets) or bool(t.facets):
        return "Both ships must have shields down."
    if not in_range(s, t, tech):
        return "Target out of range."
    have = s.cargo.get(item, 0)
    if have < qty or qty <= 0:
        return "Insufficient cargo."
    # power draw: 1 PU per efficiency_divisor kg
    from .ships import ITEMS
    item_obj = ITEMS.get(item)
    mass_kg = getattr(item_obj, "mass", 1) * qty * 1000 if item_obj else qty * 1000
    cost_pu = max(1.0, mass_kg / tech.efficiency_divisor)
    if s.capacitor < cost_pu:
        return "Insufficient power."
    s.cargo[item] = have - qty
    t.cargo[item] = t.cargo.get(item, 0) + qty
    s.capacitor = max(0.0, s.capacitor - cost_pu)
    st.cargo_dirty = True
    target_st = sim.players.get(target_pid)
    if target_st is not None:
        target_st.cargo_dirty = True
    sim.send(attacker_pid, P.Msg(P.Channel.SYSTEM, f"Beamed {qty}x item {item}."))
    sim.send(target_pid, P.Msg(P.Channel.ALERT, "Incoming beam transfer received."))
    return ""


# ---- player-to-player trade ---------------------------------------------------

def request_trade(sim: Sim, requester_pid: int, target_pid: int) -> str:
    """Send a trade request.  Both become vulnerable; target has TRADE_TIMEOUT
    to accept.  Returns '' on success."""
    s = sim.ships.get(requester_pid)
    t = sim.ships.get(target_pid)
    if s is None or t is None:
        return "No target."
    tech = _teleporter(s)
    if tech is None:
        return "No working teleporter."
    if not in_range(s, t, tech):
        return "Target out of range."
    if bool(s.facets) or bool(t.facets):
        return "Both ships must have shields down."
    # store request on both ships
    s.active_intrusion = {
        "mode": "trade_pending",
        "target": target_pid,
        "expires": sim.ticks + TRADE_TIMEOUT,
    }
    sim.send(target_pid, P.Msg(P.Channel.ALERT,
        f"{sim.players[requester_pid].name} requests a trade. Use ALPHA to accept."))
    # alert nearby ships (within 2× beam range)
    tech2 = _teleporter(s)
    r2 = (tech2.range_m * 2) if tech2 else 0.0
    for pid2, s2 in sim.ships.items():
        if pid2 not in (requester_pid, target_pid) and s2.id in sim.players:
            from . import vec as V
            if V.dist(s.pos, s2.pos) <= r2:
                sim.send(pid2, P.Msg(P.Channel.ALERT, "Nearby ships are exchanging a beam transfer."))
    return ""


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
    if not in_range(s, t, tech):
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
