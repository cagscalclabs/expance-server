"""Player stations (starbases): the records, the rules and the saved file.

A pilot founds a station for STATION_COST credits where their ship is (it
appears STATION_DEPLOY ahead). It is then a construction site: it shows in
space (CONTACTS, VIEW) but not on the chart, the World Map or the
waypoint list. The owner brings STATION_STEEL steel plates to it; once all
of them are delivered it takes STATION_BUILD_S to finish (real time, so a
restart does not lose the work). A finished station:

* feels where it stands (starlight, gravity, rocks, void space), and comes
  with the modules that takes, at a higher price (site_needs);
* is a dock for its owner and the members the owner names (anyone else is
  refused), with refits, its inventory (see panel.py) and repairs;
* has STATION_SLOTS module slots (up to STATION_MAX_SLOTS bought), filled
  with modules from STATION_PARTS bought with credits and steel; it needs
  a generator (the first one comes with it, and the last cannot go);
* has its own credit pool: members give credits to it, and slots, modules
  and upgrades are paid from it. Modules take BASE_MAX_UPGRADE_LEVELS
  levels in each stat their part upgrades (tech.max_level(base=True)),
  more for a pilot who has unlocked them (advanced.py);
* is built heavier: its shields and armor plates are worth STATION_WARD times
  what they are on a ship (ADVANCED_POWER, for weapons too, and ADVANCED_SLOTS more
  slots for an owner who has bought Advanced starbases);
* fights back: its weapons (STATION_MIGHT times as strong as on a ship; its
  launchers load from the stock) turn all round onto anyone who attacked it in
  the last STATION_FOE_S (other players may attack it; the Vex leave it be).
  Its owner and members hear of an attack (ALERT, and the hull at 75, 50
  and 25 %); those offline are told when they next launch (`notices`);
* keeps a **stock** of rounds: the owner sets a daily supply budget, and
  once a day (SUPPLY_DAY_S) that much of the pool buys rounds at the
  nearest Waypoint's prices, split evenly over those on its buy list, into
  the stock (up to stock_capacity). The same run sells what is on its sell
  list for BUYBACK of what it cost the station (`orders`, `paid`). The owner
  takes from the stock free, members at what it cost and MARKUP, less for
  those who have given to the pool (`gave`, price_for), paid into the pool;
* with a Fabricator (fabricator.py), makes goods into its stock from the steel in
  its stores;
* can be moved by its owner (`move`): for MOVE_SHARE of what it has cost, once in
  MOVE_EVERY, not under attack; out of action for MOVE_S;
* destroyed, drops LOOT_SHARE of its pool, stock and steel to whoever
  fought there: its attackers and its defenders (`spoils`).

Only the owner downgrades or detaches modules, edits the members or renames
it. In the sim a station is a Ship of kind ContactKind.STARBASE built from
`design()`; this module holds the record and its rules, not the physics.

The file (stations.json in the data dir): {"v": 1, "next": id, "stations":
[record, ...]}; see Station.to_json.
"""
from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from .clock import TICK_RATE
from .ships import (ALLOYS, COLLECTORS, FRAMES, HOLDS, ITEMS, LAUNCHERS, MUNITIONS, PARTS, SELL_RATE, WEAPON_PARTS, Alloy,
                    Design, FrameId, GENERATORS, ItemCat, ItemId, PartId, build_plates)
from . import advanced as AD
from . import cloak as CL
from . import fabricator as FB
from . import pointdefense as PD
from . import shields as SD
from .tech import ADVANCED_RANKS, StatId, level_limit, top_level, upgrade_cost

log = logging.getLogger("expance.stations")

STATION_COST = 50_000         # cr to found one ...
STATION_COST_MORE = 25_000    # ... and this much more for each the pilot has already
STATION_STEEL = 250           # steel plates to finish it (98 kg each: 24.5 t, three hold-loads)
STATION_BUILD_S = 1800        # s to finish once the steel is all there (real time)
STATION_SLOTS = 4             # module slots it starts with
MAX_OWNED = 5                 # stations a pilot can have, one of them in a sector
STATION_MAX_SLOTS = 12
SLOT_COST = 8_000             # cr for the k-th slot bought: k x this ...
SLOT_STEEL = 20               # ... and k x this many steel plates
MODULE_STEEL_SHARE = 1.0      # steel plates per module: this x its build plates
DETACH_REFUND = 0.5           # a module detached: this share of its price back to the pool
DOWNGRADE_REFUND = 0.5        # a level taken off: this share of what it cost
STATION_MIN_SEP = 100_000.0   # m from any other station (a Waypoint's or a pilot's)
STATION_DEPLOY = 3_000.0      # m ahead of the ship it is founded from
STATION_NEAR = 20_000.0       # m: how close a pilot must be to deliver steel to a site
SITE_STOP = 300.0             # m beyond its radius: where the autopilot to a site stops
STATION_G_MAX = 2.0           # m/s^2: the most pull a site may feel (it holds station)
STATION_RADIUS = 300.0        # m (drawn, docked at, hit)
STATION_MIGHT = 1.5           # its weapons do this many times their damage aboard a ship ...
STATION_WARD = 1.5            # ... and its shields (pool, recharge) and armor plates are worth this many times as much
# Advanced starbases: a pilot buys it once (buy_advanced), for every station they own
ADVANCED_RING = 4             # sold to who has docked this far out
ADVANCED_COST = 100_000       # cr, their own
ADVANCED_POWER = 1.75         # instead of STATION_MIGHT and STATION_WARD
ADVANCED_SLOTS = 2            # over STATION_MAX_SLOTS (as many as its frame has: SITES)
STATION_FOE_S = 60            # s it remembers who attacked it
STATION_REPAIR = 0.02         # fraction of its hull a second, once STATION_CALM_S unhurt
STATION_CALM_S = 30
# Harsh places. A finished pilot's station feels where it stands, and is founded
# with the modules that takes (site_needs), at most MAX_KIT:
# * starlight: radiators for HEAT_MARGIN x the heat;
# * a pull over STATION_G_MAX: fusion drives to hold it (hold_per_drive), else its
#   frame gives way (not its modules: mended, the drives hold it again);
# * an asteroid field's core: armor plates against the rocks;
# * void space: sensor arrays enough to aim by.
MAX_KIT = 7                   # (so at least four slots are left to buy)
ROCK_PLATES = {"rock": 3, "dust": 1}
ROCK_EVERY = {"rock": 30.0, "dust": 60.0}    # s between strikes, on average ...
ROCK_HITS = {"rock": (10.0, 40.0), "dust": (2.0, 8.0)}    # ... and what one does (kinetic)
VOID_SENSORS = 2
# * a magnetar: capacitor banks to take its flares (magnetar.SURGE_BANKS);
# * a black hole of its own sector: radiators for its gamma-ray bursts (singularity.BURST_RADIATORS).
STRAIN_K = 2.0                # structure a second in every section, per m/s^2 its drives lack
HOLD_SLACK = 1.1              # (the pull varies a little as the bodies move)
HOLD_DRAW = 1.0               # PU/s a drive uses to hold it
HEAT_MARGIN = 1.25
HOT_ALARM, HOT_CALM = 60.0, 30.0             # a section's heat: its friends are told; told again after
STATION_DOCK = 600.0          # m beyond its radius: docking range
MAX_MEMBERS = 12
NAME_MAX = 12                 # a station's name (it goes on the chart: SECTOR)
CALLSIGN_MAX = 16
# the daily supply run (the Base Inv tab's "Supply orders")
SUPPLY_DAY_S = 86_400         # s between runs (real time)
SUPPLY_STEP = 500             # cr a press when the owner sets the budget
SUPPLY_MAX = 100_000          # cr a day at most
SUPPLY_OFF = 0.15             # off a run's prices for each diplomacy point the owner has put in ...
SUPPLY_DEALS = 3              # ... this many at most (more would make rounds worth buying to sell)
# what members pay for stock: percent of what it cost the station ...
MARKUP = 10                   # ... this much more ...
GIVER_OFF = 30                # ... less up to this, by their share of all that was ever given to the pool ...
MEMBER_TOP = 90               # ... but no more than this % of the Waypoint price, unless it cost the station more
#                               (nor less than Waypoints buy at, SELL_RATE: else it is bought to be sold)
BUYBACK = 0.9                 # what a supply run sells stock for: this x what it cost the station
# what the supply run does with a kind of goods (Station.orders)
HOLD, BUY, SELL = 0, 1, 2
ORDER_NAMES = ("Hold", "Buy", "Sell")
KEEP_MOST = 9999              # the most a buy order can ask for (0: no limit)
STOCK_BASE_KG = 75_000        # what the stock holds without cargo-hold modules
# moving it
MOVE_SHARE = 0.1              # of what it has cost (Station.worth), from its pool and stores
MOVE_S = 1800                 # s until it works again at the new place (real time)
MOVE_EVERY = 86_400           # s between moves
MOVE_CALM_S = 600             # s since the last hit on it
# destroyed: what it drops, and to whom
LOOT_SHARE = 0.5              # of its pool, stock and steel stores
DEFEND_R = 30_000.0           # m: its owner and members this close took part
FRAME_REBUILD_PLATES = 100    # plates to rebuild the whole frame structure in a better alloy
ALARMS = (0.75, 0.5, 0.25)    # hull shares the owner and members are told of
ALARM_RESET = 0.9             # repaired above this: the alarms start again
MAX_NOTICES = 6               # kept a pilot while they are away

# what a station may fit: every ship weapon, and fusion drives (to hold it against
# a strong pull; it does not travel); the bridge (control hub) is built in. Blueprint parts only for a pilot
# who may build them (panel.py)
STATION_PARTS = (PartId.FISSION, PartId.FUSION_REACTOR, *COLLECTORS, PartId.LIGHT_SHIELD, PartId.SHIELD,
                 PartId.HEAVY_SHIELD, *WEAPON_PARTS, PartId.FUSION_DRIVE, PartId.SENSOR, PartId.CAPACITOR,
                 PartId.RADIATOR, PartId.ARMOR, *HOLDS, PartId.FABRICATOR,
                 PartId.ADVANCED_SHIELDS, PartId.ADVANCED_EMITTER)
FIRST_GENERATOR = PartId.FISSION
# what a supply run buys: the rounds (what a ship needs to fight)
SUPPLY_ITEMS = tuple(i.id for i in sorted(ITEMS.values(), key=lambda i: i.id)
                     if i.cat == ItemCat.AMMUNITION and i.stocked)

# the places for modules on the frame, (section, slot): round the six sections, so
# that those fitted without a choice spread over it (the bridge is fore, slot 0)
SITES = tuple((s, i) for i in range(3) for s in range(6)
              if (s, i) != (0, 0) and i < FRAMES[FrameId.STARBASE].slots[s])


class StationError(Exception):
    """A station action refused: the text says why (<= 52 chars)."""


@dataclass
class Plan:
    """Other modules for a station (Station.plan)."""
    modules: list[list]             # as Station.modules will be
    fabs: list[dict]                # as Station.fabs will be
    added: list[int]                # parts to buy ...
    gone: list[int]                 # ... and parts to take off
    cr: int                         # from the pool (negative: back into it)
    steel: int
    changes: bool


@dataclass
class Station:
    id: int
    name: str
    owner: str                      # the owner's callsign
    sx: int
    sy: int
    pos: tuple[float, float, float]  # where it is (kept up to date by the sim)
    credits: int = 0                # its own pool
    built: int = 0                  # steel plates delivered toward finishing it
    done_at: float = 0.0            # unix time it is finished (0: steel still wanted)
    steel: int = 0                  # steel plates in its stores (after it is finished)
    slots: int = STATION_SLOTS
    modules: list[list] = field(default_factory=list)   # [part, {stat: level}, alloy, place (SITES)]
    members: list[str] = field(default_factory=list)
    hull: dict | None = None        # saved damage: {"sections": [[s, a]..], "keel": k, "hp": [..]}
    founded: float = 0.0
    budget: int = 0                 # cr a day for the supply run (0: none)
    restock_at: float = 0.0         # unix time of the next run
    stock: dict[int, int] = field(default_factory=dict)  # item -> count (SUPPLY_ITEMS)
    kit: list[int] | None = None    # until it is finished: the parts it comes with besides the generator
    ref: int = -1                   # the body it rides with (Sim.frame_at), -1 for none ...
    rel: tuple[float, float, float] = (0.0, 0.0, 0.0)    # ... and where it is from that
    fabs: list[dict] = field(default_factory=list)       # its fabricators' orders (fabricator.py), in order
    moving: bool = False            # moved, and not working again yet (done_at: when it is)
    moved: float = 0.0              # unix time it last set off
    faction: str = ""               # "": a pilot's; else whose (endgame.FACTION: the Time-shifters)
    frame_alloy: int = 0            # Alloy the frame structure was rebuilt in (0 = steel)
    bridge_alloy: int = 0           # Alloy the control bridge was rebuilt in (0 = steel)
    paid: dict[int, float] = field(default_factory=dict)  # item -> cr one in stock cost it, on average (cost_of)
    orders: dict[int, tuple[int, int]] = field(default_factory=dict)  # item -> (HOLD/BUY/SELL, how many to keep)
    gave: dict[str, int] = field(default_factory=dict)   # callsign (lower) -> cr given to the pool, ever
    ship: int = 0                   # runtime: its Ship id in the sim
    foes: dict[int, int] = field(default_factory=dict)   # runtime: player id -> tick last hostile
    defenders: dict[int, int] = field(default_factory=dict)  # runtime: friend -> tick they hit a foe
    alarm: int = 0                  # runtime: ALARMS announced so far
    warned: int = -10_000           # runtime: tick the owner was last told of an attack
    trouble: set[str] = field(default_factory=set)   # runtime: what its friends have been told of (_warn)
    opened: bool = False            # runtime: its finish has been seen (chart, free generator)

    # ---- who
    def owned_by(self, name: str) -> bool:
        return bool(self.owner) and name.lower() == self.owner.lower()

    def member(self, name: str) -> bool:
        return name.lower() in (m.lower() for m in self.members)

    def friend(self, name: str) -> bool:
        return self.owned_by(name) or self.member(name)

    # ---- state
    def complete(self, now: float) -> bool:
        return self.done_at > 0 and now >= self.done_at

    def steel_wanted(self) -> int:
        return max(0, STATION_STEEL - self.built)

    def generators(self) -> int:
        return sum(1 for m in self.modules if m[0] in GENERATORS)

    def slot_price(self) -> tuple[int, int]:
        """(cr, steel) for the next slot."""
        k = self.slots - STATION_SLOTS + 1
        return SLOT_COST * k, SLOT_STEEL * k

    def worth(self) -> tuple[int, int]:
        """(cr, steel) it has cost: founding, slots, modules and their levels."""
        cr, steel = STATION_COST, STATION_STEEL
        for k in range(1, self.slots - STATION_SLOTS + 1):
            cr, steel = cr + SLOT_COST * k, steel + SLOT_STEEL * k
        for i, entry in enumerate(self.modules):
            part, levels = entry[0], entry[1]
            c, s = module_price(part)
            cr, steel = cr + c, steel + s
            cr += sum(upgrade_cost(PARTS[part].cost, n) for lvl in levels.values() for n in range(1, lvl + 1))
            alloy = self.module_alloy(i)
            if alloy:
                cr += build_plates(part) * ITEMS[ALLOYS[alloy].item].price
        return cr, steel

    def move_price(self) -> tuple[int, int]:
        cr, steel = self.worth()
        return math.ceil(cr * MOVE_SHARE), math.ceil(steel * MOVE_SHARE)

    def module_alloy(self, k: int) -> int:
        """The alloy of the k-th module (Alloy.STEEL if not set)."""
        m = self.modules[k]
        return int(m[2]) if len(m) > 2 and int(m[2]) in ALLOYS else Alloy.STEEL

    def places(self) -> list[int]:
        """The place (index into SITES) of each module. One without (from before
        they were chosen) has the first that is free."""
        def own(m) -> int:
            return m[3] if len(m) > 3 and isinstance(m[3], int) and 0 <= m[3] < len(SITES) else -1
        taken = {own(m) for m in self.modules}
        free = [k for k in range(len(SITES)) if k not in taken]
        out: list[int] = []
        for m in self.modules[:len(SITES)]:
            k = own(m)
            out.append(k if k >= 0 and k not in out else free.pop(0))
        return out

    def settle(self) -> None:
        """Every module's place written down: from here on it stays there."""
        for k, place in enumerate(self.places()):
            m = self.modules[k]
            self.modules[k] = [m[0], m[1], self.module_alloy(k), place]

    def site(self, k: int) -> tuple[int, int]:
        """(section, slot) of the k-th module."""
        return SITES[self.places()[k]]

    def free_places(self, section: int | None = None) -> list[int]:
        taken = set(self.places())
        return [k for k, (s, _) in enumerate(SITES) if k not in taken and section in (None, s)]

    def design(self) -> Design:
        """Its frame with the control hub and its modules (upgrades as mods)."""
        f = FRAMES[FrameId.STARBASE]
        rows = [[0] * n for n in f.slots]
        alloy_rows = [[0] * n for n in f.slots]
        rows[0][0] = PartId.BRIDGE
        alloy_rows[0][0] = self.bridge_alloy
        mods = []
        any_alloy = bool(self.bridge_alloy)
        for k, place in enumerate(self.places()):
            part, levels = self.modules[k][0], self.modules[k][1]
            alloy = self.module_alloy(k)
            s, i = SITES[place]
            rows[s][i] = part
            alloy_rows[s][i] = alloy
            if alloy:
                any_alloy = True
            for stat, lvl in levels.items():
                if lvl > 0:
                    mods.append((s, i, int(stat), int(lvl)))
        d = Design(FrameId.STARBASE, tuple(tuple(r) for r in rows),
                   mods=tuple(sorted(mods)) or None)
        if any_alloy:
            alloys = tuple(tuple(r) for r in alloy_rows)
            d = Design(FrameId.STARBASE, d.slots, mods=d.mods,
                       alloys=alloys)
        return d

    # ---- rules (each raises StationError, or changes the record)
    def give(self, credits: int = 0, steel: int = 0, by: str = "") -> None:
        credits, steel = max(0, credits), max(0, steel)
        self.credits += credits
        self.steel += steel
        worth = credits + steel * ITEMS[ItemId.STEEL].price
        if by and worth:
            self.gave[by.lower()] = self.gave.get(by.lower(), 0) + worth

    def kept_kg(self) -> int:
        """What its inventory weighs: the stock and the steel not yet built into anything."""
        return stock_kg(self.stock) + self.steel * ITEMS[ItemId.STEEL].mass_kg

    def share(self, name: str) -> float:
        """0..1: how much of all that was ever given to the pool `name` gave."""
        total = sum(self.gave.values())
        return self.gave.get(name.lower(), 0) / total if total else 0.0

    def buy_slot(self, most: int = STATION_MAX_SLOTS) -> str:
        if self.slots >= most:
            raise StationError(f"All {most} slots are open.")
        cr, st = self.slot_price()
        self._charge(cr, st)
        self.slots += 1
        return f"Slot {self.slots} opened: {cr:,} cr, {st} steel."

    def add_module(self, part: int, section: int | None = None) -> str:
        """`section`: where (None: the first free place)."""
        if part not in STATION_PARTS:
            raise StationError("A station cannot fit that.")
        if len(self.modules) >= self.slots:
            raise StationError("No free slot: buy one first.")
        free = self.free_places(section)
        if not free:
            raise StationError("No room in that section.")
        cr, st = module_price(part)
        self._charge(cr, st)
        self.settle()
        self.modules.append([int(part), {}, Alloy.STEEL, free[0]])
        if part == PartId.FABRICATOR:
            self.fabs.append(FB.blank())
        return f"Fitted a {PARTS[part].name.lower()}: {cr:,} cr, {st} steel."

    def refund(self, k: int) -> int:
        """cr back for taking module k off, its upgrades with it."""
        part, levels, *_ = self._module(k)
        return int(PARTS[part].cost * DETACH_REFUND) + sum(
            int(upgrade_cost(PARTS[part].cost, n) * DOWNGRADE_REFUND)
            for lvl in levels.values() for n in range(1, lvl + 1))

    def replace_generator(self, k: int, part: int) -> str:
        """Another generator in the slot of module k, in one go: the last one can't
        be detached, and a full station has no slot to fit the new one in first."""
        old = self._module(k)[0]
        if old not in GENERATORS or part not in GENERATORS or part not in STATION_PARTS or part == old:
            raise StationError("Only a generator, for another kind.")
        (cr, steel), back = module_price(part), self.refund(k)
        self._charge(cr - back, steel)               # (what the old one gives goes toward it)
        self.settle()
        self.modules[k] = [int(part), {}, Alloy.STEEL, self.modules[k][3]]
        return f"{PARTS[part].name} in: {cr:,} cr, {steel} steel, {back:,} cr back."

    def detach(self, k: int) -> str:
        part, _levels, *_ = self._module(k)
        if part in GENERATORS and self.generators() <= 1:
            raise StationError("A station needs a generator.")
        back = self.refund(k)
        if part == PartId.FABRICATOR:
            del self.fabs[self.fab_index(k)]
        self.settle()                                # (the others stay where they are)
        del self.modules[k]
        self.credits += back
        return f"Detached the {PARTS[part].name.lower()}: {back:,} cr back."

    def plan(self, rows) -> Plan:
        """What it takes to have the modules of `rows` (a Design's slots). One that
        stays where it is keeps its levels and alloy, and so does one that moves; the
        rest are bought and taken off."""
        if len(rows) != len(FRAMES[FrameId.STARBASE].slots) or any(
                len(r) != n for r, n in zip(rows, FRAMES[FrameId.STARBASE].slots)):
            raise StationError("That is no station.")
        if rows[0][0] != PartId.BRIDGE:
            raise StationError("The control bridge stays where it is.")
        left = {k: int(rows[s][i]) for k, (s, i) in enumerate(SITES) if rows[s][i]}
        if any(p not in STATION_PARTS for p in left.values()):
            raise StationError("A station cannot fit that.")
        if len(left) > self.slots:
            raise StationError(f"{len(left)} modules, but {self.slots} slots are open.")
        if not any(p in GENERATORS for p in left.values()):
            raise StationError("A station needs a generator.")
        was = self.places()
        now = {j: k for j, k in enumerate(was) if left.get(k) == self.modules[j][0]}
        for k in now.values():
            del left[k]
        for j, m in enumerate(self.modules):
            if j not in now and (k := next((k for k, p in left.items() if p == m[0]), None)) is not None:
                now[j] = k
                del left[k]
        gone = [j for j in range(len(self.modules)) if j not in now]
        mods = [[self.modules[j][0], self.modules[j][1], self.module_alloy(j), now[j]] for j in sorted(now)]
        mods += [[p, {}, Alloy.STEEL, k] for k, p in left.items()]
        lost = {self.fab_index(j) for j in gone if self.modules[j][0] == PartId.FABRICATOR}
        fabs = [f for i, f in enumerate(self.fabs) if i not in lost]
        fabs += [FB.blank() for p in left.values() if p == PartId.FABRICATOR]
        price = [module_price(p) for p in left.values()]
        return Plan(mods, fabs, list(left.values()), [self.modules[j][0] for j in gone],
                    sum(c for c, _ in price) - sum(self.refund(j) for j in gone), sum(n for _, n in price),
                    bool(left or gone) or any(was[j] != k for j, k in now.items()))

    def build(self, plan: Plan) -> None:
        self._charge(plan.cr, plan.steel)
        self.modules, self.fabs = plan.modules, plan.fabs

    def fab_index(self, k: int) -> int:
        """Which of `fabs` module k is."""
        return sum(1 for m in self.modules[:k] if m[0] == PartId.FABRICATOR)

    def upgrade(self, k: int, stat: int, by=None) -> str:
        """`by`: the pilot (PlayerState) ordering it: what they have
        unlocked counts (advanced.py)."""
        part, levels, *_ = self._module(k)
        if stat not in upgrades_of(part):
            raise StationError("That does not upgrade.")
        lvl = levels.get(stat, 0) + 1
        if lvl > AD.top(by, part, stat, base=True):
            raise StationError("Already at the top level.")
        cr = AD.upgrade_price(by, part, stat, lvl)
        self._charge(cr, 0)
        levels[stat] = lvl
        return f"Level {lvl}: {cr:,} cr."

    def downgrade(self, k: int, stat: int) -> str:
        part, levels, *_ = self._module(k)
        lvl = levels.get(stat, 0)
        if lvl <= 0:
            raise StationError("Not upgraded.")
        back = int(upgrade_cost(PARTS[part].cost, lvl) * DOWNGRADE_REFUND)
        if lvl == 1:
            del levels[stat]
        else:
            levels[stat] = lvl - 1
        self.credits += back
        return f"Down to level {lvl - 1}: {back:,} cr back."

    def rebuild_module(self, k: int, alloy: int, cargo: dict) -> str:
        """Rebuild module k in a better alloy; plates come from `cargo` (pilot's hold)."""
        if self.faction:
            raise StationError("Only player starbases can be rebuilt in a better alloy.")
        part, *_ = self._module(k)
        have = self.module_alloy(k)
        if alloy not in ALLOYS:
            raise StationError("Unknown alloy.")
        if alloy <= have:
            raise StationError(f"Already {ALLOYS[have].name.lower()} or better.")
        item = ALLOYS[alloy].item
        n = build_plates(part)
        if cargo.get(item, 0) < n:
            raise StationError(f"Needs {n} {ALLOYS[alloy].name.lower()} plates in the hold.")
        cargo[item] -= n
        if not cargo[item]:
            del cargo[item]
        self.settle()
        self.modules[k][2] = alloy
        return f"Rebuilt in {ALLOYS[alloy].name.lower()}: {n} plates."

    def rebuild_frame(self, alloy: int, cargo: dict) -> str:
        """Rebuild the frame structure in a better alloy; plates come from `cargo`."""
        if self.faction:
            raise StationError("Only player starbases can be rebuilt in a better alloy.")
        if alloy not in ALLOYS:
            raise StationError("Unknown alloy.")
        if alloy <= self.frame_alloy:
            raise StationError(f"Already {ALLOYS[self.frame_alloy].name.lower()} or better.")
        item = ALLOYS[alloy].item
        n = FRAME_REBUILD_PLATES
        if cargo.get(item, 0) < n:
            raise StationError(f"Needs {n} {ALLOYS[alloy].name.lower()} plates in the hold.")
        cargo[item] -= n
        if not cargo[item]:
            del cargo[item]
        self.frame_alloy = alloy
        return f"Frame rebuilt in {ALLOYS[alloy].name.lower()}: {n} plates."

    def rebuild_bridge(self, alloy: int, cargo: dict) -> str:
        """Rebuild the control bridge in a better alloy; plates come from `cargo`."""
        if self.faction:
            raise StationError("Only player starbases can be rebuilt in a better alloy.")
        if alloy not in ALLOYS:
            raise StationError("Unknown alloy.")
        if alloy <= self.bridge_alloy:
            raise StationError(f"Already {ALLOYS[self.bridge_alloy].name.lower()} or better.")
        item = ALLOYS[alloy].item
        n = build_plates(PartId.BRIDGE)
        if cargo.get(item, 0) < n:
            raise StationError(f"Needs {n} {ALLOYS[alloy].name.lower()} plates in the hold.")
        cargo[item] -= n
        if not cargo[item]:
            del cargo[item]
        self.bridge_alloy = alloy
        return f"Bridge rebuilt in {ALLOYS[alloy].name.lower()}: {n} plates."

    def add_member(self, name: str) -> str:
        name = name.strip()
        if not name or len(name) > CALLSIGN_MAX:
            raise StationError("Callsign: 1-16 characters.")
        if self.friend(name):
            raise StationError(f"{name} is already aboard.")
        if len(self.members) >= MAX_MEMBERS:
            raise StationError(f"At most {MAX_MEMBERS} members.")
        self.members.append(name)
        return f"{name} may dock here now."

    def remove_member(self, k: int) -> str:
        if not 0 <= k < len(self.members):
            raise StationError("No such member.")
        name = self.members.pop(k)
        return f"{name} removed."

    def rename(self, name: str) -> str:
        name = name.strip()
        if not name or len(name) > NAME_MAX:
            raise StationError("Name: 1-12 characters.")
        if not all(0x20 <= ord(c) <= 0x7E for c in name):
            raise StationError("Name: printable characters only.")
        self.name = name
        return f"Renamed {name}."

    # ---- the stock
    def set_budget(self, cr: int, now: float) -> str:
        cr = max(0, min(SUPPLY_MAX, int(cr)))
        self.budget = cr
        if not cr:
            return "Daily supply stopped."
        if not self.restock_at:
            self.restock_at = now          # the first run straight away
        return f"Daily supply: {cr:,} cr a day."

    def price_for(self, name: str, item: int) -> int:
        """cr a unit of stock costs `name` (the owner: nothing)."""
        if self.owned_by(name):
            return 0
        full = ITEMS[item].price
        cost, off = self.cost_of(item), GIVER_OFF * self.share(name)
        up = lambda cr: math.ceil(round(cr, 6))
        # who gave nothing never pays less than it cost; that floor sinks with what one gave
        top = max(full * MEMBER_TOP // 100, up(cost * (100 - off) / 100))
        return max(1, math.ceil(full * SELL_RATE), min(top, up(cost * (100 + MARKUP - off) / 100)))

    def cost_of(self, item: int) -> float:
        """cr one of these in stock cost the station. What was put in or made here
        (or came before this was kept) counts as what a Waypoint pays for it."""
        return self.paid.get(item, ITEMS[item].price * SELL_RATE)

    def put(self, item: int, n: int, each: float | None = None) -> None:
        """`n` more in stock, which cost it `each` (None: put in, or made here)."""
        if n <= 0:
            return
        had = self.stock.get(item, 0)
        worth = ITEMS[item].price * SELL_RATE if each is None else each
        self.paid[item] = (had * self.cost_of(item) + n * worth) / (had + n)
        self.stock[item] = had + n

    def order(self, item: int) -> tuple[int, int]:
        """(HOLD, BUY or SELL; how many a BUY keeps in stock, 0: no limit)."""
        return self.orders.get(item, (BUY if item in SUPPLY_ITEMS else HOLD, 0))

    def next_order(self, item: int, now: float) -> str:
        """Buy, hold, sell, and round again (only rounds are bought)."""
        what, keep = self.order(item)
        what = {BUY: HOLD, HOLD: SELL, SELL: BUY if item in SUPPLY_ITEMS else HOLD}[what]
        self.orders[item] = (what, keep)
        if what == SELL and not self.budget and self.restock_at <= now:
            self.restock_at = now + SUPPLY_DAY_S         # (not at once: time to change one's mind)
        return f"{ITEMS[item].name}: {ORDER_NAMES[what].lower()}."

    def set_keep(self, item: int, step: int) -> str:
        what, keep = self.order(item)
        if what != BUY:
            return "!Only for what it buys: [enter] first."
        self.orders[item] = (what, max(0, min(KEEP_MOST, keep + step)))
        return ""

    def selling(self) -> list[int]:
        return sorted(it for it, (what, _) in self.orders.items() if what == SELL)

    def wants(self) -> dict[int, int]:
        """What a supply run may buy: round -> how many more at most."""
        out = {}
        for it in SUPPLY_ITEMS:
            what, keep = self.order(it)
            n = keep - self.stock.get(it, 0) if keep else 1 << 24
            if what == BUY and n > 0:
                out[it] = n
        return out

    def sell_off(self) -> tuple[int, int]:
        """The supply run sells what is on the sell list, for BUYBACK of what it
        cost (never of the list price: a discount would make money of it).
        Returns (how many, cr into the pool)."""
        n = cr = 0
        for it in self.selling():
            k = self.stock.pop(it, 0)
            n += k
            cr += int(k * self.cost_of(it) * BUYBACK)
        self.credits += cr
        return n, cr

    def restock(self, capacity_kg: int, now: float, deals: int = 0) -> tuple[dict[int, int], int]:
        """The supply run: up to the budget from the pool, split evenly over
        what it wants at the owner's price (supply_price; what is left over buys one more of
        each in turn while it can), into the stock up to capacity_kg.
        Returns (bought, cr spent); the next run is a day on."""
        self.restock_at = now + SUPPLY_DAY_S
        spend = min(self.budget, self.credits)
        room = capacity_kg - self.kept_kg()
        bought: dict[int, int] = {}
        wants = self.wants()
        if spend <= 0 or room <= 0 or not wants:
            return bought, 0
        left = spend
        cost = {it: supply_price(it, deals) for it in wants}
        share = spend // len(wants)
        for it in wants:
            n = min(share // cost[it], room // ITEMS[it].mass_kg, wants[it])
            if n > 0:
                bought[it] = n
                left -= n * cost[it]
                room -= n * ITEMS[it].mass_kg
        more = True
        while more:
            more = False
            for it in wants:
                if cost[it] <= left and ITEMS[it].mass_kg <= room and bought.get(it, 0) < wants[it]:
                    bought[it] = bought.get(it, 0) + 1
                    left -= cost[it]
                    room -= ITEMS[it].mass_kg
                    more = True
        self.credits -= spend - left
        for it, n in bought.items():
            self.put(it, n, cost[it])
        return bought, spend - left

    def _module(self, k: int) -> list:
        if not 0 <= k < len(self.modules):
            raise StationError("No such module.")
        return self.modules[k]

    def afford(self, cr: int, steel: int) -> None:
        """StationError if the pool or the inventory has too little."""
        if self.credits < cr:
            raise StationError(f"The pool needs {cr - self.credits:,} more cr.")
        if self.steel < steel:
            raise StationError(f"The inventory needs {steel - self.steel} more steel.")

    def _charge(self, cr: int, steel: int) -> None:
        self.afford(cr, steel)
        self.credits -= cr
        self.steel -= steel

    # ---- file
    def to_json(self) -> dict:
        return {"id": self.id, "name": self.name, "owner": self.owner, "sector": [self.sx, self.sy],
                "pos": [round(x, 1) for x in self.pos], "credits": self.credits,
                "built": self.built, "done_at": self.done_at, "steel": self.steel,
                "slots": self.slots, "founded": self.founded,
                "modules": [[m[0], {str(k): v for k, v in m[1].items()},
                             self.module_alloy(k), place]
                            for k, (m, place) in enumerate(zip(self.modules, self.places()))],
                "members": list(self.members), "hull": self.hull, "budget": self.budget,
                "restock_at": self.restock_at,
                "stock": {str(k): v for k, v in self.stock.items() if v > 0},
                **({"paid": p} if (p := {str(int(k)): round(v, 2) for k, v in self.paid.items()
                                         if self.stock.get(k, 0) > 0}) else {}),
                **({"orders": {str(int(k)): list(v) for k, v in self.orders.items()}} if self.orders else {}),
                **({"gave": dict(self.gave)} if self.gave else {}),
                **({"ref": self.ref, "rel": [round(x, 1) for x in self.rel]} if self.ref >= 0 else {}),
                **({"fabs": [FB.to_json({x: v for x, v in f.items() if x != "why"}) for f in self.fabs]}
                   if self.fabs else {}),
                **({"moved": self.moved} if self.moved else {}),
                **({"moving": True} if self.moving else {}),
                **({"kit": self.kit} if self.kit is not None and not self.modules else {}),
                **({"faction": self.faction} if self.faction else {}),
                **({"frame_alloy": self.frame_alloy} if self.frame_alloy else {}),
                **({"bridge_alloy": self.bridge_alloy} if self.bridge_alloy else {})}

    @classmethod
    def from_json(cls, d: dict) -> "Station":
        def whole(v, lo=0, hi=1 << 40) -> int:
            if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
                raise ValueError(f"bad number {v!r}")
            return v
        sx, sy = d["sector"]
        pos = tuple(float(x) for x in d["pos"])
        if len(pos) != 3:
            raise ValueError("bad pos")
        mods, back = [], 0
        for entry in d.get("modules") or ():
            if not isinstance(entry, list) or len(entry) < 2:
                continue
            p, lv = entry[0], entry[1]
            p = whole(p)
            if p not in STATION_PARTS or not isinstance(lv, dict):
                continue
            levels = {}
            for k, v in lv.items():
                stat = int(k)
                if stat in upgrades_of(p) and isinstance(v, int) \
                        and 1 <= v <= level_limit(PARTS[p].tech, stat, base=True):
                    levels[stat] = v
            if PARTS[p].tech.branch_of(StatId.MAGAZINE) and (lvl := levels.get(StatId.MAGAZINE, 0)):
                most = top_level(PARTS[p].tech, StatId.MAGAZINE, True, ADVANCED_RANKS)
                if lvl > most:                  # (a tube from before its magazine had a limit)
                    back += AD.over(p, StatId.MAGAZINE, lvl, most)
                    levels[StatId.MAGAZINE] = most
            raw_alloy = entry[2] if len(entry) > 2 else 0
            alloy = int(raw_alloy) if isinstance(raw_alloy, int) and not isinstance(raw_alloy, bool) \
                and raw_alloy in ALLOYS else Alloy.STEEL
            place = entry[3] if len(entry) > 3 else -1
            ok = isinstance(place, int) and not isinstance(place, bool) and 0 <= place < len(SITES)
            mods.append([p, levels, alloy, *([place] if ok else [])])
        members = [m for m in d.get("members") or () if isinstance(m, str)
                   and 0 < len(m) <= CALLSIGN_MAX][:MAX_MEMBERS]
        name, owner = str(d["name"])[:NAME_MAX], str(d["owner"])[:CALLSIGN_MAX]
        slots = min(STATION_MAX_SLOTS + ADVANCED_SLOTS, max(STATION_SLOTS, whole(d.get("slots", STATION_SLOTS))))
        hull = d.get("hull") if isinstance(d.get("hull"), dict) else None
        stock = {}
        raw = d.get("stock")
        for k, v in (raw.items() if isinstance(raw, dict) else ()):
            try:
                it = int(k)
            except ValueError:
                continue
            if it in ITEMS and isinstance(v, int) and not isinstance(v, bool) and 0 < v < 1 << 24:
                stock[it] = v
        paid = {}
        raw = d.get("paid")
        for k, v in (raw.items() if isinstance(raw, dict) else ()):
            if k.isdigit() and int(k) in stock and isinstance(v, (int, float)) and not isinstance(v, bool) \
                    and 0 <= v <= ITEMS[int(k)].price:
                paid[int(k)] = float(v)
        orders = {}
        raw = d.get("orders")
        for k, v in (raw.items() if isinstance(raw, dict) else ()):
            if k.isdigit() and int(k) in ITEMS and isinstance(v, list) and len(v) == 2 \
                    and all(isinstance(x, int) and not isinstance(x, bool) for x in v) \
                    and v[0] in (HOLD, BUY, SELL) and 0 <= v[1] <= KEEP_MOST \
                    and (v[0] != BUY or int(k) in SUPPLY_ITEMS):
                orders[int(k)] = (v[0], v[1])
        raw = d.get("gave")
        gave = {k.lower(): v for k, v in (raw.items() if isinstance(raw, dict) else ())
                if 0 < len(k) <= CALLSIGN_MAX and isinstance(v, int) and not isinstance(v, bool) and v > 0}
        ref, rel = d.get("ref", -1), d.get("rel")
        if not (isinstance(ref, int) and not isinstance(ref, bool) and isinstance(rel, list) and len(rel) == 3
                and all(isinstance(x, (int, float)) and math.isfinite(x) for x in rel)):
            ref, rel = -1, (0.0, 0.0, 0.0)
        kit = d.get("kit")
        kit = [p for p in kit if p in STATION_PARTS][:slots - 1] if isinstance(kit, list) else None
        raw = d.get("fabs")
        raw = raw if isinstance(raw, list) else []
        n = sum(1 for m in mods[:slots] if m[0] == PartId.FABRICATOR)
        fabs = [FB.clean(raw[i] if i < len(raw) else None) for i in range(n)]
        def _alloy(key) -> int:
            v = d.get(key)
            return int(v) if isinstance(v, int) and not isinstance(v, bool) and v in ALLOYS and v > 0 else 0
        st = cls(whole(d["id"], 1), name, owner, whole(sx, 0, 255), whole(sy, 0, 255), pos,
                   whole(d.get("credits", 0)) + back, min(STATION_STEEL, whole(d.get("built", 0))),
                   float(d.get("done_at", 0.0)), whole(d.get("steel", 0)), slots,
                   mods[:slots], members, hull, float(d.get("founded", 0.0)),
                   min(SUPPLY_MAX, whole(d.get("budget", 0))), float(d.get("restock_at", 0.0)),
                   stock, kit, ref, tuple(float(x) for x in rel), fabs, d.get("moving") is True,
                   float(d.get("moved", 0.0)), str(d.get("faction", "")),
                   frame_alloy=_alloy("frame_alloy"), bridge_alloy=_alloy("bridge_alloy"),
                   paid=paid, orders=orders, gave=gave)
        st.settle()
        return st


def upgrades_of(part: int) -> tuple[int, ...]:
    """The stats of a station's module that upgrade."""
    return () if part == PartId.FUSION_DRIVE else PARTS[part].tech.base_upgrades


def stock_kg(stock: dict[int, int]) -> int:
    return sum(ITEMS[i].mass_kg * n for i, n in stock.items() if i in ITEMS)


def supply_price(item: int, deals: int) -> int:
    """cr a round costs a supply run whose owner has `deals` (StationBook.deals)."""
    return max(1, round(ITEMS[item].price * (1.0 - SUPPLY_OFF * deals)))


def module_price(part: int) -> tuple[int, int]:
    """(cr, steel plates) to fit one `part` on a station."""
    return PARTS[part].cost, max(1, round(build_plates(part) * MODULE_STEEL_SHARE))


class StationBook:
    """Every player station, by id; saved to `path` (None: memory only)."""

    def __init__(self, path: str | os.PathLike | None = None, clock=time.time) -> None:
        self.path = Path(path) if path else None
        self.clock = clock
        self.stations: dict[int, Station] = {}
        self.next_id = 1
        self.dirty = False
        self.notices: dict[str, list[str]] = {}   # callsign (lower) -> news for when they launch
        self.deals: dict[str, int] = {}           # callsign (lower) -> diplomacy points put into cheaper supply runs
        self.advanced: set[str] = set()           # callsigns (lower) with Advanced starbases
        self.on_notice = None                     # (callsign, text, key) of each: the PDA has it too
        if self.path and self.path.is_file():
            try:
                raw = json.loads(self.path.read_text())
                notes = raw.get("notices")
                for k, v in (notes.items() if isinstance(notes, dict) else ()):
                    if isinstance(k, str) and isinstance(v, list):
                        kept = [x[:120] for x in v if isinstance(x, str)][-MAX_NOTICES:]
                        if kept:
                            self.notices[k.lower()[:CALLSIGN_MAX]] = kept
                deals = raw.get("deals")
                for k, v in (deals.items() if isinstance(deals, dict) else ()):
                    if isinstance(v, int) and not isinstance(v, bool) and v > 0:
                        self.deals[k.lower()[:CALLSIGN_MAX]] = min(SUPPLY_DEALS, v)
                adv = raw.get("advanced")
                self.advanced = {k.lower()[:CALLSIGN_MAX] for k in (adv if isinstance(adv, list) else ()) if isinstance(k, str) and k}
                for d in raw.get("stations", ()):
                    try:
                        st = Station.from_json(d)
                    except (KeyError, TypeError, ValueError) as e:
                        log.warning("%s: a station record was skipped: %s", self.path, e)
                        continue
                    self.stations[st.id] = st
                self.next_id = max([int(raw.get("next", 1))] + [k + 1 for k in self.stations])
            except (OSError, ValueError, AttributeError) as e:
                log.warning("could not read %s: %s (no stations)", self.path, e)

    def now(self) -> float:
        return self.clock()

    def owned(self, name: str) -> list[Station]:
        """All a pilot's stations, building sites too, oldest first."""
        return sorted((s for s in self.stations.values() if s.owned_by(name)), key=lambda s: s.id)

    def has_member(self, owner: str, name: str) -> bool:
        """Has `owner` made `name` a member of a station of theirs?"""
        return any(s.member(name) for s in self.owned(owner))

    def unfinished(self, name: str) -> list[Station]:
        """Those of them being built or moved."""
        now = self.now()
        return [s for s in self.owned(name) if not s.complete(now)]

    def deals_of(self, name: str) -> int:
        return self.deals.get(name.lower(), 0)

    def is_advanced(self, st: Station) -> bool:
        return not st.faction and st.owner.lower() in self.advanced

    def most_slots(self, st: Station) -> int:
        return STATION_MAX_SLOTS + (ADVANCED_SLOTS if self.is_advanced(st) else 0)

    def powers(self, st: Station) -> tuple[float, float]:
        """(x its weapons' damage, x its shields and armor plates) of a ship's."""
        return (ADVANCED_POWER, ADVANCED_POWER) if self.is_advanced(st) else (STATION_MIGHT, STATION_WARD)

    def finished_of(self, name: str) -> int:
        """How many finished stations `name` owns."""
        now = self.now()
        return sum(1 for s in self.stations.values() if s.owned_by(name) and s.complete(now))

    def in_sector(self, sx: int, sy: int) -> list[Station]:
        return sorted((s for s in self.stations.values() if (s.sx, s.sy) == (sx, sy)),
                      key=lambda s: s.id)

    def charted(self, sx: int, sy: int) -> list[Station]:
        """The finished ones in a sector, in chart order (SECTOR after the bodies)."""
        now = self.now()
        return [s for s in self.in_sector(sx, sy) if s.complete(now)]

    def charted_all(self) -> list[Station]:
        now = self.now()
        return [s for s in self.stations.values() if s.complete(now)]

    def found(self, name: str, owner: str, sx: int, sy: int, pos) -> Station:
        st = Station(self.next_id, name[:NAME_MAX], owner, sx, sy, tuple(pos),
                     founded=self.now())
        self.next_id += 1
        self.stations[st.id] = st
        self.dirty = True
        return st

    def deliver(self, st: Station, plates: int) -> int:
        """Steel toward finishing it: how many it took. The last plate
        starts the STATION_BUILD_S clock."""
        n = max(0, min(plates, st.steel_wanted()))
        st.built += n
        if n and st.built >= STATION_STEEL and not st.done_at:
            st.done_at = self.now() + STATION_BUILD_S
        self.dirty = True
        return n

    def notify(self, name: str, text: str, key: str = "") -> None:
        """News for a pilot who is away (shown when they next launch). A
        notice starting with `key` replaces the last one that did (so a
        long siege is one line, not dozens)."""
        lst = self.notices.setdefault(name.lower(), [])
        if key and lst and lst[-1].startswith(key):
            lst[-1] = text
        else:
            lst.append(text)
        del lst[:-MAX_NOTICES]
        self.dirty = True
        if self.on_notice is not None:
            self.on_notice(name, text, key)

    def rename(self, old: str, new: str) -> None:
        """A pilot has a new callsign (GameServer.rename)."""
        low = old.lower()
        for st in self.stations.values():
            if st.owned_by(old):
                st.owner = new
            st.members = [new if m.lower() == low else m for m in st.members]
            given = st.gave.pop(low, 0)
            st.gave.pop(new.lower(), None)           # (whoever had it before)
            if given:
                st.gave[new.lower()] = given
        news = self.notices.pop(low, None)
        self.notices.pop(new.lower(), None)          # (for whoever had it before)
        if news:
            self.notices[new.lower()] = news
        deals = self.deals.pop(low, 0)
        self.deals.pop(new.lower(), None)
        if deals:
            self.deals[new.lower()] = deals
        had = low in self.advanced
        self.advanced -= {low, new.lower()}
        if had:
            self.advanced.add(new.lower())
        self.dirty = True

    def take_notices(self, name: str) -> list[str]:
        lst = self.notices.pop(name.lower(), [])
        if lst:
            self.dirty = True
        return lst

    def remove(self, sid: int) -> Station | None:
        self.dirty = True
        return self.stations.pop(sid, None)

    def save(self, force: bool = False) -> None:
        if self.path is None or not (self.dirty or force):
            return
        self.dirty = False
        body = json.dumps({"v": 1, "next": self.next_id,
                           "stations": [s.to_json() for s in self.stations.values()],
                           "notices": self.notices, "deals": self.deals,
                           "advanced": sorted(self.advanced)})
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".stations.")
            with os.fdopen(fd, "w") as f:
                f.write(body)
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("could not save %s: %s", self.path, e)
            self.dirty = True


# ---- starlight
def starlight(sim, sx: int, sy: int, pos) -> float:
    """Heat a second from the stars on a station at `pos` (Sim._starlight)."""
    from . import physics as PH
    from . import vec as V
    from .sim import HEAT_FLUX_K
    info, where = sim.galaxy.sector(sx, sy), sim.where(sx, sy)
    return sum(HEAT_FLUX_K * PH.exposure(PH.flux(info.bodies[i].lum, max(1.0, V.dist(pos, where[i])))) ** 2
               for i in info.hot)


def cooled(heat: float, cooling: float) -> bool:
    """Can radiators of `cooling` heat a second in all carry this starlight? (What
    falls on one side; the hull sheds some of it by itself.)"""
    from .combat import HEAT_BASE_DISSIPATION
    return heat * HEAT_MARGIN <= cooling + HEAT_BASE_DISSIPATION


def hold_per_drive() -> float:
    """m/s^2 of pull a fusion drive holds the station's own mass against."""
    return PARTS[PartId.FUSION_DRIVE].tech.thrust / (FRAMES[FrameId.STARBASE].mass * 1000.0)


def rocks(sim, sx: int, sy: int, pos) -> str:
    """The asteroid field whose core `pos` is in: "rock", "dust" (a cloud) or ""."""
    from . import vec as V
    info, where = sim.galaxy.sector(sx, sy), sim.where(sx, sy)
    for i in info.fields:
        if V.dist(pos, where[i]) < sim.field_core(info, i):
            return "dust" if "cloud" in info.bodies[i].name.lower() else "rock"
    return ""


@dataclass
class _Probe:
    """Something at rest at a place (Sim.gravity)."""
    sx: int
    sy: int
    pos: tuple
    ref: int = -2


def site_needs(sim, sx: int, sy: int, pos) -> dict[int, int]:
    """What a station at `pos` must have fitted, for good: part -> how many."""
    from . import vec as V
    from .galaxy import MAGNETAR, SINGULAR, VOID
    from .magnetar import SURGE_BANKS
    from .singularity import BURST_RADIATORS
    needs = {}
    heat, each = starlight(sim, sx, sy, pos), PARTS[PartId.RADIATOR].tech.cooling
    needs[PartId.RADIATOR] = next(n for n in range(100) if cooled(heat, n * each) or n == 99)
    if sim.galaxy.sector(sx, sy).env == SINGULAR:
        needs[PartId.RADIATOR] = max(BURST_RADIATORS, needs[PartId.RADIATOR])
    g = V.length(sim.gravity(_Probe(sx, sy, tuple(pos)))[0])
    needs[PartId.FUSION_DRIVE] = max(0, math.ceil((g - STATION_G_MAX) / hold_per_drive() - 1e-9))
    needs[PartId.ARMOR] = ROCK_PLATES.get(rocks(sim, sx, sy, pos), 0)
    needs[PartId.SENSOR] = VOID_SENSORS if sim.galaxy.sector(sx, sy).env == VOID else 0
    needs[PartId.CAPACITOR] = SURGE_BANKS if sim.galaxy.sector(sx, sy).env == MAGNETAR else 0
    return {p: n for p, n in needs.items() if n}


def too_harsh(needs: dict[int, int]) -> str:
    """Why nothing can stand where that is needed ('' if it can)."""
    if sum(needs.values()) <= MAX_KIT:
        return ""
    return {PartId.RADIATOR: "Too hot here for any station.",
            PartId.FUSION_DRIVE: "Gravity too strong to hold station."}.get(
        max(needs, key=needs.get), "Too harsh here for any station.")


def founding_cost(needs: dict[int, int], owned: int = 0) -> int:
    """cr to found a station with that, for a pilot who has `owned` already: modules, slots past the first ones, and the
    steel of both."""
    n = sum(needs.values())
    cr, steel = 0, 0
    for part, k in needs.items():
        c, s = module_price(part)
        cr, steel = cr + k * c, steel + k * s
    for k in range(1, max(0, n + 1 - STATION_SLOTS) + 1):
        cr, steel = cr + SLOT_COST * k, steel + SLOT_STEEL * k
    return STATION_COST + STATION_COST_MORE * owned + cr + steel * ITEMS[ItemId.STEEL].price


def kit_text(needs: dict[int, int]) -> str:
    """"2 radiators, 3 drives"."""
    names = {PartId.RADIATOR: "radiator", PartId.FUSION_DRIVE: "drive", PartId.ARMOR: "plate",
             PartId.SENSOR: "sensor"}
    return ", ".join(f"{n} {names[p]}{'s' if n > 1 else ''}" for p, n in needs.items())


def fit_kit(st: Station, needs: dict[int, int]) -> None:
    """The site comes with that (and slots for it), fitted when it is finished."""
    st.kit = [int(p) for p, n in needs.items() for _ in range(n)][:STATION_MAX_SLOTS - 1]
    st.slots = max(st.slots, len(st.kit) + 1)


def stands(sim, st: Station, plan: Plan) -> None:
    """StationError if the place it stands in calls for a module the plan takes off."""
    if st.faction:
        return
    want = site_needs(sim, st.sx, st.sy, st.pos)
    for part in set(plan.gone):
        if part == PartId.RADIATOR:
            heat = starlight(sim, st.sx, st.sy, st.pos)
            short = heat > 0 and not cooled(heat, cooling(plan.modules))
        else:
            short = sum(1 for m in plan.modules if m[0] == part) < want.get(part, 0)
        if short:
            raise StationError(f"It could not stand here with fewer: {PARTS[part].name.lower()}.")


def cooling(mods) -> float:
    return sum(PARTS[m[0]].tech.upgraded(m[1]).cooling for m in mods if m[0] == PartId.RADIATOR)


def needs(sim, st: Station, k: int, stat: int | None = None) -> bool:
    """Does the place it stands in call for module k (or for its last level of `stat`)?"""
    if not 0 <= k < len(st.modules) or st.faction:
        return False
    part, levels = st.modules[k][0], st.modules[k][1]
    if part == PartId.RADIATOR:
        less = [] if stat is None else [[part, {**levels, stat: max(0, levels.get(stat, 0) - 1)}]]
        heat = starlight(sim, st.sx, st.sy, st.pos)
        return heat > 0 and not cooled(heat, cooling(st.modules[:k] + less + st.modules[k + 1:]))
    if stat is not None:
        return False
    return sum(1 for m in st.modules if m[0] == part) <= site_needs(sim, st.sx, st.sy, st.pos).get(part, 0)


# ---- in the sim (a station is a Ship of kind STARBASE; these take the Sim) ----------


def spawn(sim, st: Station):
    """Put the station in space as a ship (at its saved place and damage)."""
    from .protocol import ContactKind
    where = sim.where(st.sx, st.sy)
    if 0 <= st.ref < len(where):         # its planet has moved on since it was saved: so has it
        st.pos = tuple(a + b for a, b in zip(where[st.ref], st.rel))
    sid = sim._alloc_id()
    ship = sim._make_ship(sid, ContactKind.STARBASE, st.name, st.sx, st.sy, st.pos, st.design())
    st.ship = sid
    if st.faction:
        fortify(st, ship)
    else:
        ship.might, ship.ward = sim.book.powers(st)
        plate(ship.hull, ship.ward)
        _frame_plate(ship.hull, ALLOYS[st.frame_alloy].strength)
    restore_hull(ship.hull, st.hull)
    ship.capacitor = ship.hull.stats.capacitor
    ship.shield = sim.shield_max(ship)
    ship.awake = True
    sim.ships[sid] = ship
    sim.station_ships[sid] = st
    return ship


def plate(hull, k: float) -> None:
    """A pilot's station: its armor plates are worth `k` of a ship's
    (a hull as new: call it before the damage is put back)."""
    for x in hull.sections:
        more = (x.max_armor - hull.frame.base_armor) * (k - 1.0)
        x.max_armor, x.armor = x.max_armor + more, x.armor + more


def _frame_plate(hull, k: float) -> None:
    """Frame alloy: scale each section's structure and the keel by `k`, and
    the base-armor portion of each section's armor (call after plate(), before
    damage is restored)."""
    if k <= 1.0:
        return
    base = hull.frame.base_armor
    for x in hull.sections:
        x.max_structure *= k
        x.structure *= k
        extra = base * (k - 1.0)
        x.max_armor += extra
        x.armor += extra
    hull.max_keel *= k
    hull.keel *= k


def fortify(st: Station, ship) -> None:
    """A Time-shifter base: harder than a pilot's station, and it turns back time."""
    from . import endgame as EG
    from .galaxy import FINAL_RING, ring_of
    own = ring_of(st.sx, st.sy) == FINAL_RING
    ship.hull.scale(EG.BASE_LEVEL if own else EG.TAKEN_LEVEL)
    ship.might = EG.BASE_MIGHT if own else EG.TAKEN_MIGHT
    ship.clan, ship.rewinds = EG.SHIFTER, True


def hull_state(h) -> dict:
    return {"sections": [[round(x.structure / max(1e-9, x.max_structure), 4),
                          round(x.armor / max(1e-9, x.max_armor), 4) if x.max_armor else 1.0]
                         for x in h.sections],
            "keel": round(h.keel / max(1e-9, h.max_keel), 4),
            "hp": [round(m.hp / max(1e-9, m.max_hp), 4) for m in h.modules]}


def restore_hull(h, saved: dict | None) -> None:
    """Damage as saved (shares of each maximum; anything odd is ignored)."""
    if not isinstance(saved, dict):
        return
    def share(v) -> float | None:
        return min(1.0, max(0.0, float(v))) if isinstance(v, (int, float)) \
            and not isinstance(v, bool) else None
    secs = saved.get("sections")
    if isinstance(secs, list) and len(secs) == len(h.sections):
        for x, v in zip(h.sections, secs):
            if isinstance(v, list) and len(v) == 2:
                a, b = share(v[0]), share(v[1])
                if a is not None:
                    x.structure = x.max_structure * max(0.05, a)
                if b is not None:
                    x.armor = x.max_armor * b
    k = share(saved.get("keel"))
    if k is not None:
        h.keel = h.max_keel * max(0.05, k)
    hp = saved.get("hp")
    if isinstance(hp, list):
        for m, v in zip(h.modules, hp):
            v = share(v)
            if v is not None:
                m.hp = m.max_hp * v


def refit(sim, st: Station) -> None:
    """Its modules changed: the ship again from the record, damage kept
    (each module that stays keeps its share; a new one comes whole)."""
    from .combat import Hull
    ship = sim.ships.get(st.ship)
    if ship is None:
        return
    if (test := sim.drills.at(st)) is not None:      # (first as it really is)
        sim.drills.stop(test.pid, f"{st.name} was changed: the test is off.")
    old = ship.hull
    keep = {}
    for m in old.modules:
        keep.setdefault(m.part, []).append(m.hp / max(1e-9, m.max_hp))
    d = st.design()
    h = Hull(d, old.rng)
    if not st.faction:
        ship.might, ship.ward = sim.book.powers(st)
        plate(h, ship.ward)
        _frame_plate(h, ALLOYS[st.frame_alloy].strength)
    for x, y in zip(h.sections, old.sections):
        x.structure = x.max_structure * (y.structure / max(1e-9, y.max_structure))
        x.armor = min(x.max_armor, y.armor)
        x.heat = y.heat
    h.keel = h.max_keel * (old.keel / max(1e-9, old.max_keel))
    for m in h.modules:
        left = keep.get(m.part)
        if left:
            m.hp = m.max_hp * left.pop(0)
    ship.design, ship.hull = d, h
    old_mags: dict[int, list] = {}
    for w in ship.weapons:
        old_mags.setdefault(w.part, []).append(w)
    sim._arm(ship)
    for w in ship.weapons:                       # launchers that stay are no fuller for it
        if w.part in LAUNCHERS and old_mags.get(w.part):
            was = old_mags[w.part].pop(0)
            w.munition, w.mag = was.munition, min(w.tech.mag, was.mag)
    ship.capacitor = min(ship.capacitor, h.stats.capacitor)
    ship.shield = min(ship.shield, sim.shield_max(ship))


def is_foe(sim, st: Station, pid: int) -> bool:
    t = st.foes.get(pid)
    return t is not None and sim.ticks - t <= STATION_FOE_S * TICK_RATE


def friend_of(sim, st: Station, pid: int) -> bool:
    p = sim.players.get(pid)
    return p is not None and st.friend(p.name)


def _when(sim) -> str:
    return time.strftime("%H:%M UTC", time.gmtime(sim.book.now()))


def tell_friends(sim, st: Station, text: str, away: str = "", key: str = "", alert: bool = True) -> None:
    """ALERT `text` (alert False: a line in the log, no banner) to its owner and members who are on; `away` (if given)
    is kept for those who are not, for when they next launch."""
    from .protocol import Channel, Msg
    for pid, p in sim.players.items():
        if st.friend(p.name):
            sim.send(pid, Msg(Channel.ALERT if alert else Channel.SYSTEM, text))
    if away:
        tell_away(sim, st, away, key)


def tell_away(sim, st: Station, text: str, key: str = "") -> None:
    """`text` for those of its owner and members who are not on."""
    on = {p.name.lower() for p in sim.players.values()}
    for name in [st.owner] + st.members:
        if name and name.lower() not in on:
            sim.book.notify(name, text, key)


def defended(sim, attacker: int, target: int) -> None:
    """A player hit `target`: if that is a foe of a station `attacker` is a
    friend of, they are its defender (a share of the spoils if it falls)."""
    if attacker not in sim.players or target not in sim.players:
        return
    for st in sim.station_ships.values():
        if target in st.foes and is_foe(sim, st, target) and friend_of(sim, st, attacker):
            st.defenders[attacker] = sim.ticks


def stock_capacity(sim, st: Station) -> int:
    """kg its inventory holds, steel too: STOCK_BASE_KG and its cargo-hold modules."""
    ship = sim.ships.get(st.ship)
    return STOCK_BASE_KG + (sim.hold_capacity(ship) if ship is not None else 0)


def give_stock(sim, st: Station, pid: int, give: dict[int, int]) -> str:
    """`pid` puts goods from their hold into the stock, as far as it has room."""
    s = sim.ships[pid]
    room, put, short = stock_capacity(sim, st) - st.kept_kg(), 0, False
    for it, n in sorted(give.items()):
        k = min(n, s.cargo.get(it, 0), max(0, room) // ITEMS[it].mass_kg)
        short = short or k < n
        if k <= 0:
            continue
        s.cargo[it] -= k
        if not s.cargo[it]:
            del s.cargo[it]
        st.put(it, k)
        room -= k * ITEMS[it].mass_kg
        put += k
    if not put:
        return "!The inventory is full."
    sim._cargo_changed(s)
    sim.book.dirty = True
    return f"!Put in {put}: the inventory is full." if short else f"Put {put} into the inventory."


def take_stock(sim, st: Station, pid: int, want: dict[int, int]) -> str:
    """`pid` takes rounds from the stock into their hold: free for the
    owner, Station.price_for members (into the pool). Limited by the stock,
    their hold and their credits."""
    from .ships import cargo_kg
    p = sim.players[pid]
    s = sim.ships.get(pid)
    if s is None or not st.friend(p.name):
        return "!Not yours to take."
    room = sim.hold_capacity(s) - cargo_kg(s.cargo)
    got, paid, short = 0, 0, False
    for it, n in sorted(want.items()):
        price = st.price_for(p.name, it)
        k = min(n, st.stock.get(it, 0), max(0, room) // ITEMS[it].mass_kg,
                p.credits // price if price else n)
        short = short or k < n
        if k <= 0:
            continue
        st.stock[it] -= k
        if not st.stock[it]:
            del st.stock[it]
        s.cargo[it] = s.cargo.get(it, 0) + k
        room -= k * ITEMS[it].mass_kg
        p.credits -= k * price
        st.credits += k * price
        got += k
        paid += k * price
    if paid:
        p.credits_dirty = True
    if got:
        sim._cargo_changed(s)
        sim.book.dirty = True
    if not got:
        return "!Nothing taken: no room or credits."
    what = f"Took {got} item{'s' if got != 1 else ''}"
    what += f": {paid:,} cr" if paid else ", free"
    return f"!{what} (not all)." if short else what + "."


def _warn(sim, st: Station, key: str, bad: bool, text: str, alert: bool = True) -> None:
    """Tell its friends once that something is wrong with it, until it is right again."""
    if sim.drills.at(st) is not None:
        return                                   # (only a test)
    if bad and key not in st.trouble:
        st.trouble.add(key)
        tell_friends(sim, st, f"{st.name} {text}", f"{st.name} {text} ({_when(sim)})", f"{st.name} {text[:12]}",
                     alert)
    elif not bad:
        st.trouble.discard(key)


def _sensors(ship) -> int:
    return len(ship.hull.working(PartId.SENSOR))


def _blind(sim, ship) -> bool:
    """In void space its guns aim by VOID_SENSORS arrays: with fewer, part of the
    time; with none, not at all."""
    from .galaxy import VOID
    if sim.galaxy.sector(ship.sx, ship.sy).env != VOID:
        return False
    return sim.ticks // TICK_RATE % VOID_SENSORS >= _sensors(ship)


def _place_feels(sim, st: Station, ship) -> None:
    """Once a second: what gravity, rocks and void space do to it."""
    from . import vec as V
    from .combat import Damage
    from .galaxy import VOID
    g = V.length(sim.gravity(ship)[0])
    if g > STATION_G_MAX:
        drives = 0.0 if ship.blackout else sum(m.efficiency for m in ship.hull.working(PartId.FUSION_DRIVE))
        lack = g - (STATION_G_MAX + drives * hold_per_drive()) * HOLD_SLACK
        _warn(sim, st, "pull", lack > 0, "is sinking! Its drives can't hold it.")
        if lack > 0 and (rep := ship.hull.strain(STRAIN_K * lack, modules=False)) is not None:
            if ship.hull.dead:
                ship.hull.cause = "torn down by gravity"
            sim._after_damage(ship, rep, None)
            if ship.id not in sim.ships:
                return
    kind = rocks(sim, ship.sx, ship.sy, ship.pos)
    if kind and sim.rng.random() < 1.0 / ROCK_EVERY[kind]:
        rep = ship.hull.apply(sim.rng.randrange(len(ship.hull.sections)),
                              Damage(kinetic=sim.rng.uniform(*ROCK_HITS[kind])))
        if ship.hull.dead:
            ship.hull.cause = "broken up by rocks"
        sim._after_damage(ship, rep, None)
        if ship.id not in sim.ships:
            return
    if sim.galaxy.sector(ship.sx, ship.sy).env == VOID:
        _warn(sim, st, "blind", _sensors(ship) < VOID_SENSORS,
              f"can't aim in the void: it needs {VOID_SENSORS} sensor arrays.")


def takes_flare(sim, st: Station, ship) -> bool:
    """A magnetar's flare, at a station: with banks enough it feels nothing."""
    from .magnetar import SURGE_BANKS
    if not st.opened or st.faction:
        return True
    ok = len(ship.hull.working(PartId.CAPACITOR)) >= SURGE_BANKS
    _warn(sim, st, "flare", not ok, f"is knocked out by flares: it needs {SURGE_BANKS} capacitor banks.")
    return ok


def takes_burst(sim, st: Station, ship) -> bool:
    """A gamma-ray burst, at a station: radiators enough carry the heat off."""
    from .singularity import BURST_RADIATORS
    if not st.opened or st.faction:
        return True
    ok = len(ship.hull.working(PartId.RADIATOR)) >= BURST_RADIATORS
    _warn(sim, st, "burst", not ok, f"is burned by gamma-ray bursts: it needs {BURST_RADIATORS} radiators.")
    return ok


def _reload(sim, st: Station, ship) -> None:
    """Cooldowns, and its launchers loading from the stock: the kind they have,
    or with none of that left another of its family (homing ones first)."""
    test = sim.drills.at(st)
    stock = ship.cargo = st.stock if test is None else test.stock     # (a test spends none)
    for w in ship.weapons:
        if w.part in LAUNCHERS and not w.mag and not stock.get(w.munition, 0):
            w.munition = next((m.item for m in sorted(MUNITIONS.values(), key=lambda m: not m.guided)
                               if m.family == w.tech.family and stock.get(m.item, 0)), w.munition)
    had = sum(stock.values())
    sim._reload(ship)
    if sum(stock.values()) != had:
        sim.book.dirty = sim.book.dirty or test is None
        ship.hull.volatile = False               # (the stock is in its armoured core, not a hold)


def step(sim, ship) -> None:
    """Power, repairs, and the turrets onto whoever attacked it lately."""
    st = sim.station_ships.get(ship.id)
    if st is None or sim.drills.paused(st):
        return
    if st.moving:                                # (in pieces: no power, no guns, no repairs)
        ship.target = 0
        return
    sim._step_power(ship)
    _reload(sim, st, ship)
    info = sim.galaxy.sector(ship.sx, ship.sy)
    if info.hot and st.opened and not st.faction:       # (a site is under its builders' shades)
        sim._starlight(ship, info)
        top = max(x.heat for x in ship.hull.sections)
        if top >= HOT_ALARM or top <= HOT_CALM:
            _warn(sim, st, "heat", top >= HOT_ALARM, "is overheating! It needs its radiators.")
    if st.opened and not st.faction and sim.every(TICK_RATE, ship.id):
        _place_feels(sim, st, ship)
        if ship.id not in sim.ships:
            return
    if not st.faction and st.opened and not _blind(sim, ship):
        PD.step(sim, ship)
    calm = sim.ticks - ship.last_hit >= STATION_CALM_S * TICK_RATE
    if calm:
        ship.hull.repair_step(STATION_REPAIR * sim.dt, sim.dt)
    hull = ship.hull.integrity
    if hull >= ALARM_RESET:
        st.alarm = 0
    elif st.alarm < len(ALARMS) and hull <= ALARMS[st.alarm] and sim.drills.at(st) is None:
        while st.alarm < len(ALARMS) and hull <= ALARMS[st.alarm]:
            st.alarm += 1
        pct = round(hull * 100)
        tell_friends(sim, st, f"{st.name}: hull {pct}%! Sector {st.sx},{st.sy}.",
                     f"{st.name} was attacked; hull down to {pct}% ({_when(sim)}).",
                     f"{st.name} was attacked")
    if st.faction:
        for p in sim.endgame.seen_from(ship):
            st.foes[p.id] = sim.ticks
    for pid in [k for k in st.foes if not is_foe(sim, st, k)]:
        del st.foes[pid]
    if not st.faction:
        SD.station(sim, ship, [o for i in st.foes if (o := sim.ships.get(i)) is not None and o.docked is None])
    best = None
    for pid in st.foes:
        o = sim.ships.get(pid)
        if o is None or not o.in_space or o.docked is not None or not sim.near(ship, o.sx, o.sy) \
                or not CL.sees(ship, o):
            continue
        d = sim.dist(ship, o)
        if best is None or d < best[0]:
            best = (d, o)
    if not st.faction and st.opened:
        for o in sim.novae.fragments_in_sector(ship.sx, ship.sy):
            if not o.in_space:
                continue
            d = sim.dist(ship, o)
            if (best is None or d < best[0]) and any(sim.bearing(ship, o)):
                best = (d, o)
    if best is None:
        ship.target = 0
        return
    ship.target = best[1].id
    if not st.faction and _blind(sim, ship):
        return
    for w in sim.bearing(ship, best[1]):
        if w.part in LAUNCHERS and w.tech.most:      # a torpedo tube: all it holds at once, once it is loaded
            if w.salvo <= 0 and (w.mag >= w.tech.mag or not ship.cargo.get(w.munition, 0)):
                w.salvo = w.mag
        else:
            sim._fire(ship, w)
    sim._step_salvos(ship)


def attacked(sim, ship, attacker: int) -> bool:
    """A hit on the station from `attacker`: False if it is a friend's
    (friendly fire does nothing); else they are a foe for STATION_FOE_S
    and the owner hears of it."""
    st = sim.station_ships.get(ship.id)
    if st is None:
        return True
    a = sim.ships.get(attacker)
    if a is not None and a.drill == st.id:       # (only a test)
        return True
    if a is not None and a.ally:                 # a pilot's ally is a foe like them
        st.foes[attacker] = sim.ticks
        attacker = a.ally
    if sim.drills.attacks(st, attacker):         # (its owner or a member: only a test)
        st.foes[attacker] = sim.ticks
        return True
    if attacker in sim.players and friend_of(sim, st, attacker):
        return False
    if attacker in sim.players:
        sim.drills.real(st)
        st.foes[attacker] = sim.ticks
        if sim.ticks - st.warned >= 30 * TICK_RATE:
            st.warned = sim.ticks
            who = sim.players[attacker].name
            tell_friends(sim, st, f"{st.name} is under attack by {who}!",
                         f"{st.name} was attacked by {who} ({_when(sim)}).",
                         f"{st.name} was attacked")
        if st.faction:
            sim.endgame.hurt(st, attacker)
        return True
    a = sim.ships.get(attacker)
    if a is not None and not a.is_player:
        if a.raid != st.id:
            return False                         # (a stray shot of a hostile that leaves stations be)
        sim.drills.real(st)
        st.foes[attacker] = sim.ticks
    return True


def fought_here(sim, st: Station, ship, killer: int) -> list[int]:
    """Who shares the spoils: the killer, its other attackers of the last
    STATION_FOE_S, and its defenders (friends who hit one of them lately,
    or were docked there or within DEFEND_R). Only pilots with a ship."""
    out: list[int] = []
    def add(pid: int) -> None:
        s = sim.ships.get(pid)
        if pid in sim.players and pid not in out and s is not None and not s.destroyed:
            out.append(pid)
    if killer in sim.players:
        add(killer)
    for pid in sorted(st.foes):
        if is_foe(sim, st, pid):
            add(pid)
    for pid, t in sorted(st.defenders.items()):
        if sim.ticks - t <= STATION_FOE_S * TICK_RATE:
            add(pid)
    for pid, p in sorted(sim.players.items()):
        s = sim.ships.get(pid)
        if s is not None and st.friend(p.name) and (
                s.berth == st.id or (s.in_space and sim.near(ship, s.sx, s.sy)
                                     and sim.dist(ship, s) <= DEFEND_R)):
            add(pid)
    return out


def spoils(sim, st: Station, ship, killer: int) -> None:
    """LOOT_SHARE of its pool, stock and steel, split among those who
    fought there: credits evenly (the odd ones to the first), the items
    one at a time in turn into whichever holds have room (the rest is
    lost in the wreck)."""
    from .protocol import CreditReason, Channel, Msg
    from .ships import cargo_kg
    who = fought_here(sim, st, ship, killer)
    if not who:
        return
    cr = int(st.credits * LOOT_SHARE)
    goods = {it: int(n * LOOT_SHARE) for it, n in st.stock.items()}
    goods[ItemId.STEEL] = goods.get(ItemId.STEEL, 0) + int(st.steel * LOOT_SHARE)
    room = {pid: sim.hold_capacity(sim.ships[pid]) - cargo_kg(sim.ships[pid].cargo)
            for pid in who}
    got: dict[int, dict[int, int]] = {pid: {} for pid in who}
    for it in sorted(goods):
        n, kg, k = goods[it], ITEMS[it].mass_kg, 0
        while n > 0:
            takers = [pid for pid in who if room[pid] >= kg]
            if not takers:
                break
            pid = takers[k % len(takers)]
            got[pid][it] = got[pid].get(it, 0) + 1
            room[pid] -= kg
            n -= 1
            k += 1
    each, odd = divmod(cr, len(who))
    for i, pid in enumerate(who):
        s = sim.ships[pid]
        for it, n in got[pid].items():
            s.cargo[it] = s.cargo.get(it, 0) + n
        if got[pid]:
            sim._cargo_changed(s)
        items = sum(got[pid].values())
        amount = each + (odd if i == 0 else 0)
        text = f"Spoils of {st.name}: {amount:,} cr, {items} item{'s' if items != 1 else ''}."
        if amount > 0:
            sim.pay(pid, amount, CreditReason.SALVAGE, text)
        elif items:
            sim.send(pid, Msg(Channel.SYSTEM, text))


def destroyed(sim, ship, killer: int) -> None:
    """Gone: out of the sim and the book; its spoils to those who fought
    there; ships docked there are put out."""
    from .protocol import Channel, Msg
    st = sim.station_ships.get(ship.id)
    if st is not None:
        spoils(sim, st, ship, killer)
    sim.station_ships.pop(ship.id, None)
    sim.ships.pop(ship.id, None)
    for s in sim.ships.values():
        if s.target == ship.id:
            s.target = 0
        if st is not None and s.berth == st.id:
            s.berth = 0
            s.docked = None
            sim.send(s.id, Msg(Channel.ALERT, f"{st.name} destroyed: you are adrift."))
    if st is None:
        return
    sim.book.remove(st.id)
    a = sim.ships.get(killer)
    who = sim.players[killer].name if killer in sim.players else \
        "the Time-shifters" if a is not None and a.raid else \
        next((by for cause, by in (("overheated", "the heat"), ("torn", "gravity"), ("broken", "rocks"))
              if ship.hull.cause.startswith(cause)), "unknown")
    tell_friends(sim, st, f"{st.name} was destroyed by {who}.",
                 f"{st.name} was destroyed by {who} ({_when(sim)}).", f"{st.name} was ")
    sim.chart_changed(st.sx, st.sy)
    sim.endgame.station_gone(st, killer)


def collapse(sim, st: Station) -> None:
    """Gone by itself: nobody's doing, nothing left."""
    from . import fx as FX
    ship = sim.ships.pop(st.ship, None)
    sim.station_ships.pop(st.ship, None)
    sim.book.remove(st.id)
    for s in sim.ships.values():
        if s.target == st.ship:
            s.target = 0
    if ship is not None:
        sim._effect(ship.sx, ship.sy, ship.pos, FX.DEATH, ship.radius * 2.0, victim=ship.id)
    sim.chart_changed(st.sx, st.sy)


# ---- moving it
def short_of(sim, st: Station, sx: int, sy: int, pos) -> str:
    """What a finished station lacks to stand at `pos` ("" if nothing)."""
    want = site_needs(sim, sx, sy, pos)
    heat = starlight(sim, sx, sy, pos)
    cooling = sum(PARTS[m[0]].tech.upgraded(m[1]).cooling for m in st.modules if m[0] == PartId.RADIATOR)
    if PartId.RADIATOR in want and cooled(heat, cooling):
        del want[PartId.RADIATOR]                # (fewer, but better ones, will do)
    for part, n in want.items():
        got = sum(1 for m in st.modules if m[0] == part)
        if got < n or part == PartId.RADIATOR:
            return f"It needs {max(n, got + 1)} {PARTS[part].name.lower()}s there, has {got}."
    return ""


def move_problem(sim, st: Station) -> str:
    """Why it cannot set off now, wherever to ('' if it can)."""
    ship, now = sim.ships.get(st.ship), sim.book.now()
    if ship is None or not st.opened or st.faction:
        return "It is not finished."
    if sim.drills.at(st) is not None:
        return "Its defenses are being tested."
    raid = sim.endgame.raid
    if raid is not None and raid.get("station") == st.id:
        return "Time-shifters have it in their sights."
    if any(is_foe(sim, st, k) for k in st.foes) or sim.ticks - ship.last_hit < MOVE_CALM_S * TICK_RATE:
        return f"Not within {MOVE_CALM_S // 60} min of an attack on it."
    if (wait := st.moved + MOVE_EVERY - now) > 0:
        return f"It moved lately: again in {math.ceil(wait / 3600)} h."
    if any(s.berth == st.id for s in sim.ships.values()):
        return "Somebody is docked at it."
    cr, steel = st.move_price()
    if st.credits < cr:
        return f"Its pool needs {cr - st.credits:,} more cr."
    if st.steel < steel:
        return f"Its inventory needs {steel - st.steel} more steel."
    return ""


def move(sim, st: Station, sx: int, sy: int, pos) -> None:
    """Off to `pos` (checked: move_problem, short_of), with all that is in it."""
    old, was = sim.ships.pop(st.ship), (st.sx, st.sy)
    sim.station_ships.pop(st.ship, None)
    for s in sim.ships.values():
        if s.target == old.id:
            s.target = 0
    cr, steel = st.move_price()
    st.credits, st.steel = st.credits - cr, st.steel - steel
    now = sim.book.now()
    st.hull, st.foes, st.defenders, st.trouble = hull_state(old.hull), {}, {}, set()
    st.sx, st.sy, st.pos, st.ref = sx, sy, tuple(pos), -1
    st.moving, st.moved, st.done_at, st.opened = True, now, now + MOVE_S, False
    ship = spawn(sim, st)
    ship.facets, ship.capacitor = {}, 0.0
    _place(sim, st, ship)
    sim.chart_changed(*was)
    sim.book.dirty = True
    sim.book.save()                              # (now: it must not be in both places after a crash)
    text = f"{st.name} is moving to sector {sx},{sy}: out of action for {MOVE_S // 60} min."
    tell_friends(sim, st, text, text)


def _place(sim, st: Station, ship) -> None:
    """Where it is, for the file: also from the body it rides with."""
    st.pos, st.ref = tuple(ship.pos), sim.frame_at(ship.sx, ship.sy, ship.pos)
    if st.ref >= 0:
        st.rel = tuple(a - b for a, b in zip(ship.pos, sim.where(ship.sx, ship.sy)[st.ref]))


def tick(sim) -> None:
    """Once a second: stations finished since, and where each one is now
    (for the file)."""
    from .protocol import Channel, Msg
    now = sim.book.now()
    for sid, st in list(sim.station_ships.items()):
        ship = sim.ships.get(sid)
        if ship is None:
            continue
        st.sx, st.sy = ship.sx, ship.sy
        _place(sim, st, ship)
        if st.done_at and now >= st.done_at and not st.opened:
            st.opened = True
            if not st.modules:
                st.modules.append([int(FIRST_GENERATOR), {}, Alloy.STEEL])
                if st.kit is None:                   # (founded before a site had one)
                    fit_kit(st, site_needs(sim, st.sx, st.sy, st.pos))
                st.modules += [[p, {}, Alloy.STEEL] for p in st.kit]       # (paid for with it)
                refit(sim, st)
                sim.book.dirty = True
                for pid, p in sim.players.items():
                    if st.friend(p.name):
                        sim.send(pid, Msg(Channel.SYSTEM, f"{st.name} is finished: open "
                                                          "for docking."))
            if st.moving:
                st.moving, sim.book.dirty = False, True
                text = f"{st.name} is working again, in sector {st.sx},{st.sy}."
                tell_friends(sim, st, text, text)
            for pid, p in sim.players.items():
                if st.owned_by(p.name):
                    AD.reached(sim, pid, st.sx, st.sy)
            sim.chart_changed(st.sx, st.sy)
        elif not st.done_at or now < st.done_at:
            st.opened = False
        FB.step(sim, st)
        if st.opened and (st.budget or st.selling()) and now >= st.restock_at:
            deals = sim.book.deals_of(st.owner)
            sold, cr = st.sell_off()                 # (first: it makes room, and pays for the rest)
            if sold:
                tell_friends(sim, st, f"{st.name}: sold {sold} item{'s' if sold != 1 else ''} from stock, {cr:,} cr.")
            bought, cost = st.restock(stock_capacity(sim, st), now, deals)
            sim.book.dirty = True
            if bought:
                n = sum(bought.values())
                where = sim.galaxy.nearest_station(st.sx, st.sy)[2].name or "Waypoint"
                tell_friends(sim, st, f"{st.name}: {n} rounds in from {where}, {cost:,} cr"
                                      + (f" ({SUPPLY_OFF * deals:.0%} off)." if deals else "."))
            elif st.budget:
                wants = st.wants()
                why = "nothing on its list to buy" if not wants else "the stock is full" \
                    if st.credits >= min(supply_price(i, deals) for i in wants) else "the pool is empty"
                tell_friends(sim, st, f"{st.name}: no supply run today: {why}.")


def buy_deal(sim, pid: int) -> str:
    """A diplomacy point for SUPPLY_OFF off the daily supply of every station
    this pilot owns, now or later, for good. The panel's note."""
    st, book = sim.players[pid], sim.book
    had = book.deals_of(st.name)
    if had >= SUPPLY_DEALS:
        return "!That is the best price there is."
    if st.points["diplomacy"] < 1:
        return "!Needs 1 diplomacy point."
    sim.award(pid, "diplomacy", -1)
    book.deals[st.name.lower()] = had + 1
    book.dirty = True
    book.save()                                      # (now: the point goes with the pilot's next save)
    return f"Daily supply: {SUPPLY_OFF * (had + 1):.0%} off from now on."


def advanced_problem(sim, pid: int) -> str:
    """Why this pilot cannot buy Advanced starbases ('' if they can)."""
    st = sim.players[pid]
    if st.reach < ADVANCED_RING:
        return f"Dock in ring {ADVANCED_RING} once to buy it."
    if st.credits < ADVANCED_COST:
        return f"You need {ADVANCED_COST - st.credits:,} more cr."
    return ""


def buy_advanced(sim, pid: int) -> str:
    """ADVANCED_POWER and ADVANCED_SLOTS for every station this pilot owns, now
    or later, for good. The panel's note."""
    st, book = sim.players[pid], sim.book
    if st.name.lower() in book.advanced:
        return "!You have that already."
    if why := advanced_problem(sim, pid):
        return "!" + why
    st.credits -= ADVANCED_COST
    st.credits_dirty = True
    book.advanced.add(st.name.lower())
    book.dirty = True
    book.save()
    for x in book.stations.values():
        if x.owned_by(st.name):
            refit(sim, x)
    return f"Your starbases: x{ADVANCED_POWER:g}, {STATION_MAX_SLOTS + ADVANCED_SLOTS} slots."


def save_hulls(sim) -> None:
    for sid, st in sim.station_ships.items():
        ship = sim.ships.get(sid)
        if ship is not None:
            test = sim.drills.at(st)
            st.hull = hull_state(ship.hull if test is None else test.before.hull)
            _place(sim, st, ship)
    sim.book.dirty = True


__all__ = ["STATION_COST", "STATION_STEEL", "STATION_BUILD_S", "STATION_SLOTS",
           "STATION_MAX_SLOTS", "STATION_PARTS", "Station", "StationBook", "StationError",
           "module_price"]
