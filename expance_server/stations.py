"""Player stations (starbases): the records, the rules and the saved file.

A pilot founds a station for STATION_COST credits where their ship is (it
appears STATION_DEPLOY ahead). It is then a construction site: it shows in
space (CONTACTS, VIEW) but not on the chart, the World Map or the
waypoint list. The owner brings STATION_STEEL steel plates to it; once all
of them are delivered it takes STATION_BUILD_S to finish (real time, so a
restart does not lose the work). A finished station:

* takes starlight like a ship: near a star it comes with the radiators that
  keep it cool, at a higher price;
* is a dock for its owner and the members the owner names (anyone else is
  refused), with refits, storage (see panel.py) and repairs;
* has STATION_SLOTS module slots (up to STATION_MAX_SLOTS bought), filled
  with modules from STATION_PARTS bought with credits and steel; it needs
  a generator (the first one comes with it, and the last cannot go);
* has its own credit pool: members give credits to it, and slots, modules
  and upgrades are paid from it. Modules take BASE_MAX_UPGRADE_LEVELS
  levels in each stat their part upgrades (tech.max_level(base=True)),
  more for a pilot who has unlocked them (advanced.py);
* fights back: its emitters turn all round onto anyone who attacked it in
  the last STATION_FOE_S (other players may attack it; the Vex leave it be).
  Its owner and members hear of an attack (ALERT, and the hull at 75, 50
  and 25 %); those offline are told when they next launch (`notices`);
* keeps a **stock** of rounds: the owner sets a daily supply budget, and
  once a day (SUPPLY_DAY_S) that much of the pool buys rounds at the
  nearest Waypoint's prices, split evenly over SUPPLY_ITEMS, into the
  stock (up to stock_capacity). The owner takes from it free, members at
  MEMBER_PRICE of the price (paid into the pool);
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
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from .clock import TICK_RATE
from .ships import (FRAMES, ITEMS, PARTS, Design, FrameId, GENERATORS, ItemCat, ItemId, PartId,
                    build_plates)
from . import advanced as AD
from . import cloak as CL
from .tech import level_limit, upgrade_cost

log = logging.getLogger("expance.stations")

STATION_COST = 50_000         # cr to found one
STATION_STEEL = 250           # steel plates to finish it (98 kg each: 24.5 t, three hold-loads)
STATION_BUILD_S = 1800        # s to finish once the steel is all there (real time)
STATION_SLOTS = 4             # module slots it starts with
STATION_MAX_SLOTS = 12
SLOT_COST = 8_000             # cr for the k-th slot bought: k x this ...
SLOT_STEEL = 20               # ... and k x this many steel plates
MODULE_STEEL_SHARE = 1.0      # steel plates per module: this x its build plates
DETACH_REFUND = 0.5           # a module detached: this share of its price back to the pool
DOWNGRADE_REFUND = 0.5        # a level taken off: this share of what it cost
STATION_MIN_SEP = 100_000.0   # m from any other station (a Waypoint's or a pilot's)
STATION_DEPLOY = 3_000.0      # m ahead of the ship it is founded from
STATION_NEAR = 20_000.0       # m: how close a pilot must be to deliver steel to a site
STATION_G_MAX = 2.0           # m/s^2: the most pull a site may feel (it holds station)
STATION_RADIUS = 300.0        # m (drawn, docked at, hit)
STATION_FOE_S = 60            # s it remembers who attacked it
STATION_REPAIR = 0.02         # fraction of its hull a second, once STATION_CALM_S unhurt
STATION_CALM_S = 30
# starlight: a finished pilot's station takes a star's heat as ships do. Near a
# star it is founded with the radiators to carry this many times that heat
HEAT_MARGIN = 1.25
MAX_FIRST_RADIATORS = STATION_SLOTS - 1      # (the first generator has a slot too)
HOT_ALARM, HOT_CALM = 60.0, 30.0             # a section's heat: its friends are told; told again after
STATION_DOCK = 600.0          # m beyond its radius: docking range
MAX_MEMBERS = 12
NAME_MAX = 12                 # a station's name (it goes on the chart: SECTOR)
CALLSIGN_MAX = 16
# the daily supply run (the Store tab)
SUPPLY_DAY_S = 86_400         # s between runs (real time)
SUPPLY_STEP = 500             # cr a press when the owner sets the budget
SUPPLY_MAX = 100_000          # cr a day at most
MEMBER_PRICE = 0.5            # what members pay for stock: this x the item's price
STOCK_BASE_KG = 20_000        # what the stock holds without cargo-hold modules
# destroyed: what it drops, and to whom
LOOT_SHARE = 0.5              # of its pool, stock and steel stores
DEFEND_R = 30_000.0           # m: its owner and members this close took part
ALARMS = (0.75, 0.5, 0.25)    # hull shares the owner and members are told of
ALARM_RESET = 0.9             # repaired above this: the alarms start again
MAX_NOTICES = 6               # kept a pilot while they are away

# what a station may fit: no drives, launchers or RCS (it does not move or
# carry rounds); the bridge (control hub) is built in
STATION_PARTS = (PartId.FISSION, PartId.FUSION_REACTOR, PartId.LIGHT_SHIELD, PartId.SHIELD,
                 PartId.HEAVY_SHIELD, PartId.LASER, PartId.BURST_LASER, PartId.BEAM_LASER,
                 PartId.PLASMA_CANNON, PartId.DISRUPTOR, PartId.SENSOR, PartId.CAPACITOR,
                 PartId.RADIATOR, PartId.ARMOR, PartId.CARGO_HOLD)
FIRST_GENERATOR = PartId.FISSION
# what a supply run buys: the rounds (what a ship needs to fight)
SUPPLY_ITEMS = tuple(i.id for i in sorted(ITEMS.values(), key=lambda i: i.id)
                     if i.cat == ItemCat.AMMUNITION and i.stocked)

# where the k-th module sits on the frame: round the six sections, so
# shields and armor spread over it (the bridge is fore, slot 0)
SITES = tuple((s, i) for i in range(3) for s in range(6)
              if (s, i) != (0, 0) and i < FRAMES[FrameId.STARBASE].slots[s])


class StationError(Exception):
    """A station action refused: the text says why (<= 52 chars)."""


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
    modules: list[list] = field(default_factory=list)   # [part, {stat: level}] in order
    members: list[str] = field(default_factory=list)
    hull: dict | None = None        # saved damage: {"sections": [[s, a]..], "keel": k, "hp": [..]}
    founded: float = 0.0
    budget: int = 0                 # cr a day for the supply run (0: none)
    restock_at: float = 0.0         # unix time of the next run
    stock: dict[int, int] = field(default_factory=dict)  # item -> count (SUPPLY_ITEMS)
    faction: str = ""               # "": a pilot's; else whose (endgame.FACTION: the Time-shifters)
    ship: int = 0                   # runtime: its Ship id in the sim
    foes: dict[int, int] = field(default_factory=dict)   # runtime: player id -> tick last hostile
    defenders: dict[int, int] = field(default_factory=dict)  # runtime: friend -> tick they hit a foe
    alarm: int = 0                  # runtime: ALARMS announced so far
    warned: int = -10_000           # runtime: tick the owner was last told of an attack
    hot: bool = False               # runtime: its friends have been told that it overheats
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
        return sum(1 for p, _ in self.modules if p in GENERATORS)

    def slot_price(self) -> tuple[int, int]:
        """(cr, steel) for the next slot."""
        k = self.slots - STATION_SLOTS + 1
        return SLOT_COST * k, SLOT_STEEL * k

    def design(self) -> Design:
        """Its frame with the control hub and its modules (upgrades as mods)."""
        f = FRAMES[FrameId.STARBASE]
        rows = [[0] * n for n in f.slots]
        rows[0][0] = PartId.BRIDGE
        mods = []
        for k, (part, levels) in enumerate(self.modules[:len(SITES)]):
            s, i = SITES[k]
            rows[s][i] = part
            for stat, lvl in levels.items():
                if lvl > 0:
                    mods.append((s, i, int(stat), int(lvl)))
        return Design(FrameId.STARBASE, tuple(tuple(r) for r in rows),
                      mods=tuple(sorted(mods)) or None)

    # ---- rules (each raises StationError, or changes the record)
    def give(self, credits: int = 0, steel: int = 0) -> None:
        self.credits += max(0, credits)
        self.steel += max(0, steel)

    def buy_slot(self) -> str:
        if self.slots >= STATION_MAX_SLOTS:
            raise StationError(f"All {STATION_MAX_SLOTS} slots are open.")
        cr, st = self.slot_price()
        self._charge(cr, st)
        self.slots += 1
        return f"Slot {self.slots} opened: {cr:,} cr, {st} steel."

    def add_module(self, part: int) -> str:
        if part not in STATION_PARTS:
            raise StationError("A station cannot fit that.")
        if len(self.modules) >= self.slots:
            raise StationError("No free slot: buy one first.")
        cr, st = module_price(part)
        self._charge(cr, st)
        self.modules.append([int(part), {}])
        return f"Fitted a {PARTS[part].name.lower()}: {cr:,} cr, {st} steel."

    def detach(self, k: int) -> str:
        part, levels = self._module(k)
        if part in GENERATORS and self.generators() <= 1:
            raise StationError("A station needs a generator.")
        back = int(PARTS[part].cost * DETACH_REFUND) + sum(
            int(upgrade_cost(PARTS[part].cost, n) * DOWNGRADE_REFUND)
            for lvl in levels.values() for n in range(1, lvl + 1))
        del self.modules[k]
        self.credits += back
        return f"Detached the {PARTS[part].name.lower()}: {back:,} cr back."

    def upgrade(self, k: int, stat: int, by=None) -> str:
        """`by`: the pilot (PlayerState) ordering it: what they have
        unlocked counts (advanced.py)."""
        part, levels = self._module(k)
        if stat not in PARTS[part].tech.base_upgrades:
            raise StationError("That does not upgrade.")
        lvl = levels.get(stat, 0) + 1
        if lvl > AD.top(by, part, stat, base=True):
            raise StationError("Already at the top level.")
        cr = AD.upgrade_price(by, part, lvl)
        self._charge(cr, 0)
        levels[stat] = lvl
        return f"Level {lvl}: {cr:,} cr."

    def downgrade(self, k: int, stat: int) -> str:
        part, levels = self._module(k)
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
        return max(1, round(ITEMS[item].price * MEMBER_PRICE))

    def restock(self, capacity_kg: int, now: float) -> tuple[dict[int, int], int]:
        """The supply run: up to the budget from the pool, split evenly over
        SUPPLY_ITEMS at full price (what is left over buys one more of
        each in turn while it can), into the stock up to capacity_kg.
        Returns (bought, cr spent); the next run is a day on."""
        self.restock_at = now + SUPPLY_DAY_S
        spend = min(self.budget, self.credits)
        room = capacity_kg - stock_kg(self.stock)
        bought: dict[int, int] = {}
        if spend <= 0 or room <= 0 or not SUPPLY_ITEMS:
            return bought, 0
        left = spend
        share = spend // len(SUPPLY_ITEMS)
        for it in SUPPLY_ITEMS:
            n = min(share // ITEMS[it].price, room // ITEMS[it].mass_kg)
            if n > 0:
                bought[it] = n
                left -= n * ITEMS[it].price
                room -= n * ITEMS[it].mass_kg
        more = True
        while more:
            more = False
            for it in SUPPLY_ITEMS:
                if ITEMS[it].price <= left and ITEMS[it].mass_kg <= room:
                    bought[it] = bought.get(it, 0) + 1
                    left -= ITEMS[it].price
                    room -= ITEMS[it].mass_kg
                    more = True
        cost = spend - left
        self.credits -= cost
        for it, n in bought.items():
            self.stock[it] = self.stock.get(it, 0) + n
        return bought, cost

    def _module(self, k: int) -> list:
        if not 0 <= k < len(self.modules):
            raise StationError("No such module.")
        return self.modules[k]

    def _charge(self, cr: int, steel: int) -> None:
        if self.credits < cr:
            raise StationError(f"The pool needs {cr - self.credits:,} more cr.")
        if self.steel < steel:
            raise StationError(f"The stores need {steel - self.steel} more steel.")
        self.credits -= cr
        self.steel -= steel

    # ---- file
    def to_json(self) -> dict:
        return {"id": self.id, "name": self.name, "owner": self.owner, "sector": [self.sx, self.sy],
                "pos": [round(x, 1) for x in self.pos], "credits": self.credits,
                "built": self.built, "done_at": self.done_at, "steel": self.steel,
                "slots": self.slots, "founded": self.founded,
                "modules": [[p, {str(k): v for k, v in lv.items()}] for p, lv in self.modules],
                "members": list(self.members), "hull": self.hull, "budget": self.budget,
                "restock_at": self.restock_at,
                "stock": {str(k): v for k, v in self.stock.items() if v > 0},
                **({"faction": self.faction} if self.faction else {})}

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
        mods = []
        for p, lv in d.get("modules") or ():
            p = whole(p)
            if p not in STATION_PARTS or not isinstance(lv, dict):
                continue
            levels = {}
            for k, v in lv.items():
                stat = int(k)
                if stat in PARTS[p].tech.base_upgrades and isinstance(v, int) \
                        and 1 <= v <= level_limit(PARTS[p].tech, stat, base=True):
                    levels[stat] = v
            mods.append([p, levels])
        members = [m for m in d.get("members") or () if isinstance(m, str)
                   and 0 < len(m) <= CALLSIGN_MAX][:MAX_MEMBERS]
        name, owner = str(d["name"])[:NAME_MAX], str(d["owner"])[:CALLSIGN_MAX]
        slots = min(STATION_MAX_SLOTS, max(STATION_SLOTS, whole(d.get("slots", STATION_SLOTS))))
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
        return cls(whole(d["id"], 1), name, owner, whole(sx, 0, 255), whole(sy, 0, 255), pos,
                   whole(d.get("credits", 0)), min(STATION_STEEL, whole(d.get("built", 0))),
                   float(d.get("done_at", 0.0)), whole(d.get("steel", 0)), slots,
                   mods[:slots], members, hull, float(d.get("founded", 0.0)),
                   min(SUPPLY_MAX, whole(d.get("budget", 0))), float(d.get("restock_at", 0.0)),
                   stock, str(d.get("faction", "")))


def stock_kg(stock: dict[int, int]) -> int:
    return sum(ITEMS[i].mass_kg * n for i, n in stock.items() if i in ITEMS)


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

    def of_owner(self, name: str) -> Station | None:
        return next((s for s in self.stations.values() if s.owned_by(name)), None)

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
        news = self.notices.pop(low, None)
        self.notices.pop(new.lower(), None)          # (for whoever had it before)
        if news:
            self.notices[new.lower()] = news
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
                           "notices": self.notices})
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


def radiators_for(heat: float) -> int | None:
    """How many radiators a station there is founded with; None: too hot for any."""
    each = PARTS[PartId.RADIATOR].tech.cooling
    return next((n for n in range(MAX_FIRST_RADIATORS + 1) if cooled(heat, n * each)), None)


def founding_cost(radiators: int) -> int:
    """cr to found a station, with its radiators and the steel in them."""
    cr, steel = module_price(PartId.RADIATOR)
    return STATION_COST + radiators * (cr + steel * ITEMS[ItemId.STEEL].price)


def needs(sim, st: Station, k: int, stat: int | None = None) -> bool:
    """Does the starlight here call for module k (or for its last level of `stat`)?"""
    if not 0 <= k < len(st.modules) or st.modules[k][0] != PartId.RADIATOR:
        return False
    def cooling(mods) -> float:
        return sum(PARTS[p].tech.upgraded(lv).cooling for p, lv in mods if p == PartId.RADIATOR)
    part, levels = st.modules[k]
    less = [] if stat is None else [[part, {**levels, stat: max(0, levels.get(stat, 0) - 1)}]]
    heat = starlight(sim, st.sx, st.sy, st.pos)
    return heat > 0 and not cooled(heat, cooling(st.modules[:k] + less + st.modules[k + 1:]))


# ---- in the sim (a station is a Ship of kind STARBASE; these take the Sim) ----------


def spawn(sim, st: Station):
    """Put the station in space as a ship (at its saved place and damage)."""
    from .protocol import ContactKind
    sid = sim._alloc_id()
    ship = sim._make_ship(sid, ContactKind.STARBASE, st.name, st.sx, st.sy, st.pos, st.design())
    st.ship = sid
    if st.faction:
        fortify(st, ship)
    restore_hull(ship.hull, st.hull)
    ship.capacitor = ship.hull.stats.capacitor
    ship.shield = sim.shield_max(ship)
    ship.awake = True
    sim.ships[sid] = ship
    sim.station_ships[sid] = st
    return ship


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
    old = ship.hull
    keep = {}
    for m in old.modules:
        keep.setdefault(m.part, []).append(m.hp / max(1e-9, m.max_hp))
    d = st.design()
    h = Hull(d, old.rng)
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
    sim._arm(ship)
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


def tell_friends(sim, st: Station, text: str, away: str = "", key: str = "") -> None:
    """ALERT `text` to its owner and members who are on; `away` (if given)
    is kept for those who are not, for when they next launch."""
    from .protocol import Channel, Msg
    for pid, p in sim.players.items():
        if st.friend(p.name):
            sim.send(pid, Msg(Channel.ALERT, text))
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
    """kg its stock holds: STOCK_BASE_KG and its cargo-hold modules."""
    ship = sim.ships.get(st.ship)
    return STOCK_BASE_KG + (sim.hold_capacity(ship) if ship is not None else 0)


def take_stock(sim, st: Station, pid: int, want: dict[int, int]) -> str:
    """`pid` takes rounds from the stock into their hold: free for the
    owner, MEMBER_PRICE for members (into the pool). Limited by the stock,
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
    what = f"Took {got} round{'s' if got != 1 else ''}"
    what += f": {paid:,} cr" if paid else ", free"
    return f"!{what} (not all)." if short else what + "."


def step(sim, ship) -> None:
    """Power, repairs, and the turrets onto whoever attacked it lately."""
    st = sim.station_ships.get(ship.id)
    if st is None:
        return
    sim._step_power(ship)
    sim._reload(ship)
    info = sim.galaxy.sector(ship.sx, ship.sy)
    if info.hot and st.opened and not st.faction:       # (a site is under its builders' shades)
        sim._starlight(ship, info)
        top = max(x.heat for x in ship.hull.sections)
        if top >= HOT_ALARM and not st.hot:
            st.hot = True
            tell_friends(sim, st, f"{st.name} is overheating! It needs its radiators.",
                         f"{st.name} was overheating ({_when(sim)}).", f"{st.name} was overheating")
        elif top <= HOT_CALM:
            st.hot = False
    calm = sim.ticks - ship.last_hit >= STATION_CALM_S * TICK_RATE
    if calm:
        ship.hull.repair_step(STATION_REPAIR * sim.dt, sim.dt)
    hull = ship.hull.integrity
    if hull >= ALARM_RESET:
        st.alarm = 0
    elif st.alarm < len(ALARMS) and hull <= ALARMS[st.alarm]:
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
    best = None
    for pid in st.foes:
        o = sim.ships.get(pid)
        if o is None or not o.in_space or o.docked is not None or not sim.near(ship, o.sx, o.sy) \
                or not CL.sees(ship, o):
            continue
        d = sim.dist(ship, o)
        if best is None or d < best[0]:
            best = (d, o)
    if best is None:
        ship.target = 0
        return
    ship.target = best[1].id
    for w in sim.bearing(ship, best[1]):
        sim._fire(ship, w)


def attacked(sim, ship, attacker: int) -> bool:
    """A hit on the station from `attacker`: False if it is a friend's
    (friendly fire does nothing); else they are a foe for STATION_FOE_S
    and the owner hears of it."""
    st = sim.station_ships.get(ship.id)
    if st is None:
        return True
    a = sim.ships.get(attacker)
    if a is not None and a.ally:                 # a pilot's ally is a foe like them
        st.foes[attacker] = sim.ticks
        attacker = a.ally
    if attacker in sim.players and friend_of(sim, st, attacker):
        return False
    if attacker in sim.players:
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
        "the heat" if ship.hull.cause.startswith("overheated") else "unknown"
    tell_friends(sim, st, f"{st.name} was destroyed by {who}.",
                 f"{st.name} was destroyed by {who} ({_when(sim)}).", f"{st.name} was ")
    for p in sim.players.values():
        p.stored.pop(store_key(st), None)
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


def store_key(st: Station) -> str:
    return f"p:{st.id}"


def tick(sim) -> None:
    """Once a second: stations finished since, and where each one is now
    (for the file)."""
    from .protocol import Channel, Msg
    now = sim.book.now()
    for sid, st in list(sim.station_ships.items()):
        ship = sim.ships.get(sid)
        if ship is None:
            continue
        st.pos = tuple(ship.pos)
        st.sx, st.sy = ship.sx, ship.sy
        if st.done_at and now >= st.done_at and not st.opened:
            st.opened = True
            if not st.modules:
                st.modules.append([int(FIRST_GENERATOR), {}])
                n = radiators_for(starlight(sim, st.sx, st.sy, st.pos))      # (paid for with it)
                st.modules += [[int(PartId.RADIATOR), {}]
                               for _ in range(MAX_FIRST_RADIATORS if n is None else n)]
                refit(sim, st)
                sim.book.dirty = True
                for pid, p in sim.players.items():
                    if st.friend(p.name):
                        sim.send(pid, Msg(Channel.SYSTEM, f"{st.name} is finished: open "
                                                          "for docking."))
            sim.chart_changed(st.sx, st.sy)
        elif not st.done_at or now < st.done_at:
            st.opened = False
        if st.opened and st.budget and now >= st.restock_at:
            bought, cost = st.restock(stock_capacity(sim, st), now)
            sim.book.dirty = True
            if bought:
                n = sum(bought.values())
                where = sim.galaxy.nearest_station(st.sx, st.sy)[2].name or "Waypoint"
                tell_friends(sim, st, f"{st.name}: {n} rounds in from {where}, {cost:,} cr.")
            elif st.budget:
                why = "the stock is full" if st.credits >= min(ITEMS[i].price
                                                               for i in SUPPLY_ITEMS) \
                    else "the pool is empty"
                tell_friends(sim, st, f"{st.name}: no supply run today: {why}.")


def save_hulls(sim) -> None:
    for sid, st in sim.station_ships.items():
        ship = sim.ships.get(sid)
        if ship is not None:
            st.hull = hull_state(ship.hull)
            st.pos = tuple(ship.pos)
    sim.book.dirty = True


__all__ = ["STATION_COST", "STATION_STEEL", "STATION_BUILD_S", "STATION_SLOTS",
           "STATION_MAX_SLOTS", "STATION_PARTS", "Station", "StationBook", "StationError",
           "module_price"]
