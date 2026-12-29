"""Gas: what fusion reactors and antimatter cores burn, where a ship collects it, and what is left
to run on without any.

Each of them brings a tank (TANK_KG). It burns the poorest gas aboard
first and tops itself up from the cargo hold. How long a kilogram lasts goes
with the power really used; KINDS gives minutes at one plain reactor's full
output. An antimatter core takes twice the gas for the same power
(tech.Generator.thirst). A fission reactor needs no gas and carries what load it can first.

Collecting is automatic: any pilot's ship out of warp in a cloud, or in orbit
round a gas giant, takes gas in: first the tank, then the hold.

Out of gas, a reactor's capacitor feeds off the background radiation: a
trickle (ships' tech.Generator.radiation), so the pilot has to shed load. The
Efficiency upgrade stretches a kilogram a little and raises the trickle more.

Docked ships run on the dock's power, and the server's own ships on nothing at
all (Ship.gas is None).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import protocol as P
from . import vec as V
from .galaxy import SECTOR_M, VOID
from .physics import GAS_GIANT_R
from .protocol import BodyKind
from .ships import COLLECTORS, GAS_BURNERS, ITEMS, PARTS, ItemId, PartId, cargo_kg

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim

TANK_KG = 100.0                # of each reactor that burns it
FULL_PU = PARTS[PartId.FUSION_REACTOR].tech.output      # PU/s
GIANT_REACH = 3.5              # planet radii (high orbit is at 3)
CLOUD_REACH = 1.05             # cloud radii (the autopilot stops at the edge)
WARN_AT = (0.25, 0.10)         # of a full tank, hold included
NONE, INTAKE = 255, 0x80       # STATUS `gas`: no tank; bit: collecting


@dataclass(frozen=True)
class Kind:
    minutes: float             # a kilogram lasts at FULL_PU
    seconds: float             # to collect one

    @property
    def energy(self) -> float:
        return self.minutes * 60.0 * FULL_PU       # PU a kilogram


KINDS: dict[int, Kind] = {     # poorest first
    ItemId.HYDROGEN: Kind(5.0, 5.0),
    ItemId.DEUTERIUM: Kind(8.0, 10.0),
    ItemId.HELIUM3: Kind(12.0, 15.0),
    ItemId.EXOTIC_GAS: Kind(25.0, 20.0),
}


# ---- the tank
def capacity(s: Ship) -> float:
    return TANK_KG * sum(len(s.hull.by_part.get(p, ())) for p in GAS_BURNERS)


def in_tank(s: Ship) -> float:
    return sum(s.gas.values()) if s.gas else 0.0


def room(s: Ship) -> float:
    return 0.0 if s.gas is None else max(0.0, capacity(s) - in_tank(s))


def fill(s: Ship) -> None:
    """A new ship's: full of hydrogen."""
    cap = capacity(s)
    s.gas = {ItemId.HYDROGEN: cap} if cap else {}
    s.gas_warned = 0


def add(s: Ship, item: int, kg: float) -> None:
    s.gas[item] = s.gas.get(item, 0.0) + kg


def dry(s: Ship) -> bool:
    """Must its reactors that burn gas make do with the background radiation?"""
    return s.gas is not None and s.docked is None and not s.gas


def energy(s: Ship) -> float:
    """PU in the gas aboard, hold included (before Efficiency)."""
    return sum(k.energy * ((s.gas or {}).get(i, 0.0) + s.cargo.get(i, 0)) for i, k in KINDS.items())


def burn(sim: Sim, s: Ship, pu: float, economy: float) -> None:
    """Take the gas for `pu` of energy out of the tank."""
    if not s.gas or s.docked is not None or _practising(sim, s):
        return
    pu /= economy
    for item, kind in KINDS.items():
        have = s.gas.get(item, 0.0)
        if have <= 0.0:
            continue
        kg = min(have, pu / kind.energy)
        pu -= kg * kind.energy
        s.gas[item] = have - kg
        if s.gas[item] <= 1e-9:
            del s.gas[item]
        if pu <= 1e-9:
            break


def load(s: Ship) -> bool:
    """Top the tank up from the hold, poorest first. True if any moved."""
    moved = False
    for item in KINDS:
        n = min(int(room(s) + 1e-6), s.cargo.get(item, 0))
        if n > 0:
            add(s, item, n)
            s.cargo[item] -= n
            if not s.cargo[item]:
                del s.cargo[item]
            moved = True
    return moved


def saved(s: Ship) -> dict[str, float]:
    return {str(int(i)): round(kg, 4) for i, kg in (s.gas or {}).items()}


def restore(s: Ship, d) -> None:
    """The tank as saved() had it; a ship saved before there was gas gets a full one."""
    fill(s)
    if not isinstance(d, dict):
        return
    left, s.gas = capacity(s), {}
    for item in KINDS:
        kg = d.get(str(int(item)), 0.0)
        if isinstance(kg, (int, float)) and not isinstance(kg, bool) and math.isfinite(kg) and kg > 0:
            s.gas[item] = min(left, float(kg))
            left -= s.gas[item]
            if not s.gas[item]:
                del s.gas[item]


def move(old: Ship, new: Ship) -> None:
    """After a refit: the gas stays aboard; what no longer fits the tanks goes
    to the hold. Tanks where there were none come full."""
    if not capacity(old):
        fill(new)
        return
    new.gas, new.gas_warned, left = {}, old.gas_warned, capacity(new)
    for item in reversed(KINDS):                    # the best stays in the tank
        kg = (old.gas or {}).get(item, 0.0)
        fits = min(kg, left)
        left -= fits
        if fits > 0:
            new.gas[item] = fits
        if int(kg - fits):
            new.cargo[item] = new.cargo.get(item, 0) + int(kg - fits)


# ---- where it is
def source(sim: Sim, s: Ship) -> tuple[int, int] | None:
    """(gas, body) the ship is in reach of."""
    info = sim.galaxy.sector(s.sx, s.sy)
    if not info.bodies:
        return None
    where = sim.where(s.sx, s.sy)
    best = None
    for i, b in enumerate(info.bodies):
        gas = gas_of(info, b)
        if gas is not None and V.dist(s.pos, where[i]) <= b.radius * (
                GIANT_REACH if b.kind == BodyKind.PLANET else CLOUD_REACH):
            if best is None or KINDS[gas].minutes > KINDS[best[0]].minutes:
                best = gas, i
    return best


def gas_of(info, b) -> int | None:
    if b.kind == BodyKind.NEBULA:
        return ItemId.EXOTIC_GAS if info.env == VOID else ItemId.DEUTERIUM
    if b.kind == BodyKind.ASTEROIDS and b.name.endswith(" cloud"):
        return ItemId.HYDROGEN
    if b.kind == BodyKind.PLANET and b.radius > GAS_GIANT_R:
        return ItemId.HELIUM3
    return None


def _practising(sim: Sim, s: Ship) -> bool:
    st = sim.players.get(s.id)
    return s.spar != 0 or st is not None and st.practice is not None and st.practice.state == "active"


def step(sim: Sim, s: Ship) -> None:
    """Once a second for a pilot's ship: load, collect, warn."""
    from .sim import body_name
    if s.gas is None or _practising(sim, s):
        return
    if load(s):
        sim._cargo_changed(s)
    src = None if s.warp or s.docked is not None else source(sim, s)
    if src != s.gas_from:
        if s.gas_from is not None and s.gas_got:
            _say(sim, s, f"Collected {s.gas_got} kg of {ITEMS[s.gas_from[0]].name.lower()}.")
        s.gas_from, s.gas_got, s.gas_acc, s.gas_full = src, 0, 0.0, False
        if src is not None:
            _say(sim, s, f"Collecting {ITEMS[src[0]].name.lower()}: "
                         f"{body_name(sim.galaxy.sector(s.sx, s.sy), src[1])}.")
    if src is not None:
        s.gas_acc += 1.0 / KINDS[src[0]].seconds
        while s.gas_acc >= 1.0:
            s.gas_acc -= 1.0
            _take(sim, s, src[0])
    _warn(sim, s)


def _take(sim: Sim, s: Ship, item: int) -> None:
    if room(s) >= 1.0:
        add(s, item, 1.0)
    elif cargo_kg(s.cargo) + ITEMS[item].mass_kg <= sim.hold_capacity(s):
        s.cargo[item] = s.cargo.get(item, 0) + 1
        sim._cargo_changed(s)
    else:
        if not s.gas_full:
            s.gas_full = True
            _say(sim, s, "No more room for gas.")
        return
    s.gas_full = False
    s.gas_got += 1


def _warn(sim: Sim, s: Ship) -> None:
    cap = capacity(s)
    if not cap:
        return
    left = (in_tank(s) + sum(s.cargo.get(i, 0) for i in KINDS)) / cap
    level = len(WARN_AT) + 1 if dry(s) else sum(left <= x for x in WARN_AT)
    if level > s.gas_warned:
        text = "Out of gas: background radiation only. [trace]" if level > len(WARN_AT) else \
            f"Gas low: {left:.0%} of a tank left."
        sim.send(s.id, P.Msg(P.Channel.ALERT, text))
    s.gas_warned = level


def _say(sim: Sim, s: Ship, text: str) -> None:
    sim.send(s.id, P.Msg(P.Channel.SYSTEM, text))


# ---- what the pilot is told
def status(s: Ship) -> int:
    """STATUS `gas`: % of the tank, INTAKE while collecting; NONE: no tank."""
    cap = capacity(s)
    if s.gas is None or not cap:
        return NONE
    pct = min(100, math.ceil(100.0 * in_tank(s) / cap - 1e-6))
    return pct | (INTAKE if s.gas_from is not None and not s.gas_full else 0)


def report(s: Ship) -> tuple[int, int]:
    """POWER (gas, gas_minutes): kg aboard, hold included, and how long it lasts
    at the present draw; 0xFFFF each: no tank, or none burning."""
    if s.gas is None or not capacity(s):
        return 0xFFFF, 0xFFFF
    kg = in_tank(s) + sum(s.cargo.get(i, 0) for i in KINDS)
    mins = energy(s) / s.gas_use / 60.0 if s.gas_use > 0 else math.inf
    return min(0xFFFE, math.ceil(kg - 1e-6)), int(min(0xFFFE, mins)) if mins < math.inf else 0xFFFF


def short_for(sim: Sim, s: Ship, sx: int, sy: int, pos: V.Vec) -> bool:
    """Is a course there likely to take more gas than there is aboard?"""
    from .sim import C, LIFE_DRAW, WARP_DRAW_FACTOR
    if s.gas is None or not capacity(s):
        return False
    d = V.length(((sx - s.sx) * SECTOR_M + pos[0] - s.pos[0],
                  (sy - s.sy) * SECTOR_M + pos[1] - s.pos[1], pos[2] - s.pos[2]))
    drive, w = sim._drive_draw(s), sim.warp_cap(s)
    other = sum(s.req[1:]) if s.req else LIFE_DRAW
    fission = sum(m.tech.output for m in s.hull.working(PartId.FISSION))
    if w >= 1.0:
        speed, draw = 2.0 ** w * C, drive * WARP_DRAW_FACTOR * 2.0 ** (w - max(1.0, sim.warp_rating(s)))
    else:
        speed, draw = sim.sublight_cap(s), drive
    fission += sum(m.tech.trickle for p in COLLECTORS for m in s.hull.working(p))     # (on the way: no more)
    if speed <= 0:
        return False
    fusion = [m.tech for p in GAS_BURNERS for m in s.hull.working(p)]
    if not fusion:
        return False
    most = sum(t.output for t in fusion)
    burn_pu = min(most, max(0.0, draw + other - fission))     # (shared as in Sim._step_power)
    return burn_pu * d / speed > energy(s) * sum(t.output * t.yields for t in fusion) / most


__all__ = ["KINDS", "TANK_KG", "burn", "capacity", "dry", "fill", "load", "move", "report", "restore",
           "room", "saved", "short_for", "source", "status", "step"]
