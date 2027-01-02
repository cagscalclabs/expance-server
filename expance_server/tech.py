"""Ship technology as data: what every interchangeable part *is* and *does*.

Each kind of part is a small frozen object (a "tech") that carries its
numbers and points at the functions that act for it. The code that uses a
part never asks "is this a laser? a launcher? a shield?": it looks the part
up and calls what the part says, e.g.

    part = PARTS[pid]                      # ships.PARTS
    part.tech.fire(sim, ship, weapon)      # actions.fire_emitter / fire_launcher
    munition.hit(sim, target, ...)         # actions.hit_warhead / ...
    part.tech.contribute(stats, fit)       # its share of the derived stats

Adding a weapon is adding an entry (and, if it behaves in a new way, one
function in actions.py), not another branch somewhere in the simulation.

* :class:`Family` groups weapons by what they fire. A mount fires only its
  own family: a rocket pod fires rockets (homing or salvo), never torpedoes;
  a disruptor bank fires disruptor bolts, never laser pulses.
* :class:`StatId` / :data:`STATS`: the stats a docked pilot can upgrade on a
  module (Systems, [stat]); each tech class lists which of its fields an
  upgrade raises (``BOOST``) and :meth:`Tech.upgraded` returns the improved
  copy that the ship actually flies with.
* :class:`Munition`: a round (an item in the hold) for a launcher family.

Behaviour lives in actions.py (fire, hit); these objects only refer to it.
"""
from __future__ import annotations

import dataclasses
import functools
import math
from dataclasses import dataclass
from enum import IntEnum
from typing import Callable, ClassVar

from . import actions as A
from . import pointdefense as PD
from .clock import fticks, seconds, ticks

C = 299_792_458.0             # m/s


# ---- weapon families ------------------------------------------------------------


class Family(IntEnum):
    LASER = 1
    PLASMA = 2
    DISRUPTOR = 3
    ROCKET = 4
    TORPEDO = 5
    DART = 6
    SOLAR = 7
    ELECTRIC = 8


FAMILY_NAMES = {Family.LASER: "Laser", Family.PLASMA: "Plasma", Family.DISRUPTOR: "Disruptor",
                Family.ROCKET: "Rocket", Family.TORPEDO: "Torpedo", Family.DART: "Dart",
                Family.SOLAR: "Solar", Family.ELECTRIC: "Electric"}
ENERGY_FAMILIES = frozenset({Family.LASER, Family.PLASMA, Family.DISRUPTOR, Family.SOLAR,
                             Family.ELECTRIC})
PROJECTILE_FAMILIES = frozenset({Family.ROCKET, Family.TORPEDO, Family.DART})


# ---- upgradeable stats --------------------------------------------------------------


class StatId(IntEnum):
    DAMAGE = 1
    RATE = 2          # shorter cooldown
    EFFICIENCY = 3    # less energy a shot, and more range (EFFICIENCY_RANGE)
    BANK = 4          # shots in a fire-at-will volley
    MAGAZINE = 5      # rounds ready in a launcher
    RELOAD = 6        # faster reload from the hold
    POOL = 7          # shield points
    RECHARGE = 8      # shield points a second
    THRUST = 9        # engine thrust
    OUTPUT = 10       # generator output
    COOLING = 11      # radiator heat a second
    RANGE = 12        # sensor range
    CAPACITY = 13     # capacitor charge / hold space
    TURN = 14         # RCS turning
    WARP = 15         # engine max warp factor (warp-capable engines only)
    SPEED = 16        # a launcher's rounds: faster, turning as tightly
    CLOAK = 17        # a cloaking device: harder for sensors to find (paid in stealth points)
    ECONOMY = 18      # a fusion reactor: more out of a kilogram of gas, and of the radiation (gas.py)
    REPAIR = 19       # an auto-repair module: points a second (repair.py)
    PRECISION = 20    # a QI Drive: how near its mark it lands (qi.py)
    THRIFT = 21       # a fabricator: less material and power for what it makes (fabricator.py)
    HASTE = 22        # ... and the quicker made
    INTEL = 23        # a sensor array: better at scanning other ships (intel.py) ...
    RESIST = 24       # ... and at keeping them from scanning this one
    TARGETING = 25    # ... and ships it can keep locked at once (Sim.lock_max)
    GAIN = 26         # an amplifier: free levels it gives what it feeds (Amplifier)
    QTEL_SCRAMBLE = 27    # a quantum teleporter: harder for the target to detect the beam
    QTEL_INTRUSION = 28   # ... more uses before the pool empties
    QTEL_EFFICIENCY = 29  # ... lower power cost for cargo transport
    QTEL_RANGE = 30       # ... farther reach
    MULTITASK = 31        # a fabricator: how many recipes it runs at once (fabricator.py)


@dataclass(frozen=True)
class StatSpec:
    """An upgradeable stat: what each level does (its factor), the same on
    a ship and a station; how many levels there are is the owner's
    (SHIP_MAX_UPGRADE_LEVELS, BASE_MAX_UPGRADE_LEVELS: max_level)."""
    id: int
    name: str                 # <= 12 chars (wire)
    step: float               # per level: fraction (mul / less) or units (add)
    mode: str                 # "mul": x (1 + step L), "less": x (1 - step L) (at least
                              # LESS_FLOOR), "add": + step L, "steps": + the sum of the
                              # first L entries of `steps` (no more levels than steps)
    steps: tuple[float, ...] = ()


SHIP_MAX_UPGRADE_LEVELS = 3   # levels a ship's part can take in each stat
BASE_MAX_UPGRADE_LEVELS = 10  # ... and a station's module
ADVANCED_RANKS = 2            # Advanced Defense / Combat I and II (advanced.py) add to both ...
LEVELS_PER_RANK = 2           # ... this many levels each
DEFENSE, COMBAT = "defense", "combat"      # what a tech's BRANCH can be
EFFICIENCY_RANGE = 0.25       # a gun reaches this much further per efficiency level (a tighter
#                               beam), up to a ship's top level: a station's gun at level 10
#                               must not outreach every lock on it
AIM_PER_LEVEL = 0.02          # a sensor array's Range level: weapons reach this much further
AIM_MAX = 0.15                # ... all its arrays together (more, and torpedoes run dry on the way)
LESS_FLOOR = 0.25             # "less" stats come down to at most this share


WARP_STEPS = (0.35, 0.35, 0.35)   # warp factor each engine upgrade level adds (+1.05 at 3)

STATS: dict[int, StatSpec] = {s.id: s for s in (
    StatSpec(StatId.DAMAGE, "Damage", 0.10, "mul"),
    StatSpec(StatId.RATE, "Fire rate", 0.10, "less"),
    StatSpec(StatId.EFFICIENCY, "Efficiency", 0.10, "less"),
    StatSpec(StatId.BANK, "Volley", 1, "add"),
    StatSpec(StatId.MAGAZINE, "Magazine", 1, "add"),
    StatSpec(StatId.RELOAD, "Reload", 0.15, "less"),
    StatSpec(StatId.POOL, "Shield pool", 0.15, "mul"),
    StatSpec(StatId.RECHARGE, "Recharge", 0.15, "mul"),
    StatSpec(StatId.THRUST, "Thrust", 0.10, "mul"),
    StatSpec(StatId.OUTPUT, "Output", 0.10, "mul"),
    StatSpec(StatId.COOLING, "Cooling", 0.15, "mul"),
    StatSpec(StatId.RANGE, "Range", 0.15, "mul"),
    StatSpec(StatId.CAPACITY, "Capacity", 0.20, "mul"),
    StatSpec(StatId.TURN, "Turning", 0.10, "mul"),
    StatSpec(StatId.SPEED, "Round speed", 0.15, "mul"),
    StatSpec(StatId.CLOAK, "Cloak", 1.0, "add"),
    StatSpec(StatId.ECONOMY, "Efficiency", 0.10, "mul"),
    StatSpec(StatId.WARP, "Max warp", 0.0, "steps", steps=WARP_STEPS),
    StatSpec(StatId.REPAIR, "Repair rate", 0.0, "steps", steps=(0.5, 0.5, 1.0)),   # 1 to 3 points/s
    StatSpec(StatId.PRECISION, "Precision", 0.0, "steps", steps=(-500e3, -300e3, -150e3)),   # 1000 to 50 km
    StatSpec(StatId.THRIFT, "Efficiency", 0.04, "less"),
    StatSpec(StatId.HASTE, "Speed", 0.20, "mul"),
    StatSpec(StatId.INTEL, "Intel", 1, "add"),
    StatSpec(StatId.RESIST, "Intel resist", 1, "add"),
    StatSpec(StatId.TARGETING, "Targeting", 0.0, "steps", steps=(1, 1)),   # 2, then 3 at once
    StatSpec(StatId.GAIN, "Boost", 0.0, "steps", steps=(1, 1)),       # +1 as sold, then +2, +3
    StatSpec(StatId.QTEL_SCRAMBLE, "Scramble", 0.0, "steps", steps=(1, 1, 1)),   # +1 per level (adds 15 to roll)
    StatSpec(StatId.QTEL_INTRUSION, "Intrusion", 0.0, "steps", steps=(1, 1, 1)), # +1 pool per level
    StatSpec(StatId.QTEL_EFFICIENCY, "Efficiency", 0.0, "steps", steps=(1, 1, 1)), # 500→750→1000→1500 kg/PU
    StatSpec(StatId.QTEL_RANGE, "Beam range", 0.0, "steps", steps=(1, 1, 1)),    # 25→30→35→40 km
    StatSpec(StatId.MULTITASK, "Work slots", 0.0, "steps", steps=(1, 1)),       # 1 → 2 → 3 simultaneous
)}
def max_level(stat: int, base: bool = False, extra: int = 0) -> int:
    """How many levels `stat` takes on a ship (or, base, a station), with
    `extra` more unlocked (advanced.py): of a "less" stat only those that
    still lower it (LESS_FLOOR)."""
    spec = STATS[stat]
    cap = BASE_MAX_UPGRADE_LEVELS if base else SHIP_MAX_UPGRADE_LEVELS
    if spec.mode == "steps":
        return min(cap, len(spec.steps))
    if spec.mode == "less":
        return max(cap, min(cap + extra, math.ceil((1.0 - LESS_FLOOR) / spec.step - 1e-9)))
    return cap + extra


def top_level(tech: "Tech", stat: int, base: bool = False, rank: int = 0) -> int:
    """How many levels `stat` of a part takes for a pilot with `rank` of its
    branch (advanced.py). A magazine with a limit (Launcher.most) has the
    same one on a ship and on a station."""
    if stat == StatId.MAGAZINE and tech.most:
        return tech.most - tech.mag + rank
    return max_level(stat, base, LEVELS_PER_RANK * rank if tech.branch_of(stat) else 0)


def level_limit(tech: "Tech", stat: int, base: bool = False) -> int:
    """The most levels `stat` of a part can have in a saved design (a magazine
    from before Launcher.most has more than top_level: its owner is paid back)."""
    return max_level(stat, base, ADVANCED_RANKS * LEVELS_PER_RANK if tech.branch_of(stat) else 0)


SHIP_ONLY = frozenset({StatId.ECONOMY})    # stations burn no gas
POINT_STATS = {StatId.CLOAK: "stealth"}   # a level costs one of these points, no credits
UPGRADE_COST_SHARE = 0.35     # credits per level: this x the part's price x the level
UPGRADE_S_PER_TONNE = 15.0    # s per tonne of the part x the level (station rate)


def boosted(value: float, stat: int, level: int) -> float:
    spec = STATS[stat]
    if spec.mode == "steps":
        return value + sum(spec.steps[:level])
    if spec.mode == "add":
        return value + spec.step * level
    if spec.mode == "less":
        return value * max(LESS_FLOOR, 1.0 - spec.step * level)
    return value * (1.0 + spec.step * level)


def upgrade_cost(part_cost: int, level: int) -> int:
    """Credits to take a stat from level - 1 to `level`."""
    return max(50, round(part_cost * UPGRADE_COST_SHARE * level))


def upgrade_seconds(mass_t: float, level: int) -> float:
    """Work (s at the base rate) to take a stat to `level`."""
    return mass_t * UPGRADE_S_PER_TONNE * level


# ---- techs --------------------------------------------------------------------------


@dataclass(frozen=True)
class Fit:
    """Where a part sits (for its contribution to the derived stats)."""
    section: int
    alloy_strength: float = 1.0


SHIELD_PARTS, ENERGY_PARTS = "shields", "energy guns"      # what an Amplifier feeds


def _fmt_m(m: float) -> str:
    return f"{m / 1000:.1f} km" if m >= 1000 else f"{m:.0f} m"


@dataclass(frozen=True)
class Tech:
    """What a part is. Subclasses add numbers, the stats they upgrade
    (BOOST: stat -> (fields, integer?)) and how they add to Stats."""
    BOOST: ClassVar[dict[int, tuple[tuple[str, ...], bool]]] = {}
    BRANCH: ClassVar[str] = ""          # DEFENSE / COMBAT: more levels to unlock (advanced.py)
    BRANCHES: ClassVar[dict[int, str]] = {}     # ... for one stat only: stat -> branch

    def branch_of(self, stat: int) -> str:
        return self.BRANCH or self.BRANCHES.get(stat, "")

    @property
    def fed_by(self) -> str:
        """Which amplifiers feed it (Amplifier.feeds), "" if none."""
        return SHIELD_PARTS if isinstance(self, Shield) else ENERGY_PARTS if isinstance(self, Emitter) else ""

    @property
    def upgrades(self) -> tuple[int, ...]:
        return tuple(self.BOOST)

    @property
    def base_upgrades(self) -> tuple[int, ...]:
        """Those worth having on a player station."""
        return tuple(s for s in self.upgrades if s not in SHIP_ONLY)

    def upgraded(self, levels: dict[int, int] | None) -> "Tech":
        """This tech with upgrade levels {stat: level} applied."""
        if not levels:
            return self
        changes = {}
        for stat, lvl in levels.items():
            spec = self.BOOST.get(stat)
            if spec is None or lvl <= 0 or stat not in self.upgrades:
                continue
            fields, whole = spec
            for f in fields:
                v = boosted(getattr(self, f), stat, lvl)
                changes[f] = max(1, int(round(v))) if whole else v
        return dataclasses.replace(self, **changes) if changes else self

    def contribute(self, st, fit: Fit) -> None:
        """Add this part's share to ships.Stats."""

    def lines(self) -> list[tuple[str, str]]:
        """(label, value) rows for the part's stats screen."""
        return []


@dataclass(frozen=True)
class Bridge(Tech):
    def lines(self):
        return [("Role", "Command")]


@dataclass(frozen=True)
class Generator(Tech):
    output: float                       # PU/s at full health
    radiation: float = 0.0              # PU/s out of gas (gas.py); 0: it burns none
    economy: float = 1.0                # x what a kilogram of gas gives
    thirst: float = 1.0                 # x the gas for the same power (an antimatter core's)
    blast: float = 0.0                  # it goes off when it is destroyed (combat.Hull)
    BOOST: ClassVar = {StatId.OUTPUT: (("output",), False), StatId.ECONOMY: (("economy",), False)}

    @property
    def upgrades(self) -> tuple[int, ...]:
        return tuple(s for s in self.BOOST if s != StatId.ECONOMY or self.radiation > 0)

    @property
    def dry_output(self) -> float:
        """PU/s out of gas: Efficiency counts double here."""
        return self.radiation * (2.0 * self.economy - 1.0) if self.radiation else self.output

    @property
    def yields(self) -> float:
        """x what a kilogram of gas gives, all told."""
        return self.economy / self.thirst

    def contribute(self, st, fit):
        st.gen += self.output

    def lines(self):
        rows = [("Output", f"{self.output:.1f} PU/s")]
        if self.radiation:
            rows += [("Out of gas", f"{self.dry_output:.1f} PU/s"), ("Gas use", f"{100 / self.yields:.0f}%")]
        if self.blast:
            rows.append(("Destroyed", "explodes"))
        return rows


HEAT, FIELD, PULL = "starlight", "electric", "gravity"     # what a Collector lives off (harvest.py)


@dataclass(frozen=True)
class Collector(Generator):
    """A reactor that needs no fuel, but something around it to draw on: `output`
    is what it makes at x1 (harvest.gain)."""
    source: str = HEAT
    most: float = 5.0                   # x its output, at best
    least: float = 0.25                 # x its output in open space

    @property
    def trickle(self) -> float:
        """PU/s it makes anywhere."""
        return self.least * self.output

    def contribute(self, st, fit):
        st.gen += self.trickle          # (all a design can count on)

    def lines(self):
        return [("Rated", f"{self.output:.1f} PU/s"), ("Feeds on", self.source),
                ("Range", f"{self.trickle:.1f}-{self.output * self.most:.0f} PU/s")]


@dataclass(frozen=True)
class Drive(Tech):
    thrust: float                       # N
    sublight: float                     # fraction of c
    warp: float                         # max warp factor, 0 = none
    holds: int = 0                      # drives in all a warp stack with it takes (0: any number)
    field: str = ""                     # it stacks only with drives of the same field (ship_warp)
    share: float = 0.6                  # x its factor that each extra one of its field adds
    BOOST: ClassVar = {StatId.THRUST: (("thrust",), False), StatId.WARP: (("warp",), False)}

    @property
    def upgrades(self) -> tuple[int, ...]:
        # an engine with no warp coil has no warp to raise
        return tuple(s for s in self.BOOST if s != StatId.WARP or self.warp > 0)

    def contribute(self, st, fit):
        st.thrust += self.thrust
        st.sublight = max(st.sublight, self.sublight * C)
        if self.warp > 0:                 # ships.derive stacks these (ship_warp)
            st.warp_drives.append((self.warp, self))

    def lines(self):
        return [("Thrust", f"{self.thrust / 1e6:.2f} MN"), ("Sublight", f"{self.sublight:.2f} c"),
                ("Warp", warp_text(self.warp) if self.warp else "none"),
                *([("Stacks", f"up to {self.holds}" if self.holds > 1 else "no")] if self.holds else [])]


WARP_STACK = 0.6    # share of each extra warp engine's factor added to the best one's


def stack_warp(factors, share: float = WARP_STACK) -> float:
    """The best engine's warp factor, plus `share` x each other one's (two
    warp-2 engines: 2 + 0.6 x 2 = 3.2). Engines with no warp (0) add nothing."""
    fs = sorted((f for f in factors if f > 0), reverse=True)
    return fs[0] + share * sum(fs[1:]) if fs else 0.0


def ship_warp(engines) -> float:
    """A ship's max warp from its engines, as (factor now, Drive) pairs: the fastest stack
    they can make. Drives stack with others of their `field`, and a stack takes no
    more drives in all than any drive in it `holds`; the rest only push (thrust)."""
    best = 0.0
    fields: dict[str, list] = {}
    for f, d in engines:
        fields.setdefault(d.field, []).append((f, d))
    for group in fields.values():
        for most in {d.holds for _, d in group}:
            able = sorted((f for f, d in group if not d.holds or most and d.holds >= most), reverse=True)
            best = max(best, stack_warp(able[:most or None], group[0][1].share))
    return best


WARP_TOP = 25.5     # no ship goes faster, however many drives (STATUS: tenths in a byte)


def warp_text(w: float) -> str:
    """A warp factor for people: 6, 2.25, 3.2."""
    return f"{round(w, 2):g}"


@dataclass(frozen=True)
class Rcs(Tech):
    turn_k: float = 6000.0              # deg/s x t of turning
    BOOST: ClassVar = {StatId.TURN: (("turn_k",), False)}

    def contribute(self, st, fit):
        st.turn_k += self.turn_k

    def lines(self):
        return [("Turning", f"{self.turn_k:.0f} deg t/s")]


@dataclass(frozen=True)
class ArmorPlate(Tech):
    points: int = 20                    # armor on its section, x the alloy's strength

    def contribute(self, st, fit):
        st.armor[fit.section] += round(self.points * fit.alloy_strength)

    def lines(self):
        return [("Armor", f"+{self.points}")]


@dataclass(frozen=True)
class Radiator(Tech):
    cooling: float                      # heat/s at full cooling level
    BOOST: ClassVar = {StatId.COOLING: (("cooling",), False)}

    def contribute(self, st, fit):
        st.cooling += self.cooling

    def lines(self):
        return [("Cooling", f"{self.cooling:.1f} heat/s")]


@dataclass(frozen=True)
class Hold(Tech):
    kg: float                           # cargo capacity
    BOOST: ClassVar = {StatId.CAPACITY: (("kg",), False)}

    def contribute(self, st, fit):
        st.hold_kg += int(self.kg)

    def lines(self):
        return [("Capacity", f"{self.kg / 1000:.1f} t")]


@dataclass(frozen=True)
class Shield(Tech):
    pool: float                         # points
    recharge: float                     # points/s at full shield power
    draw: float                         # PU/s while recharging
    BRANCH: ClassVar = DEFENSE
    BOOST: ClassVar = {StatId.POOL: (("pool",), False), StatId.RECHARGE: (("recharge",), False)}

    def contribute(self, st, fit):
        st.shields += self.pool

    def lines(self):
        return [("Absorbs", f"{self.pool:.0f} pts"), ("Recharge", f"{self.recharge:.1f}/s"),
                ("Draw", f"{self.draw:.1f} PU/s")]


@dataclass(frozen=True)
class Sensor(Tech):
    range: float                        # m added to the sensor range
    aim: float = 0.05                   # share the ship's weapons reach further (Sim.reach_gain)
    intel: int = 0                      # what its levels add to a scan (intel.py) ...
    resist: int = 0                     # ... and against one
    locks: int = 1                      # ships locked at once (the best array counts, not the sum)
    BOOST: ClassVar = {StatId.RANGE: (("range",), False), StatId.INTEL: (("intel",), False),
                       StatId.RESIST: (("resist",), False), StatId.TARGETING: (("locks",), True)}
    BRANCHES: ClassVar = {StatId.INTEL: COMBAT, StatId.RESIST: DEFENSE}

    @property
    def base_upgrades(self):
        return (StatId.RANGE,)          # (only ships scan, are scanned, and pick their targets)

    def upgraded(self, levels):
        t = super().upgraded(levels)
        n = (levels or {}).get(StatId.RANGE, 0)
        return dataclasses.replace(t, aim=self.aim + AIM_PER_LEVEL * n) if n > 0 else t

    def contribute(self, st, fit):
        st.sensor_range += self.range

    def lines(self):
        return [("Range", f"+{self.range / C:.2f} ls"), ("Gun range", f"+{100 * self.aim:.0f}%"),
                ("Intel", f"+{self.intel}"), ("Resist", f"+{self.resist}"), ("Targets", f"{self.locks}")]


@dataclass(frozen=True)
class AutoRepair(Tech):
    rate: float                         # module points a second (repair.py), a PU each
    BOOST: ClassVar = {StatId.REPAIR: (("rate",), False)}

    @property
    def base_upgrades(self):
        return ()                       # (a station mends itself)

    def lines(self):
        return [("Mends", f"{self.rate:.1f} HP/s"), ("Uses", f"{self.rate:.1f} PU/s")]


@dataclass(frozen=True)
class Cloak(Tech):
    strength: float                     # against a sensor's (cloak.odds)
    draw: float                         # PU/s while the ship is hidden
    BOOST: ClassVar = {StatId.CLOAK: (("strength",), False)}

    def lines(self):
        return [("Cloak", f"strength {self.strength:.0f}"), ("Draw", f"{self.draw:.1f} PU/s")]


@dataclass(frozen=True)
class Interposer(Tech):
    radius: float                       # m from its mark: where it lands (qi.py)
    energy: float                       # PU a jump, all at once from the capacitor
    BOOST: ClassVar = {StatId.PRECISION: (("radius",), False)}

    @property
    def base_upgrades(self):
        return ()                       # (a station stays where it is)

    def lines(self):
        return [("Lands", f"in {self.radius / 1000:.0f} km"), ("Jump", f"{self.energy:.0f} PU")]


@dataclass(frozen=True)
class Fabricator(Tech):
    """A starbase's factory (fabricator.py); no ship carries one."""
    rate: float                         # credits' worth of goods a second
    material: float = 1.0               # x what a recipe takes, and x its power
    slots: int = 1                      # simultaneous recipes (1 to 3; Work slots upgrade)
    BOOST: ClassVar = {StatId.THRIFT: (("material",), False), StatId.HASTE: (("rate",), False),
                       StatId.MULTITASK: (("slots",), True)}

    def lines(self):
        return [("Makes", f"{self.rate * 3600:.0f} cr/h"), ("Material", f"{100 * self.material:.0f}%"),
                ("Slots", str(self.slots))]


@dataclass(frozen=True)
class Capacitor(Tech):
    charge: float                       # PU stored
    BOOST: ClassVar = {StatId.CAPACITY: (("charge",), False)}

    def contribute(self, st, fit):
        st.capacitor += self.charge

    def lines(self):
        return [("Stores", f"{self.charge:.0f} PU")]


@dataclass(frozen=True)
class Amplifier(Tech):
    """Works as `gain` more levels, free, in every upgradeable stat of each part
    aboard that it feeds: past the usual top level, and only while it is online
    (Hull.amplify). The best one counts, not the sum."""
    feeds: str                          # SHIELD_PARTS or ENERGY_PARTS
    gain: int = 1
    BOOST: ClassVar = {StatId.GAIN: (("gain",), True)}

    def lines(self):
        return [("Feeds", self.feeds), ("Boost", f"+{self.gain} level{'s' if self.gain > 1 else ''}")]


@dataclass(frozen=True)
class Teleporter(Tech):
    """Quantum teleporter: beam cargo / run intrusion sessions (transport.py).
    scramble_level, intrusion_level, efficiency_level, range_level are upgraded
    via QTEL_SCRAMBLE / QTEL_INTRUSION / QTEL_EFFICIENCY / QTEL_RANGE."""
    scramble_level: int = 0      # +15 to detection roll per level (0-3)
    intrusion_level: int = 0     # intrusion pool = 1 + this (0-3, pool 1-4)
    efficiency_level: int = 0    # cargo power divisor: 500→750→1000→1500 kg/PU
    range_level: int = 0         # beam range: 25 + 5*level km (25/30/35/40)
    BOOST: ClassVar = {
        StatId.QTEL_SCRAMBLE:    (("scramble_level",),   True),
        StatId.QTEL_INTRUSION:   (("intrusion_level",),  True),
        StatId.QTEL_EFFICIENCY:  (("efficiency_level",), True),
        StatId.QTEL_RANGE:       (("range_level",),      True),
    }

    @property
    def intrusion_pool(self) -> int:
        return 1 + self.intrusion_level

    @property
    def scramble_bonus(self) -> int:
        return self.scramble_level * 15

    @property
    def range_m(self) -> float:
        return (25_000 + self.range_level * 5_000)  # metres

    @property
    def efficiency_divisor(self) -> int:
        return (500, 750, 1000, 1500)[self.efficiency_level]

    @property
    def intrusion_draw(self) -> float:
        """PU/s drawn from capacitor while an intrusion is active."""
        return self.intrusion_pool * 2.0

    def lines(self):
        return [
            ("Pool", f"{self.intrusion_pool} uses"),
            ("Scramble", f"+{self.scramble_bonus}"),
            ("Range", f"{self.range_m / 1000:.0f} km"),
            ("Beam cost", f"per {self.efficiency_divisor} kg"),
        ]


@dataclass(frozen=True)
class Mount(Tech):
    """A weapon mount: what it fires (family), where it can aim (arc, a
    half-angle about its section's facing) and how it fires (fire)."""
    family: int
    arc: float                          # deg off its section's facing
    fire: Callable                      # (sim, ship, weapon, salvo=False) -> bool
    BRANCH: ClassVar = COMBAT

    @property
    def energy_weapon(self) -> bool:
        return self.family in ENERGY_FAMILIES


@dataclass(frozen=True)
class Emitter(Mount):
    """An energy weapon: each shot is a charge from the capacitor, flown as
    a bolt that `hit` applies to whatever it strikes."""
    cooldown: float = fticks(0.5)       # ticks between shots (fractions carry over)
    energy: float = 4.0                 # PU a shot (from the capacitor)
    damage: float = 20.0                # inside `full`
    damage_far: float = 8.0             # at `range` (linear in between)
    full: float = 1200.0                # m
    range: float = 4000.0               # m
    heat: float = 3.0                   # into its own section a shot
    speed: float = 2000.0               # bolt, m/s
    streak: float = 600.0               # m: drawn length (motion blur)
    style: int = 0                      # look (fx.BOLT_STYLES)
    bank: int = 3                       # shots in a fire-at-will volley
    hit: Callable = A.hit_laser         # (sim, target, from_world, tech, amount, attacker, name)
    gain: Callable | None = None        # (sim, ship) -> x its damage where the ship is
    intercept: bool = False             # a laser with Efficiency: it can do point defense (pointdefense.py)
    BOOST: ClassVar = {StatId.DAMAGE: (("damage", "damage_far"), False),
                       StatId.RATE: (("cooldown",), False),
                       StatId.EFFICIENCY: (("energy",), False),
                       StatId.BANK: (("bank",), True)}

    def upgraded(self, levels):
        t = super().upgraded(levels)
        n = min(SHIP_MAX_UPGRADE_LEVELS, (levels or {}).get(StatId.EFFICIENCY, 0))
        if n <= 0:
            return t
        k = 1.0 + EFFICIENCY_RANGE * n
        return dataclasses.replace(t, full=self.full * k, range=self.range * k,
                                   intercept=self.family == Family.LASER)

    def damage_at(self, d: float) -> float:
        """What a shot does from `d` m away."""
        k = 0.0 if d <= self.full else min(1.0, (d - self.full) / max(1.0, self.range - self.full))
        return self.damage - (self.damage - self.damage_far) * k

    # the pre-1.13 name of `damage`, for the balance notes and old tests
    @property
    def thermal(self) -> float:
        return self.damage

    @property
    def thermal_far(self) -> float:
        return self.damage_far

    def lines(self):
        return [("Family", FAMILY_NAMES[self.family]),
                ("Damage", f"{self.damage:.0f}-{self.damage_far:.0f}"),
                ("Range", f"{_fmt_m(self.full)}-{_fmt_m(self.range)}"),
                ("Cooldown", f"{seconds(self.cooldown):.1f} s"), ("Energy", f"{self.energy:.1f} PU"),
                ("Arc", f"{self.arc:.0f} deg"), ("Volley", f"{self.bank} shots"),
                *([("Starlight", f"x{A.STAR_GAIN_MIN:g} to x{A.STAR_GAIN_MAX:g}")]
                  if self.gain is not None else []),
                *([("Point def.", f"to {_fmt_m(self.range * PD.REACH)}")] if self.intercept else [])]


@dataclass(frozen=True)
class Launcher(Mount):
    """A launcher: fires rounds of its family (Munition) from a magazine
    that reloads one round at a time from the hold."""
    mag: int = 4                        # rounds ready
    reload: int = ticks(3.0)            # ticks per round brought up from the hold
    cooldown: float = fticks(1.5)       # ticks between launches
    speed: float = 1.0                  # x its rounds' speed (Munition.faster)
    most: int = 0                       # rounds its magazine can be upgraded to (0: the usual levels), one more a rank of COMBAT
    BOOST: ClassVar = {StatId.MAGAZINE: (("mag",), True), StatId.RELOAD: (("reload",), True),
                       StatId.SPEED: (("speed",), False)}

    def lines(self):
        return [("Family", FAMILY_NAMES[self.family]), ("Magazine", f"{self.mag} round{'' if self.mag == 1 else 's'}"),
                ("Reload", f"{seconds(self.reload):.1f} s/round"),
                ("Cooldown", f"{seconds(self.cooldown):.1f} s"), ("Arc", f"{self.arc:.0f} deg")]


@dataclass(frozen=True)
class Munition:
    """A round for a launcher family (an item in the hold)."""
    item: int
    family: int
    kinetic: float
    explosive: float
    launch_speed: float                 # m/s added along the mount's facing
    accel: float                        # m/s^2
    max_speed: float                    # m/s relative to the launch velocity
    turn: float                         # deg/s homing; 0 = unguided
    burn: int                           # ticks of motor
    ttl: int                            # ticks before it self-destructs
    fuse: float                         # m proximity fuse (+ the target's radius)
    lock_range: float                   # m; 0 = never locks
    blast: float                        # m: the explosion's size
    style: int                          # look (fx.MOTOR_RGB)
    hit: Callable = A.hit_warhead
    tough: float = 90.0                 # its hit points, and
    size: float = 6.0                   # m from its middle that a bolt still hits it (pointdefense.py)

    @property
    def guided(self) -> bool:
        return self.turn > 0 and self.lock_range > 0

    def faster(self, k: float) -> "Munition":
        """This round from a launcher that makes its rounds `k` x as fast
        (StatId.SPEED). It homes as much quicker too: at the old turn rate its
        circle would widen with the speed, and it would swing past what it
        chases."""
        return self if k == 1.0 else _faster(self, k)

    def lines(self):
        return [("Warhead", f"{self.kinetic:.0f} kin {self.explosive:.0f} exp"),
                ("Speed", f"{self.max_speed:.0f} m/s"),
                ("Guidance", f"{self.turn:.0f} deg/s" if self.guided else "none"),
                ("Lock", _fmt_m(self.lock_range) if self.guided else "-")]


@functools.lru_cache(maxsize=256)
def _faster(m: Munition, k: float) -> Munition:
    return dataclasses.replace(m, launch_speed=m.launch_speed * k, accel=m.accel * k,
                               max_speed=m.max_speed * k, turn=m.turn * k)


@functools.lru_cache(maxsize=512)
def aimed(t, k: float):
    """An Emitter or a Munition whose ship's sensors have it reach (or lock)
    `k` x as far."""
    if isinstance(t, Munition):
        return dataclasses.replace(t, lock_range=t.lock_range * k)
    return dataclasses.replace(t, full=t.full * k, range=t.range * k)


__all__ = ["Amplifier", "ENERGY_PARTS", "SHIELD_PARTS", "WARP_TOP", "ArmorPlate", "AutoRepair", "AIM_MAX", "aimed", "Bridge", "Capacitor", "Cloak", "Collector", "FIELD", "HEAT", "PULL", "POINT_STATS", "Drive", "ENERGY_FAMILIES", "Emitter",
           "FAMILY_NAMES", "Fabricator", "Family", "Fit", "Generator", "Hold", "Interposer", "Launcher", "Munition",
           "PROJECTILE_FAMILIES", "Radiator", "Rcs", "STATS", "Sensor", "Shield", "StatId",
           "StatSpec", "Tech", "Mount", "boosted", "upgrade_cost", "upgrade_seconds", "max_level",
           "level_limit", "top_level", "ADVANCED_RANKS", "LEVELS_PER_RANK", "DEFENSE", "COMBAT",
           "SHIP_MAX_UPGRADE_LEVELS", "BASE_MAX_UPGRADE_LEVELS"]
