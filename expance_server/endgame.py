"""The end of the map: the Relic falls, and what it kept away comes.

* The Custodian's first defeat (relic.py) begins a countdown of COUNTDOWN
  seconds, in real time. Every pilot is told.
* Then the last ring opens (galaxy.FINAL_RING), also under a running game. The
  Time-shifters hold galaxy.BASES sectors of it, with a base in each.
* It is a war of resources (fleet.py): each base brings them credits once a day, they
  buy ships of three classes with them, and what is destroyed is gone until the next.
* A base's sector is theirs: pilots who enter it are swarmed by those of the fleet that
  are at hand, at most as many as the Time-shifters have bases, until there are none.
* Every RAID_EVERY they raid a pilots' station in the outer rings, with RAID_SHARE of
  what is ready. Pilots hear of it WARNING ahead. The raid is flown whether anyone is
  there or not. A station that falls is rebuilt as theirs in REBUILD, unless the raiders
  guarding it are destroyed: one base more, so stronger raids, and further in.
* When the five first bases are gone the others collapse, and it is over. All
  who damaged a base have the feat.
* Pilots may win their old enemies over against them (treaty.py). What the
  Time-shifters are after and where is for pilots to find out: what everybody is told
  (the news on the PDA, the Missions screen: briefing()) only hints at it.
* The victory leaves a white hole. REALITY seconds later it is `over`: the server
  starts again, and with it the world (reality.py).

A base is a station (stations.Station with `faction` FACTION, owned by nobody),
kept in the station book. The rest is in endgame.json. Times there are unix
times: a restart loses nothing, but that raiders on the way set out again.
"""
from __future__ import annotations

import json
import logging
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from . import protocol as P
from . import stations as SN
from . import vec as V
from . import fleet as FL
from .clock import ticks
from .cloak import sees
from .galaxy import BASES, FINAL_RING, RELIC, base_place, base_sectors, ring_of
from .relic import Relic
from .ships import ItemId, PartId
from .store import _write
from .tech import StatId

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim

log = logging.getLogger("expance.endgame")

NONE, COUNTDOWN_ON, OPEN, WON = "none", "countdown", "open", "won"
PHASES = (NONE, COUNTDOWN_ON, OPEN, WON)
DAY, HOUR, MINUTE = 86400.0, 3600.0, 60.0
COUNTDOWN = 7 * DAY
REMINDERS = ((3 * DAY, "three days"), (DAY, "one day"), (HOUR, "one hour"))
FELL_TEXT = ("As the relic falls, the inner reaches catch the attention of something beyond the map... "
             "Command warns of an invasion one week away. Prepare!")
OPEN_TEXT = ("The invasion has begun. The map reaches further out than it did, and what holds the edge of it does "
             "not want visitors. You may find that former enemies may now share a common goal.")
HINT = "The invasion is on. You may find that former enemies may now share a common goal."
WON_TEXT = ("Victory! The Time-shifters are beaten: their last base is gone, and all they had taken falls apart. "
            "Congratulations, pilots. The map is yours.")
HOLE_TEXT = ("Sensors detect the presence of a white hole forming at the center of the map. In one month's time, "
             "it will overwrite this reality with a new one.")
OVER_TEXT = "The white hole is here. A new reality begins in a minute."
REALITY = 30 * DAY
LAST_DAYS = ((7 * DAY, "one week"), (DAY, "one day"), (HOUR, "one hour"), (5 * MINUTE, "five minutes"))
FACTION, SHIFTERS, SHIFTER = "shifter", "Time-shifters", "Time-shifter"
FEAT = "shifters"
BASE_NAME = "Epoch"            # ... I to V, then those they take
ROMAN = ((100, "C"), (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"))

# a base: every slot full, its guns with a pilot's best reach. A team of three or more good
# ships can break one; one or two cannot, and it mends once they let go of it
BASE_MODULES = (*((PartId.FUSION_REACTOR, {StatId.OUTPUT: 10}),) * 2,
                *((PartId.HEAVY_SHIELD, {StatId.POOL: 5, StatId.RECHARGE: 5}),) * 3,
                *((PartId.DISRUPTOR, {StatId.EFFICIENCY: 3}),) * 3,
                *((PartId.PLASMA_CANNON, {StatId.EFFICIENCY: 3}),) * 2,
                (PartId.CAPACITOR, {StatId.CAPACITY: 10}), (PartId.SENSOR, {}))
BASE_LEVEL, TAKEN_LEVEL = 0.8, 0.7     # x a pilot's station's hull: one of the five, one they took
BASE_MIGHT, TAKEN_MIGHT = 0.35, 0.3
BASE_POOL, TAKEN_POOL = 200_000, 60_000    # cr: half is for those who break it (stations.spoils)
BASE_SEES = 20_000.0           # m: it fires at any pilot it sees this close (as far as its guns reach)

ANOTHER = 0.6                  # a swarm: the odds of each ship after the first
SWARM_FIRST, SWARM_AGAIN = ticks(10), ticks(45)    # after a pilot comes; after the last one is gone
SWARM_R = (8_000.0, 15_000.0)  # m from the pilot
SWARM_LEASH = 60_000.0
SWARM_RESET = ticks(300)       # nobody there for this long: they go

# raids
RAID_EVERY = (6 * HOUR, 12 * HOUR)
FIRST_RAID = 12 * HOUR         # after the ring opens
RAID_SHARE = (0.5, 0.75)       # of the ships that are ready; the rest guards their bases
RAID_LEAST, RAID_MOST = 2, 6
RAID_LATER = HOUR              # nobody to raid: look again
WARNING = 15 * MINUTE
RAID_LASTS = HOUR
REBUILD = 30 * MINUTE
RAID_R = (12_000.0, 16_000.0)
RAID_REACH = 6                 # they raid from this ring outward, one ring further in for each
#                                station taken, never HOME
RAIDER_SEES = 15_000.0         # m: a pilot this close to a raider is its target, not the station
FLEE_SPEED = 320.0             # m/s, x the class's pace
SAVE_EVERY = 60.0              # s between saves while ships of theirs are out

# Base capture / conversion
CONVERT_WAIT = 60.0            # s of no players in sector before Time-shifters attempt conversion
CONVERT_HEALTH = (0.10, 0.35)  # health range of a freshly converted base (10–35%)
CONVERT_K = 4                  # conversion threshold = max(25, 70 − ring × CONVERT_K)
CAPTURE_BONUS_K = 2            # floor(combat_points / K) added to roll
CAPTURE_BONUS_MAX = 30         # cap on combat-points roll bonus
CAPTURE_THRESHOLD_ORIGINAL = 75   # threshold for capturing an original base (fixed)
CAPTURE_REWARD = 100_000       # cr each participating player earns for capturing an original base
CAPTURE_COOLDOWN = 3600.0      # s before a failed-capture original base respawns
REINFORCE_INCOME = 0.5         # fraction of single-base daily income dumped per reinforce cycle
REINFORCE_WAIT = 60.0          # s between reinforce cycles

# the news on the PDA, once each (Command knows no more than this)
WATCH_TEXT = """TACTICAL SUMMARY: before the invasion
What we know: the Relic kept something out. It is broken, and what it kept out is on its way.
Timeline: {days} days until it is here. Reminders follow three days, one day and one hour before.
Advice: they will come from beyond the ninth ring, so stations in the outer rings will feel it first. Give those shields, guns and rounds now. Fly with others.
More when we have seen them."""
BRIEF_TEXT = """TACTICAL SUMMARY: the Time-shifters
Three kinds of ship. The Flicker is fast and light, hard to keep in your sights. The Paradox is the one that hurts: its torpedoes can turn an upgrade of yours back a level. The Monolith is slow and takes a beating for the others.
How they fight: their fleet is large, but it has an end. What you destroy is gone until their next supply. Those badly hurt slip away and return repaired, so finish them.
Timeline: first raid in about {first} hours, then one every {lo} to {hi} hours, each called out {warn} minutes ahead. They are supplied once a day. A station that falls is theirs {rebuild} minutes later, unless its guard is destroyed.
Open questions: where do their supplies come from? Somebody out there may know. Former enemies may now share a common goal.
Follow it on the Missions screen."""


def numeral(n: int) -> str:
    out = ""
    for v, s in ROMAN:
        while n >= v:
            out, n = out + s, n - v
    return out


@dataclass
class Swarm:
    ids: set[int] = field(default_factory=set)
    due: int = 0
    seen: int = 0
    spent: bool = False        # its visitors know that no more come


class Endgame:
    def __init__(self, path: str | None = None, clock=time.time) -> None:
        self.path = Path(path) if path else None
        self.clock = clock
        self.phase = NONE
        self.at = 0.0                      # when the ring opens (or opened)
        self.by = ""                       # who beat the Custodian
        self.seed: int | None = None       # FINAL_RING's
        self.first: list[int] = []         # station ids: those of the five that stand
        self.made = 0                      # bases there have been
        self.taken = 0                     # stations of pilots they have taken
        self.told = 0                      # REMINDERS given (WON: LAST_DAYS)
        self.until = 0.0                   # WON: when the white hole overwrites it all (0: never)
        self.over = False                  # ... and it has
        self.fought: set[str] = set()      # callsigns (lower) that damaged a base
        self.next_raid = 0.0
        # the raid: {"state": coming / fight / hold, "station": id, "name", "n": ships,
        #            "at": when it strikes, "until": ..., "where": [sx, sy, [x, y, z]]}
        self.raid: dict | None = None
        self.sim: Sim | None = None
        self.swarms: dict[int, Swarm] = {}
        self.raiders: set[int] = set()
        self.fleet = FL.Fleet()
        self.saved = 0.0
        self.strays: set[int] = set()      # a swarm whose base is gone: they go once nobody fights them
        self.reinforce: dict[tuple[int, int], dict] = {}
        # (sx, sy) → {"pos": [x,y,z], "name": str, "respawn_at": float, "next_reinforce": float}
        self.fresh = True                  # nothing of the file is in space yet
        self._load()

    # ---- the file
    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        # (as with world.json, one that cannot be read stops the start: without it the last ring,
        # and whoever is there, would be gone)
        d = json.loads(self.path.read_text())
        self.phase = d["phase"] if d["phase"] in PHASES else NONE
        self.at, self.by = float(d.get("at", 0.0)), str(d.get("by", ""))
        self.seed = int(d["seed"]) if d.get("seed") is not None else None
        self.first = [int(x) for x in d.get("first", ())]
        self.made, self.taken = int(d.get("made", 0)), int(d.get("taken", 0))
        self.told = int(d.get("told", 0))
        self.until = float(d.get("until", 0.0))
        self.fought = {str(x) for x in d.get("fought", ())}
        self.next_raid = float(d.get("next_raid", 0.0))
        self.raid = d.get("raid") if isinstance(d.get("raid"), dict) else None
        if isinstance(d.get("fleet"), dict):
            self.fleet = FL.Fleet.from_json(d["fleet"])
        for entry in d.get("reinforce", ()):
            try:
                sect = (int(entry["sx"]), int(entry["sy"]))
                self.reinforce[sect] = {"pos": list(entry.get("pos", [0, 0, 0])),
                                        "name": str(entry.get("name", BASE_NAME)),
                                        "respawn_at": float(entry.get("respawn_at", 0.0)),
                                        "next_reinforce": float(entry.get("next_reinforce", 0.0))}
            except (KeyError, TypeError, ValueError):
                pass

    def save(self) -> None:
        if self.path is not None:
            _write(self.path, json.dumps({
                "v": 1, "phase": self.phase, "at": self.at, "by": self.by, "seed": self.seed,
                "first": self.first, "made": self.made, "taken": self.taken, "told": self.told,
                "until": self.until,
                "fought": sorted(self.fought), "next_raid": self.next_raid, "raid": self.raid,
                "fleet": self.fleet.to_json(),
                "reinforce": [{"sx": sx, "sy": sy, **v} for (sx, sy), v in self.reinforce.items()]}),
                ".endgame-")

    def final(self) -> int | None:
        """The last ring's seed, once it is open (for Galaxy)."""
        return self.seed if self.phase in (OPEN, WON) else None

    def rename(self, old: str, new: str) -> None:
        if old.lower() in self.fought:
            self.fought.discard(old.lower())
            self.fought.add(new.lower())
            self.save()

    # ---- in the simulation
    def attach(self, sim: Sim) -> None:
        """Before the sim puts the stations in space."""
        self.sim, self.relic = sim, Relic(sim)

    def bases(self) -> list[SN.Station]:
        """Their bases that stand."""
        return [st for st in self.sim.station_ships.values() if st.faction == FACTION]

    def threat(self, sx: int, sy: int, env: str) -> bool:
        """Is what waits in this sector more than any one ship should face?"""
        return any((st.sx, st.sy) == (sx, sy) for st in self.bases()) \
            or env == RELIC and self.sim.ticks >= self.sim.boss_back.get("relic", 0)

    def info(self) -> dict:
        """For the website: nothing a pilot is not told."""
        out = {"phase": self.phase}
        if self.phase == COUNTDOWN_ON:
            out["opens"] = round(self.at)
        if self.phase == OPEN:
            out["supply"] = round(self.fleet.next_supply)
        if self.phase == WON and self.until:
            out["resets"] = round(self.until)
        return out

    def _left(self, at: float) -> str:
        left = max(0.0, at - self.clock())
        n, unit = (left / DAY, "day") if left >= DAY else (left / HOUR, "hour")
        n = max(1, round(n))
        return f"{n} {unit}{'' if n == 1 else 's'}"

    def greeting(self) -> str | None:
        """What a pilot is told as they launch."""
        if self.phase == COUNTDOWN_ON:
            return f"The invasion begins in {self._left(self.at)}. Prepare!"
        if self.phase == OPEN:
            return HINT
        if self.phase == WON and self.until:
            return f"The white hole overwrites this reality in {self._left(self.until)}."
        return None

    def step(self) -> None:
        """Once a second."""
        now = self.clock()
        self.relic.step()
        if self.fresh:
            self.fresh = False
            self._resume(now)
        if self.phase == COUNTDOWN_ON:
            self._count(now)
        if self.phase == OPEN:
            self._muster(now)
            self._bases()
            self._raids(now)
            if self.reinforce:
                self._reinforce_step(now)
        if self.phase == WON and self.until:
            self._fade(now)

    def _resume(self, now: float) -> None:
        """The server has started again: a raid under way goes on, and a base
        the station book has lost is back."""
        if self.phase != OPEN:
            return
        sim, r = self.sim, self.raid
        lost = [i for i in self.first if i not in sim.station_ships]
        if lost:
            log.warning("%d Time-shifter bases are not in the station book: put back", len(lost))
            have = {(st.sx, st.sy) for st in self.bases()}
            free = [c for c in base_sectors(self.seed) if c not in have]
            for i, c in zip(lost, free):
                self.first[self.first.index(i)] = self._found(
                    *c, base_place(self.seed, sim.galaxy.sector(*c))).id
            sim.book.save(True)
            self.save()
        if not self.fleet.next_supply:                 # (from before they had a fleet)
            self._supply(now)
        for c in self.fleet.crafts:                    # what was out is home, but for a raid's
            if c.state == FL.OUT and (r is None or r["state"] == "coming" or c.id not in r.get("ships", ())):
                self.fleet.home(c, c.left, c.hull, now)
        if r is not None and r["state"] != "coming":
            st = sim.book.stations.get(r["station"])
            at = sim.ships[st.ship].pos if st is not None and st.ship in sim.ships else tuple(r["where"][2])
            self._strike(r["where"][0], r["where"][1], at, r)

    # ---- the countdown
    def relic_fell(self, by: str) -> None:
        if self.phase == NONE:
            self.start(by)

    def start(self, by: str) -> None:
        self.phase, self.at, self.by, self.told = COUNTDOWN_ON, self.clock() + COUNTDOWN, by, 0
        self.save()
        log.info("the invasion begins in %.0f days (%s beat the Relic)", COUNTDOWN / DAY, by or "nobody")
        self.sim.announce(FELL_TEXT, "invasion")
        self.sim.news.post(WATCH_TEXT.format(days=round(COUNTDOWN / DAY)), "invasion")

    def cancel(self) -> bool:
        """An admin calls it off, before the ring opens."""
        if self.phase != COUNTDOWN_ON:
            return False
        self.phase, self.at = NONE, 0.0
        self.save()
        self.sim.announce("Command: the invasion is called off, for now.", "invasion")
        return True

    def _count(self, now: float) -> None:
        text = None
        while self.told < len(REMINDERS) and self.at - now <= REMINDERS[self.told][0]:
            text = REMINDERS[self.told][1]
            self.told += 1
        if now >= self.at:
            self.open()
        elif text:
            self.save()
            self.sim.announce(f"Command: the invasion is {text} away. Prepare!", "invasion")

    def open(self) -> bool:
        """The last ring opens, with its five bases."""
        sim, seed = self.sim, secrets.randbits(32)
        if self.phase not in (NONE, COUNTDOWN_ON) or not sim.galaxy.open_final(seed):
            return False
        for c in base_sectors(seed):
            info = sim.galaxy.sector(*c)
            self.first.append(self._found(*c, base_place(seed, info)).id)
        sim.book.save(True)                # (before the file that says they are there)
        self.phase, self.seed, self.at = OPEN, seed, self.clock()
        self.next_raid = self.at + FIRST_RAID
        self._supply(self.at)
        log.info("ring %d opened: Time-shifter bases in %s", FINAL_RING, base_sectors(seed))
        sim.announce(OPEN_TEXT, "invasion")
        sim.news.post(BRIEF_TEXT.format(
            first=round(FIRST_RAID / HOUR), lo=round(RAID_EVERY[0] / HOUR), hi=round(RAID_EVERY[1] / HOUR),
            warn=round(WARNING / MINUTE), rebuild=round(REBUILD / MINUTE)), "invasion")
        return True

    # ---- bases
    def _found(self, sx: int, sy: int, pos, start_health: float | None = None) -> SN.Station:
        sim = self.sim
        self.made += 1
        st = sim.book.found(f"{BASE_NAME} {numeral(self.made)}", "", sx, sy, pos)
        st.faction = FACTION
        st.slots, st.built = SN.STATION_MAX_SLOTS, SN.STATION_STEEL
        st.modules = [[int(p), {int(k): v for k, v in up.items()}] for p, up in BASE_MODULES]
        st.credits = BASE_POOL if ring_of(sx, sy) == FINAL_RING else TAKEN_POOL
        st.done_at = sim.book.now()
        SN.spawn(sim, st)
        if start_health is not None:
            ship = sim.ships.get(st.ship)
            if ship is not None:
                for x in ship.hull.sections:
                    x.structure = x.max_structure * start_health
                    x.armor = x.max_armor * start_health
                ship.hull.keel = ship.hull.max_keel * start_health
        sim.chart_changed(sx, sy)
        return st

    def seen_from(self, base: Ship) -> list[Ship]:
        """The pilots (and their allies) a base fires at."""
        sim = self.sim
        return [p for pid in (*sim.players, *sim.treaties.out) if (p := sim.ships.get(pid)) is not None and p.in_space
                and p.docked is None and sim.near(base, p.sx, p.sy)
                and sim.dist(base, p) <= BASE_SEES and sees(base, p)]

    def hurt(self, st: SN.Station, pid: int) -> None:
        """A pilot has hit a base."""
        name = self.sim.players[pid].name.lower()
        if name not in self.fought:
            self.fought.add(name)
            self.save()

    # ---- the fleet
    def _supply(self, now: float) -> None:
        f, first = self.fleet, not self.fleet.next_supply
        lost = f.lost
        f.supply(len(self.bases()), now)
        f.next_supply = now + FL.SUPPLY_EVERY if first or now - f.next_supply >= FL.SUPPLY_EVERY \
            else f.next_supply + FL.SUPPLY_EVERY
        self.save()
        log.info("the Time-shifters' supply %d: %d ships, %d cr left", f.days, len(f.crafts), f.credits)
        if not first:
            self.sim.news.post(f"Report, day {f.days - 1} of the invasion: {lost} Time-shifter "
                               f"ship{'' if lost == 1 else 's'} destroyed since the last supply. They have just been "
                               f"supplied again. Their fleet now: {f.strength()}.", "invasion")

    def _muster(self, now: float) -> None:
        """What has become of the ships that are out, and of those in the yard."""
        sim, f = self.sim, self.fleet
        dirty, out = False, False
        for c in list(f.crafts):
            if c.state != FL.OUT:
                continue
            o = sim.ships.get(c.ship)
            if o is None or o.destroyed:
                f.gone(c)
                dirty = True
                continue
            out, c.left = True, FL.condition(o.hull)
            if o.flee_at and sim.ticks - o.flee_at >= FL.FLEE_TICKS:
                self._home(c)
                dirty = True
            elif not o.flee_at and c.left < c.cls.flees:
                o.flee_at = sim.ticks
                for pid in sim.players:
                    p = sim.ships.get(pid)
                    if p is not None and p.in_space and sim.near(o, p.sx, p.sy) and sim.dist(o, p) <= RAIDER_SEES:
                        sim.send(pid, P.Msg(P.Channel.ALERT, f"A damaged {o.name} breaks off! It slips away in "
                                                             f"{FL.FLEE_TICKS // ticks(1)} s."))
        dirty |= f.mend(now)
        if now >= f.next_supply:
            self._supply(now)
        elif dirty or out and not 0 <= now - self.saved < SAVE_EVERY:
            self.saved = now
            self.checkpoint()

    def checkpoint(self) -> None:
        """Save it, with the damage of the ships that are out."""
        self._note()
        self.save()

    def _note(self) -> None:
        for c in self.fleet.crafts:
            if c.state == FL.OUT and (o := self.sim.ships.get(c.ship)) is not None:
                c.hull = SN.hull_state(o.hull)

    def _home(self, c: FL.Craft) -> None:
        """Out of space, and into the yard if it needs it."""
        o = self.sim.ships.get(c.ship)
        if o is None or o.destroyed:
            self.fleet.gone(c)
            return
        self.fleet.home(c, FL.condition(o.hull), SN.hull_state(o.hull), self.clock())
        self.sim.discard(o.id)

    def _recall(self, ids) -> None:
        for i in list(ids):
            if (c := self.fleet.by_ship(i)) is not None:
                self._home(c)
            elif i in self.sim.ships:
                self.sim.discard(i)

    def _launch(self, c: FL.Craft, sx: int, sy: int, pos, facing) -> Ship:
        o = self._ship(sx, sy, pos, facing, c.cls)
        SN.restore_hull(o.hull, c.hull)
        o.craft, c.ship, c.state = c.id, o.id, FL.OUT
        return o

    def _ship(self, sx: int, sy: int, pos, facing, cls: FL.Class = FL.CLASSES[0]) -> Ship:
        o = self.sim.spawn_vex(sx, sy, pos, level=cls.level, name=cls.name, design=cls.design, might=cls.might)
        o.clan, o.pace = SHIFTER, cls.pace
        for w in o.weapons:
            if w.munition:
                w.munition = o.loadout[(w.section, w.slot)] = int(ItemId.TEMPORAL)
        o.cargo = {int(ItemId.TEMPORAL): cls.charges} if cls.charges else {}
        o.ref, o.frame = -2, V.Frame(V.sub(facing, pos))
        return o

    def _around(self, pos, r) -> V.Vec:
        rng = self.sim.rng
        off = V.norm((rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-0.5, 0.5)), (1.0, 0.0, 0.0))
        return V.add(pos, V.mul(off, rng.uniform(*r)))

    def strength(self) -> int:
        """How many come to a swarm, if they have them: one, and by ANOTHER each up to one a base."""
        return 1 + sum(self.sim.rng.random() < ANOTHER for _ in range(len(self.bases()) - 1))

    def _bases(self) -> None:
        sim = self.sim
        here: dict[tuple[int, int], list[Ship]] = {}
        for pid in sim.players:
            s = sim.ships.get(pid)
            if s is not None and s.in_space and s.docked is None and not s.warp:
                here.setdefault((s.sx, s.sy), []).append(s)
        held: set[tuple[int, int]] = set()
        for st in self.bases():
            base, sw = sim.ships.get(st.ship), self.swarms.setdefault(st.id, Swarm())
            if base is None or (st.sx, st.sy) in held:        # (one swarm a sector)
                continue
            held.add((st.sx, st.sy))
            pilots = [p for p in here.get((st.sx, st.sy), ()) if sees(base, p)]
            self._swarm((st.sx, st.sy), sw, pilots)
        for sid in [k for k in self.swarms if k not in sim.book.stations]:
            self.strays |= self.swarms.pop(sid).ids
        for i in list(self.strays):
            if i not in sim.ships or not sim.ships[i].hostile:
                self.strays.discard(i)
                self._recall((i,))

    def _swarm(self, at: tuple[int, int], sw: Swarm, pilots: list[Ship]) -> None:
        sim, now = self.sim, self.sim.ticks
        had = bool(sw.ids)
        sw.ids = {i for i in sw.ids if (o := sim.ships.get(i)) is not None and not o.destroyed}
        if not pilots:
            if now - sw.seen >= SWARM_RESET:
                self._recall(sw.ids)
                sw.ids, sw.due, sw.spent = set(), 0, False
            return
        sw.seen = now
        if sw.ids:
            for i in sw.ids:
                o = sim.ships[i]
                o.awake = True
                d, p = min(((sim.dist(o, p), p) for p in pilots), key=lambda x: x[0])
                if d > SWARM_LEASH:
                    o.sx, o.sy, o.pos = p.sx, p.sy, self._around(p.pos, SWARM_R)
                    o.vel, o.ref, o.waypoint = p.vel, -2, None
                    o.post = (o.sx, o.sy, o.pos)
                o.hostile |= {p.id for p in pilots}
            return
        if not sw.due or had:
            sw.due = now + (SWARM_AGAIN if had else SWARM_FIRST)
            return
        if now < sw.due:
            return
        sw.due = 0
        crafts = self.fleet.take(self.strength(), sim.rng)
        if not crafts:
            sw.due = now + SWARM_AGAIN
            if not sw.spent:
                sw.spent = True
                for p in pilots:
                    sim.send(p.id, P.Msg(P.Channel.ALERT, "Nobody answers their call. They have no ship to spare, "
                                                          "for now."))
            return
        sw.spent = False
        for c in crafts:
            p = sim.rng.choice(pilots)
            o = self._launch(c, *at, self._around(p.pos, SWARM_R), p.pos)
            o.sx, o.sy, o.vel = p.sx, p.sy, p.vel
            o.hostile = {x.id for x in pilots}
            sw.ids.add(o.id)
        self.save()
        n = len(sw.ids)
        for p in pilots:
            sim.send(p.id, P.Msg(P.Channel.ALERT, f"{n} {SHIFTER} ship{'' if n == 1 else 's'} out of nowhere: "
                                                  "this is their space!"))

    def station_gone(self, st: SN.Station, killer: int) -> None:
        """A station was destroyed: one of theirs, or the one they raid."""
        sim = self.sim
        if st.faction == FACTION:
            fighters = self._fighters(st, killer)
            if st.id in self.first:
                self.first.remove(st.id)
                self._capture_original(st, fighters)
            else:
                self._capture_converted(st, fighters)
            self.save()
            return
        r = self.raid
        if r is None or r["station"] != st.id:
            return
        if r["state"] != "fight" or killer in sim.players:
            self._raid_over(None)
            return
        r["state"], r["until"] = "hold", self.clock() + REBUILD
        r["where"] = [st.sx, st.sy, list(st.pos)]
        self.save()
        sim.announce(f"{st.name} in sector {st.sx},{st.sy} has fallen to the Time-shifters. They rebuild it as "
                     f"their own in {REBUILD / MINUTE:.0f} minutes, unless its guard is destroyed!", "invasion")

    def _win(self) -> None:
        sim = self.sim
        for st in self.bases():            # those they had taken
            SN.collapse(sim, st)
        for sw in self.swarms.values():
            self.strays |= sw.ids
        self._recall(self.strays)
        self.swarms, self.strays = {}, set()
        self._withdraw()
        self.fleet = FL.Fleet()
        self.phase, self.at, self.raid = WON, self.clock(), None
        self.until, self.told = self.at + REALITY, 0
        names, self.fought = self.fought, set()
        self.save()
        log.info("the Time-shifters are beaten by %s", ", ".join(sorted(names)))
        sim.announce(WON_TEXT, "invasion")
        sim.announce(HOLE_TEXT, "invasion")
        for pid, p in list(sim.players.items()):
            if p.name.lower() in names:
                names.discard(p.name.lower())
                sim._feat(pid, FEAT)
        for name in sorted(names):
            sim.shared.owe(name, FEAT)

    # ---- the white hole
    def _fade(self, now: float) -> None:
        text = None
        while self.told < len(LAST_DAYS) and self.until - now <= LAST_DAYS[self.told][0]:
            text = LAST_DAYS[self.told][1]
            self.told += 1
        if now >= self.until:
            self.over = True
        elif text:
            self.save()
            self.sim.announce(f"The white hole grows. In {text} it overwrites this reality with a new one.",
                              "invasion")

    def keep(self, on: bool) -> bool:
        """An admin has the white hole wait (on), or start its month anew."""
        if self.phase != WON or on != bool(self.until):
            return False
        self.until, self.told = 0.0 if on else self.clock() + REALITY, 0
        self.save()
        self.sim.announce("The white hole is stable. This reality stays as it is, for now." if on else HOLE_TEXT,
                          "invasion")
        return True

    # ---- raids
    def _prey(self) -> SN.Station | None:
        """A finished station of a pilot's, out where they dare to go."""
        sim, least = self.sim, max(1, RAID_REACH - self.taken)
        got = [st for st in sim.station_ships.values()
               if st.faction != FACTION and st.complete(sim.book.now()) and ring_of(st.sx, st.sy) >= least]
        return sim.rng.choice(sorted(got, key=lambda s: s.id)) if got else None

    def _withdraw(self) -> None:
        self._recall(self.raiders)
        self.raiders = set()

    def _raid_over(self, text: str | None) -> None:
        self._withdraw()
        self.raid = None
        self.next_raid = self.clock() + self.sim.rng.uniform(*RAID_EVERY)
        self.save()
        if text:
            self.sim.announce(text, "invasion")

    def _fighters(self, st: SN.Station, killer: int) -> list[int]:
        sim = self.sim
        out: list[int] = []
        for pid in [killer, *sorted(st.foes), *sorted(st.defenders)]:
            if pid in sim.players and pid not in out:
                out.append(pid)
        return out

    def _capture_roll(self, fighters: list[int], ring: int, is_original: bool) -> tuple[bool, int, int]:
        sim = self.sim
        best_pts = max((sim.players[pid].points.get("combat", 0) for pid in fighters), default=0)
        bonus = min(CAPTURE_BONUS_MAX, best_pts // CAPTURE_BONUS_K)
        threshold = CAPTURE_THRESHOLD_ORIGINAL if is_original else max(36, 50 - ring * 2)
        roll = sim.rng.randint(1, 100)
        return roll + bonus >= threshold, roll + bonus, threshold

    def _capture_original(self, st: SN.Station, fighters: list[int]) -> None:
        sim = self.sim
        success, total, threshold = self._capture_roll(fighters, ring_of(st.sx, st.sy), True)
        if success:
            for pid in fighters:
                if pid in sim.players:
                    sim.players[pid].credits += CAPTURE_REWARD
                    sim.players[pid].credits_dirty = True
            sim.announce(
                f"Sector {st.sx},{st.sy}: {st.name} reclaimed by time! "
                f"{CAPTURE_REWARD // 1000}k credits to all who fought there.",
                "invasion")
            if not self.first and not self.reinforce and self.phase == OPEN:
                self._win()
        else:
            sect = (st.sx, st.sy)
            now = self.clock()
            self.reinforce[sect] = {
                "pos": list(st.pos), "name": st.name,
                "respawn_at": now + CAPTURE_COOLDOWN,
                "next_reinforce": now + REINFORCE_WAIT,
            }
            for pid in fighters:
                if pid in sim.players:
                    sim.send(pid, P.Msg(P.Channel.ALERT,
                        "RETREAT: reinforcements are incoming! 60 seconds to clear the sector."))
            sim.announce(
                f"The capture of {st.name} failed — the Time-shifters are surging back! "
                f"Pilots in sector {st.sx},{st.sy} have {round(REINFORCE_WAIT)} seconds to flee.",
                "invasion")

    def _capture_converted(self, st: SN.Station, fighters: list[int]) -> None:
        sim = self.sim
        success, total, threshold = self._capture_roll(fighters, ring_of(st.sx, st.sy), False)
        if success:
            self.taken = max(0, self.taken - 1)
            sim.announce(
                f"{st.name} in sector {st.sx},{st.sy} recaptured! "
                "The Time-shifters lost that foothold.",
                "invasion")
        else:
            sim.announce(
                f"{st.name} in sector {st.sx},{st.sy} destroyed, but the hold wasn't broken.",
                "invasion")

    def _hold_tick(self, r: dict, now: float) -> None:
        sim = self.sim
        sx, sy = r["where"][0], r["where"][1]
        has_players = any(
            (p := sim.ships.get(pid)) is not None and p.in_space and not p.warp
            and (p.sx, p.sy) == (sx, sy)
            for pid in sim.players
        )
        if has_players:
            r.pop("quiet_since", None)
        elif "quiet_since" not in r:
            r["quiet_since"] = now
        elif now - r["quiet_since"] >= CONVERT_WAIT:
            self._try_convert(r)

    def _try_convert(self, r: dict) -> None:
        sx, sy, pos = r["where"]
        ring = ring_of(sx, sy)
        threshold = max(25, 70 - ring * CONVERT_K)
        roll = self.sim.rng.randint(1, 100)
        if roll >= threshold:
            health = self.sim.rng.uniform(*CONVERT_HEALTH)
            self.taken += 1
            new = self._found(sx, sy, tuple(pos), start_health=health)
            self.sim.book.save(True)
            self._raid_over(
                f"The Time-shifters converted {r['name']}: {new.name}, sector {sx},{sy}, "
                f"battered from the fight.")
        else:
            self._raid_over(
                f"The Time-shifters couldn't hold {r['name']}. Their forces withdrew.")

    def _reinforce_step(self, now: float) -> None:
        sim = self.sim
        for sect in list(self.reinforce):
            r = self.reinforce[sect]
            sx, sy = sect
            players_here = [s for pid in sim.players
                            if (s := sim.ships.get(pid)) is not None
                            and s.in_space and not s.warp and (s.sx, s.sy) == sect]
            if players_here and now >= r["next_reinforce"]:
                self._reinforce_surge(sect, r, players_here, now)
            elif not players_here and now >= r["respawn_at"]:
                self._respawn_original(sect, r)

    def _reinforce_surge(self, sect: tuple[int, int], r: dict,
                         players_here: list, now: float) -> None:
        sim = self.sim
        sx, sy = sect
        r["next_reinforce"] = now + REINFORCE_WAIT
        self.fleet.credits += round(REINFORCE_INCOME * FL.INCOME)
        while self.fleet.buy():
            pass
        to_send = self.fleet.take(3, sim.rng)
        for c in to_send:
            p = sim.rng.choice(players_here)
            o = self._launch(c, sx, sy, self._around(p.pos, SWARM_R), p.pos)
            o.sx, o.sy, o.vel = p.sx, p.sy, p.vel
            o.hostile = {s.id for s in players_here}
            self.strays.add(o.id)
        self.checkpoint()
        n = len(to_send)
        for s in players_here:
            if s.id in sim.players:
                sim.send(s.id, P.Msg(P.Channel.ALERT,
                    f"{n} Time-shifter ship{'' if n == 1 else 's'} surge in! "
                    "Flee or be overwhelmed."))

    def _respawn_original(self, sect: tuple[int, int], r: dict) -> None:
        sim = self.sim
        sx, sy = sect
        health = sim.rng.uniform(*CONVERT_HEALTH)
        new = self._found(sx, sy, tuple(r["pos"]), start_health=health)
        self.first.append(new.id)
        del self.reinforce[sect]
        sim.book.save(True)
        self.save()
        sim.announce(
            f"The Time-shifters have rebuilt {r['name']} in sector {sx},{sy}. "
            "It is damaged. Fight to reclaim it!",
            "invasion")
        if not self.first and not self.reinforce and self.phase == OPEN:
            self._win()

    def _raids(self, now: float) -> None:
        sim, r = self.sim, self.raid
        self.raiders = {i for i in self.raiders if (o := sim.ships.get(i)) is not None and not o.destroyed}
        if r is None:
            if now >= self.next_raid:
                st = self._prey()
                if st is None or len(self.fleet.ready()) < RAID_LEAST:
                    self.next_raid = now + RAID_LATER
                    return
                self.raid = {"state": "coming", "station": st.id, "name": st.name, "ships": [],
                             "at": now + WARNING, "until": 0.0, "where": [st.sx, st.sy, list(st.pos)]}
                self.save()
                sim.announce(f"Time-shifter scouts are headed for {st.name}, sector {st.sx},{st.sy}. They strike "
                             f"in {WARNING / MINUTE:.0f} minutes. Defend it!", "invasion")
                SN.tell_away(sim, st, f"Time-shifters raided {st.name} ({SN._when(sim)}).")
            return
        st = sim.book.stations.get(r["station"])
        if r["state"] == "coming":
            if st is None:
                self._raid_over(None)
            elif now >= r["at"]:
                n = round(len(self.fleet.ready()) * sim.rng.uniform(*RAID_SHARE))
                got = self.fleet.take(max(RAID_LEAST, min(RAID_MOST, n)), sim.rng)
                if not got:
                    self._raid_over(f"The Time-shifters have called off their raid on {st.name}: too few ships.")
                    return
                r["state"], r["until"], r["ships"] = "fight", now + RAID_LASTS, [c.id for c in got]
                self._strike(st.sx, st.sy, sim.ships[st.ship].pos, r)
                self.save()
                n = len(got)
                SN.tell_friends(sim, st, f"{st.name} is under attack by {n} {SHIFTER} ship{'' if n == 1 else 's'}!")
            return
        if not self.raiders:
            if r["state"] == "fight":
                self._raid_over(f"{r['name']} held: the Time-shifter raid is beaten.")
            # hold state with no raiders: fall through to _hold_tick
        elif r["state"] == "fight" and now >= r["until"]:
            self._raid_over(f"{r['name']} held out: the Time-shifters have withdrawn.")
        if self.raid is not None and self.raid.get("state") == "hold":
            self._hold_tick(self.raid, now)

    def _strike(self, sx: int, sy: int, pos, r: dict) -> None:
        for c in [c for c in self.fleet.crafts if c.id in r.get("ships", ())]:
            o = self._launch(c, sx, sy, self._around(pos, RAID_R), pos)
            self.sim._wrap(o)
            o.raid, o.post = int(r["station"]), (sx, sy, pos)
            self.raiders.add(o.id)

    def fly(self, v: Ship) -> None:
        """The step of a ship of the fleet. A raider's: at a pilot close by, else at the station."""
        sim = self.sim
        if v.flee_at:
            return self._flee(v)
        if not v.raid:
            return sim._step_vex(v)
        close = {pid for pid in sim.players if (p := sim.ships.get(pid)) is not None and p.in_space
                 and p.docked is None and not p.warp and sim.near(v, p.sx, p.sy)
                 and sim.dist(v, p) <= RAIDER_SEES and sees(v, p)}
        v.hostile |= close
        st = sim.book.stations.get(v.raid)
        t = sim.ships.get(st.ship) if st is not None else None
        if close or t is None:
            sim._step_vex(v)
            return
        sim._step_power(v)
        sim._reload(v)
        v.hostile.clear()
        v.target = t.id
        sim._vex_dogfight(v, t, sim.dist(v, t))


    def _flee(self, v: Ship) -> None:
        """Hurt: straight away from whoever it fought, guns silent."""
        sim = self.sim
        sim._step_power(v)
        t = sim.ships.get(v.target)
        away = V.mul(sim.rel(v, t), -1.0) if t is not None and sim.near(v, t.sx, t.sy) else v.frame.fwd
        v.set_speed = FLEE_SPEED * v.pace
        sim._steer(v, V.norm(away, v.frame.fwd))


__all__ = ["COUNTDOWN", "Endgame", "FACTION", "FEAT", "FELL_TEXT", "OVER_TEXT", "SHIFTER", "SHIFTERS"]
