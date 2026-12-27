"""Planet missions ("errands" in the code: Sim.assign_mission is the patrol).

Every planet has OFFERS jobs a day, drawn from the 16 KINDS by the date, the
planet and what its sector has to work with, the same for every pilot. A pilot
in orbit takes one from the Missions screen (panel.py), and flies one at a time
beside their patrol. Each has their own copy: nobody is locked out. Giving one
up costs nothing but the rest of that planet's jobs for the day.

A job is an Errand: plain data, saved with the pilot (Errand.to_json). The ships
that belong to it (raiders, a freighter, a wreck) are not saved: they are the
Scene, put back when the pilot is there again. All of it happens round the pilot
where the job is, so there is nothing to search for: a scene opens when they are
AT the place, out of warp and slow (`_there`).

Pay follows the work (`_pay`): the way there and back, what is fought (by the
strength of the hostiles there), and the risk; and, as all pay does, it grows
with the ring (sim.ring_pay). Hostiles pay their usual bounty besides. A few pay in
intel instead (clues.py), one a day for each pilot.
"""
from __future__ import annotations

import datetime
import math
import random
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING

from . import clues as CU
from . import cloak as CL
from . import gas as GA
from . import protocol as P
from . import temper as TE
from . import vec as V
from .clock import ticks
from .galaxy import LS, SHIFTED, danger, mix32
from .protocol import BodyKind, Channel, ContactKind, CreditReason
from .ships import C, ITEMS, TEMPLATES, ItemId, PartId, cargo_kg

if TYPE_CHECKING:                                   # pragma: no cover
    from .galaxy import SectorInfo
    from .sim import PlayerState, Ship, Sim

OFFERS = 3
SMALLEST = 1_000e3             # m: a planet or moon smaller than this has nobody to ask
AT_R = 6.0                     # planet radii: there (orbit range)
AT_POINT = 60_000.0            # m from the arrival point: there, for what is not a planet
AT_SPEED = 5_000.0             # m/s: slow enough for a scene to open
LEFT_R = 250_000.0             # m from where a scene opened: the pilot has left it
SCENE_R = (9_000.0, 13_000.0)  # m from the pilot: where its ships come from
PROP_R = (12_000.0, 20_000.0)  # ... and where a wreck or a drifting ship is
PICKUP_R = 3_000.0             # m: close enough to take something aboard (an intercept stops at 2.5 km)
PICKUP_SPEED = 100.0           # m/s relative to it
PICKUP_S = 10                  # s it takes
CRATE = int(ItemId.FREIGHT)
WAVES = 3
WAVE_SHIPS = (1, 2, 3)         # a raid: ships in each wave ...
WAVE_LEVEL = (0.8, 1.0, 1.25)  # ... and how strong, times the hostiles there
WAVE_GAP = 25                  # s before the first, and between them
RAID_BONUS = 0.6               # beating all of them pays this share of their pay more
RECON_R = 60_000.0             # m from a hostile post: close enough to read it
STAR_SHARE = 0.27              # of the way out to where its light starts to heat a ship
SHADOW_R = 15_000.0            # m: a raider goes for the pilot this close, else for the freighter
FREIGHTER = 2.5                # its hull, times a Courier's and times the hostiles' level
SLOT_R = 400.0                 # m from the pilot: where an escorted freighter flies
CR_MIN = 350                   # cr a minute of flying, at the reference ship's pace (warp 2)
PACE = 4.0 * C
PUSH_S = 2                     # the Missions screen is kept up to date this often


@dataclass(frozen=True)
class Kind:
    title: str
    lines: tuple[str, ...]     # what the planet says: {place}, {goods}, {n}, {foe}, {time}
    fight: bool = False


# {place}: where; {n}: how many / how much; {goods}; {foe}: the hostiles there; {who}: a name
KINDS: dict[str, Kind] = {
    "collect": Kind("Gas run", (
        "Our reactors run low. Bring {n} kg of {goods}.", "Winter is coming down here: {n} kg of {goods}, please.",
        "The refinery has stopped. We need {n} kg of {goods}.")),
    "supply": Kind("Supplies", (
        "We are rebuilding a dome. Bring {n} {goods}.", "The shipyard is out of stock: {n} {goods}.",
        "A mine shaft gave way. {n} {goods} would shore it up.")),
    "freight": Kind("Freight", (
        "Take {n} crates of {goods} to {place}.", "{place} has paid for {n} crates of {goods}. Deliver them.",
        "{n} crates of {goods} have waited weeks for a ship to {place}.")),
    "courier": Kind("Urgent delivery", (
        "{goods} for {place}, and fast: {time}.", "People at {place} are waiting for {goods}. {time}.",
        "{place} needs {goods} within {time}.")),
    "survey": Kind("Survey", (
        "Map {place} for us: {n} s in orbit there.", "Our charts of {place} are old. Orbit it for {n} s.",
        "Something shook {place}. Watch it from orbit for {n} s.")),
    "tour": Kind("Relay tour", (
        "Reset our relays at {place}.", "Drop a beacon at each of these: {place}.",
        "Fly the old mail route: {place}.")),
    "race": Kind("Time trial", (
        "The record to {place} is {time}. Beat it.", "A bet: you cannot reach {place} within {time}.",
        "Our racing club dares you: {place} in {time}.")),
    "hunt": Kind("Hunt", (
        "The {foe} take our haulers. Destroy {n} in this sector.", "Make the lanes safe: {n} {foe} fewer.",
        "We pay for {foe} wrecks. {n} will do."), True),
    "bounty": Kind("Bounty", (
        "{who} is hiding at {place}. End it.", "{who} burned a colony ship. Last seen at {place}.",
        "Wanted, at {place}: {who}. It will not come quietly."), True),
    "strike": Kind("Convoy strike", (
        "A {foe} supply hauler stops at {place}. Destroy it.", "Cut their supplies: a hauler, at {place}.",
        "A {foe} hauler with our ore aboard is at {place}."), True),
    "defend": Kind("Hold off a raid", (
        "They are coming, {n} waves of them. Hold the orbit.", "A raid is on its way. Stand with us for {n} waves.",
        "We have no fleet. Keep {n} waves of {foe} off us."), True),
    "escort": Kind("Escort", (
        "See our freighter safely to {place}.", "The last hauler to {place} never came. Fly with this one.",
        "{who} will not leave for {place} without an escort."), True),
    "rescue": Kind("Rescue", (
        "A ship drifts near {place}. Air for {time}.", "Distress call from {place}. They have {time}.",
        "{who} is adrift near {place}: {time} of air."), True),
    "salvage": Kind("Salvage", (
        "A wreck at {place} has {n} crates of ours. Get them.", "Bring back {n} crates from the wreck at {place}.",
        "We lost a hauler at {place}. {n} crates were aboard."), True),
    "recon": Kind("Reconnaissance", (
        "Watch the {foe} post at {place} for {n} s. Do not fire.", "Count them at {place}: {n} s, guns cold.",
        "What do the {foe} want at {place}? Look for {n} s.")),
    "star": Kind("Star reading", (
        "Read the {place}: {n} s within {ls} ls of it.", "Our probes melt. Hold {n} s, {ls} ls from the {place}.",
        "A flare is due. Measure the {place} from {ls} ls, {n} s.")),
}
assert len(KINDS) == 16

GOODS = ("seed stock", "machine parts", "ice drills", "field rations", "water filters", "school books", "bearings",
         "solar film", "pump valves", "medical beds", "soil", "winter coats", "fibre reels", "tools", "coffee")
URGENT = ("vaccine", "a donor heart", "reactor seals", "burn gel", "antidote", "blood plasma", "a surgeon's kit",
          "oxygen candles", "insulin")
ACES = ("Red Maw", "Old Thresher", "The Tallyman", "Cinder", "Hollow Jack", "Mother Rust", "Nine Lives", "The Butcher",
        "Grim Tide", "Scalder", "Black Kettle", "Widowmaker", "The Bailiff", "Longtooth", "Ashmouth", "Quiet Tom")
HAULERS = ("Patience", "Second Wind", "Marigold", "Long Haul", "Dorothea", "Even Keel", "Good Hope", "Blue Mule",
           "Perseverance", "Sparrow", "Tin Lizzie", "Homeward")
ALLOYS = ((ItemId.STEEL, "steel plates", (12, 30)), (ItemId.TITANIUM, "titanium plates", (6, 16)))


@dataclass
class Errand:
    kind: str
    sx: int
    sy: int
    giver: int                 # the planet that gave it
    place: int                 # ... and where it is to be done (a body of the same sector)
    pay: int                   # all of it, for the whole job
    n: int = 0                 # how many, how much, or how long (s)
    level: float = 1.0         # the hostiles': spawn_vex
    might: float = 1.0
    item: int = 0              # what to bring
    goods: str = ""
    who: str = ""
    line: int = 0              # which of the kind's lines
    limit: int = 0             # s from taking it (0: none)
    stops: list[int] = field(default_factory=list)      # tour: still to visit
    reach: float = 0.0         # star: m from it
    intel: bool = False        # pays a clue instead (an offer: to whom it may, Errands.in_intel)
    # under way
    done: float = 0.0          # of n
    left: float = 0.0          # s of the limit
    stage: int = 0             # 0 going there, 1 done there: bring it back (raid: the wave)
    span: float = 0.0          # escort: m to go when it set out

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, d, sim: Sim) -> Errand | None:
        """A saved errand, if it still makes sense in this world."""
        def num(v, lo, hi):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:   # (nan too)
                raise ValueError(v)
            return v
        try:
            whole = {k: int(num(d[k], lo, hi)) for k, lo, hi in (
                ("sx", 0, 255), ("sy", 0, 255), ("giver", 0, 255), ("place", 0, 255), ("pay", 0, 10_000_000),
                ("n", 0, 100_000), ("item", 0, 255), ("line", 0, 255), ("limit", 0, 1_000_000), ("stage", 0, 1_000))}
            real = {k: float(num(d[k], 0.0, 1e15)) for k in ("level", "might", "reach", "done", "left", "span")}
            e = cls(kind=d["kind"], goods=str(d["goods"])[:24], who=str(d["who"])[:16],
                    stops=[int(num(i, 0, 255)) for i in d["stops"]], intel=d.get("intel") is True, **whole, **real)
            if e.kind not in KINDS or not sim.galaxy.valid(e.sx, e.sy) or e.item and e.item not in ITEMS:
                return None
            info = sim.galaxy.sector(e.sx, e.sy)
            if any(i >= len(info.bodies) for i in (e.giver, e.place, *e.stops)) or not _asks(info, e.giver) \
                    or e.kind == "defend" and e.stage > WAVES:
                return None
            return e
        except (KeyError, TypeError, ValueError):
            return None


@dataclass
class Scene:
    """What there is of a pilot's errand in space now."""
    foes: set[int] = field(default_factory=set)
    prop: int = 0              # the freighter, the wreck, the ship adrift
    prey: int = 0              # strike: the hauler; bounty: the ace
    at: tuple | None = None    # (sector, body ridden, m from it): where it opened
    wait: float = 0.0          # s to the next wave, or that something has been aboard
    trap: bool = False         # escort: held out of warp until the raiders are gone
    sprung: bool = False       # ... it has been, once
    met: bool = False          # ... and they have been fought at the far end
    hull: object = None        # the freighter's, while it is at warp


def _asks(info: SectorInfo, i: int) -> bool:
    """Has this body jobs to give?"""
    from .sim import BOSSES, MISSION_EXCLUDE
    b = info.bodies[i]
    return (b.kind == BodyKind.PLANET and b.radius >= SMALLEST and b.name not in MISSION_EXCLUDE
            and all(b.name != x.body or not b.name for x in BOSSES))


def givers(info: SectorInfo) -> list[int]:
    return [i for i in range(len(info.bodies)) if _asks(info, i)]


def apart(info: SectorInfo, a: int, b: int) -> float:
    """About how far apart two bodies are, wherever on their orbits they are now
    (what a job is worth must not change with the date the server started)."""
    def up(i: int) -> list[tuple[int, float]]:
        out = []
        while True:
            x = info.bodies[i]
            if x.parent < 0:
                return out + [(i, V.length(x.pos))]
            if x.dist <= 0:
                return out + [(i, 0.0)]
            out.append((i, x.dist))
            i = x.parent
    if a == b:
        return 0.0
    ua, ub = up(a), up(b)
    if b in [i for i, _ in ua]:
        return sum(d for _, d in ua[:[i for i, _ in ua].index(b)])
    if a in [i for i, _ in ub]:
        return apart(info, b, a)
    while len(ua) > 1 and len(ub) > 1 and ua[-1][0] == ub[-1][0]:     # (what they both go round)
        ua.pop()
        ub.pop()
    return math.hypot(sum(d for _, d in ua), sum(d for _, d in ub))


def _clock(s: float) -> str:
    s = max(0, int(s))
    return f"{s // 60}:{s % 60:02d}"


def _minutes(s: float) -> str:
    return f"{max(1, round(s / 60))} min"


class Errands:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self.scenes: dict[int, Scene] = {}             # pilot -> theirs
        self._day: tuple[str, dict] = ("", {})         # the offers made today, by planet
        self._shown: dict[int, bytes] = {}             # the Missions screen as last sent

    # ---------------------------------------------------------------- the offers
    def today(self) -> str:
        return datetime.date.fromtimestamp(self.sim.book.now()).isoformat()

    def strength(self, info: SectorInfo, i: int) -> tuple[float, float]:
        """(level, might) of the hostiles about body i: its post's, else the
        nearest post's, else what the sector's place on the map makes them."""
        if info.garrisons:
            g = min(info.garrisons, key=lambda g: apart(info, g.body, i))
            return g.level, g.might
        return danger(info.sx, info.sy, info.bodies[i].pos)

    def offers(self, sx: int, sy: int, i: int) -> list[Errand]:
        """The jobs planet i has today, the same for everyone."""
        day = self.today()
        if self._day[0] != day:
            self._day = (day, {})
        made = self._day[1]
        if (sx, sy, i) not in made:
            info = self.sim.galaxy.sector(sx, sy)
            made[sx, sy, i] = []
            if _asks(info, i):
                rng = random.Random(mix32(info.seed16, i, sx, sy, datetime.date.fromisoformat(day).toordinal()))
                kinds = list(KINDS)
                rng.shuffle(kinds)
                for kind in kinds:
                    e = self._make(rng, info, i, kind)
                    if e is not None:
                        # (dice of its own: which jobs there are does not hang on it)
                        e.intel = mix32(info.seed16, i, sx, sy, datetime.date.fromisoformat(day).toordinal(),
                                        len(made[sx, sy, i]), 0x1A7E1) / 2 ** 32 < CU.CHANCE
                        made[sx, sy, i].append(e)
                    if len(made[sx, sy, i]) == OFFERS:
                        break
        return made[sx, sy, i]

    def open_offers(self, st: PlayerState, sx: int, sy: int, i: int) -> list[Errand]:
        """... less those this pilot has had."""
        self._new_day(st)
        return [e for k, e in enumerate(self.offers(sx, sy, i)) if f"{sx},{sy},{i},{k}" not in st.errands_had]

    def in_intel(self, st: PlayerState, e: Errand) -> bool:
        """Does this offer pay this pilot in intel?"""
        return e.intel and st.clue_day != self.today() and CU.any_left(self.sim, st, e.sx, e.sy)

    def reward(self, st: PlayerState, e: Errand) -> str:
        """What an offer pays this pilot, or the mission they are on, in a word."""
        return "Intel" if (e.intel if e is st.errand else self.in_intel(st, e)) else f"{e.pay:,} cr"

    def _new_day(self, st: PlayerState) -> None:
        if st.errands_day != self.today():
            st.errands_day, st.errands_had = self.today(), set()

    def _make(self, rng: random.Random, info: SectorInfo, i: int, kind: str) -> Errand | None:
        """A job of this kind for planet i, or None where there is no call for it."""
        bodies = info.bodies

        def far(k: int) -> float:
            return apart(info, k, i)
        worlds = sorted((k for k in range(len(bodies)) if k != i and _asks(info, k)), key=far)
        places = worlds + [k for k, b in enumerate(bodies) if b.kind == BodyKind.ASTEROIDS and not self._wild(info, k)]
        posts = [g.body for g in info.garrisons if _asks(info, g.body) or bodies[g.body].kind != BodyKind.PLANET]
        near = worlds[:max(3, len(worlds) * 2 // 3)]          # (mostly not the far side of the system)
        e = Errand(kind, info.sx, info.sy, i, i, 0, line=rng.randrange(len(KINDS[kind].lines)))
        if kind == "collect":
            got = {GA.gas_of(info, b) for k, b in enumerate(bodies) if k != i} & {ItemId.HELIUM3, ItemId.DEUTERIUM}
            got.discard(GA.gas_of(info, bodies[i]))
            if not got:
                return None
            e.item = int(rng.choice(sorted(got)))
            e.n, e.goods = 10 * rng.randint(2, 6), ITEMS[e.item].name.lower()
            e.place = min((k for k, b in enumerate(bodies) if k != i and GA.gas_of(info, b) == e.item), key=far)
        elif kind == "supply":
            item, e.goods, span = rng.choice(ALLOYS)
            e.item, e.n = int(item), rng.randint(*span)
        elif kind in ("freight", "courier", "race", "survey", "escort"):
            if not near:
                return None
            e.place = rng.choice(near)
            if kind == "freight":
                e.item, e.n, e.goods = CRATE, rng.randint(3, 12), rng.choice(GOODS)
            elif kind == "courier":
                e.goods = rng.choice(URGENT)
            elif kind == "survey":
                e.n = 30 * rng.randint(2, 6)
            elif kind == "escort":
                e.who = rng.choice(HAULERS)
        elif kind == "tour":
            if len(near) < 3:
                return None
            e.stops = rng.sample(near, min(len(near), rng.randint(3, 4)))
            e.place, e.n = e.stops[0], len(e.stops)
        elif kind == "hunt":
            if not posts:
                return None
            e.place, e.n = min(posts, key=far), rng.randint(2, 4)
        elif kind == "recon":
            if not posts:
                return None
            e.place, e.n = rng.choice(posts), 15 * rng.randint(3, 6)
        elif kind in ("bounty", "strike", "rescue"):
            if not near:
                return None
            e.place = rng.choice(near)
            e.who = rng.choice(ACES if kind == "bounty" else HAULERS)
        elif kind == "salvage":
            if not places:
                return None
            fields = [k for k in places if bodies[k].kind == BodyKind.ASTEROIDS]
            e.place = rng.choice(fields or near)
            e.item, e.n, e.who = CRATE, rng.randint(3, 9), rng.choice(HAULERS)
        elif kind == "star":
            stars = [k for k, b in enumerate(bodies) if b.kind == BodyKind.STAR and b.lum > 0]
            from . import physics as PH
            if not stars:
                return None
            e.place = min(stars, key=far)
            b = bodies[e.place]
            e.reach = PH.hot_radius(b.lum) * rng.uniform(STAR_SHARE, 2 * STAR_SHARE)
            if e.reach < max(4 * b.radius, 2 * LS):
                return None                                # (a dim one: it would have to be touched)
            e.n = 15 * rng.randint(3, 6)
        e.level, e.might = self.strength(info, e.place)
        e.pay = self._pay(info, e)
        return e

    @staticmethod
    def _wild(info: SectorInfo, k: int) -> bool:
        """A gas cloud's name (gas.gas_of): no rocks and no wreck in it."""
        return info.bodies[k].name.endswith(" cloud")

    def _pay(self, info: SectorInfo, e: Errand) -> int:
        from .sim import BOSSES, ring_pay
        bodies = info.bodies
        legs = [e.giver, *(e.stops or [e.place])]
        way = sum(apart(info, a, b) for a, b in zip(legs, legs[1:]))
        if e.kind in ("collect", "rescue", "salvage"):
            way *= 2                                       # and back
        minutes = 2.0 * (len(legs) - 1) + min(20.0, way / PACE / 60.0)
        foe = 1500.0 * e.level * e.might                   # a hostile there: as a patrol pays
        extra = {
            "collect": lambda: ITEMS[e.item].price * e.n * 2.5 + 20.0 * e.n,
            "supply": lambda: ITEMS[e.item].price * e.n * 1.6 + 1000,
            "freight": lambda: 150.0 * e.n,
            "courier": lambda: 1500.0,
            "survey": lambda: 10.0 * e.n,
            "tour": lambda: 600.0 * len(e.stops),
            "race": lambda: 3000.0,
            "hunt": lambda: foe * e.n,
            "bounty": lambda: foe * 3.5 + 1500,
            "strike": lambda: foe * 3.0 + 1500,
            "defend": lambda: foe * sum(a * b for a, b in zip(WAVE_SHIPS, WAVE_LEVEL)) * (1.0 + RAID_BONUS),
            "escort": lambda: foe * 3.5 + 1500,
            "rescue": lambda: foe + 3000,
            "salvage": lambda: foe * 1.5 + 200.0 * e.n,
            "recon": lambda: foe * 0.75 + 20.0 * e.n,
            "star": lambda: 5000.0 + 25.0 * e.n,
        }[e.kind]()
        if any(b.body and b.body == bodies[e.place].name for b in BOSSES):
            extra += 6000                                  # (somebody lives there)
        return round((CR_MIN * minutes + extra) * ring_pay(e.sx, e.sy) / 50) * 50

    def eta(self, s: Ship, d: float) -> float:
        """Seconds the autopilot takes this ship over d metres, about."""
        top = self.sim.warp_rating(s)
        w = min(top, self.sim.sustainable_warp(s) or top - 0.6)
        pace = 2.0 ** w * C if w >= 1.0 else max(1.0, self.sim.sublight_rating(s))
        return 110.0 + d / pace

    def limit(self, s: Ship, e: Errand) -> int:
        """How long the pilot has, in the ship they fly now."""
        info = self.sim.galaxy.sector(e.sx, e.sy)
        where = self.sim.where(e.sx, e.sy)
        t = self.eta(s, V.dist(where[e.giver], where[e.place]) + info.bodies[e.place].radius)
        k = {"race": 1.25, "courier": 1.7, "rescue": 2.0}.get(e.kind)
        return 0 if k is None else 10 * math.ceil((t * k + 30) / 10)

    # ---------------------------------------------------------------- what is said
    def foe(self, e: Errand) -> str:
        return "Time-shifters" if self.sim.galaxy.sector(e.sx, e.sy).env == SHIFTED else "Vex"

    def name(self, e: Errand, i: int) -> str:
        from .sim import body_name
        return body_name(self.sim.galaxy.sector(e.sx, e.sy), i)

    def says(self, e: Errand, s: Ship | None = None) -> str:
        limit = e.limit or (self.limit(s, e) if s is not None else 0)
        place = ", ".join(self.name(e, i) for i in e.stops) if e.kind == "tour" else self.name(e, e.place)
        return KINDS[e.kind].lines[e.line % len(KINDS[e.kind].lines)].format(
            n=WAVES if e.kind == "defend" else e.n, place=place, goods=e.goods, foe=self.foe(e), who=e.who,
            time=_clock(limit), ls=round(e.reach / LS))

    def rating(self, e: Errand) -> str:
        """How hard, in a word: by what is fought there, else by the time and the heat."""
        x = e.level * e.might * {"hunt": 1.0, "bounty": 1.8, "strike": 1.5, "defend": 2.4, "escort": 1.6,
                                 "rescue": 0.7, "salvage": 1.0, "recon": 0.8}.get(e.kind, 0.0)
        x = max(x, {"race": 0.9, "courier": 0.6, "star": 1.5}.get(e.kind, 0.2))
        return next((w for top, w in ((0.5, "Easy"), (1.3, "Fair"), (2.6, "Hard"), (5.0, "Severe")) if x < top), "Deadly")

    def progress(self, e: Errand, pid: int = 0) -> str:
        """Where it stands, in a few words."""
        c = self.scenes.get(pid, Scene())
        home = self.name(e, e.giver)
        if e.kind in ("collect", "supply"):
            s = self.sim.ships.get(pid)
            return f"{min(e.n, s.cargo.get(e.item, 0)) if s is not None else 0}/{e.n} aboard, for {home}"
        if e.kind in ("rescue", "salvage"):
            return f"Bring it to {home}" if e.stage else f"Go to {self.name(e, e.place)}"
        if e.kind in ("survey", "recon", "star"):
            return f"{int(e.done)}/{e.n} s at {self.name(e, e.place)}"
        if e.kind == "hunt":
            return f"{int(e.done)}/{e.n} destroyed"
        if e.kind == "tour":
            return f"{e.n - len(e.stops)}/{e.n} visited"
        if e.kind == "defend":
            return f"Wave {min(WAVES, e.stage + 1)}/{WAVES}" + (
                f" in {max(1, int(c.wait))} s" if not c.foes else f": {len(c.foes)} left")
        if e.kind == "escort" and c.foes:
            return f"Raiders: {len(c.foes)} left"
        return f"Go to {self.name(e, e.place)}"

    def _tell(self, pid: int, text: str, alert: bool = False) -> None:
        self.sim.send(pid, P.Msg(Channel.ALERT if alert else Channel.MISSION, text))

    # ---------------------------------------------------------------- taking and leaving
    def orbiting(self, s: Ship | None) -> int | None:
        """The planet with jobs that s is in orbit of."""
        if s is None or s.orbit is None or s.docked is not None or s.destroyed:
            return None
        return s.orbit.body if _asks(self.sim.galaxy.sector(s.sx, s.sy), s.orbit.body) else None

    def take(self, pid: int, offer: Errand) -> str:
        """Take a job the planet below offers. Returns the note to show ("!": refused)."""
        sim, s, st = self.sim, self.sim.ships.get(pid), self.sim.players[pid]
        i = self.orbiting(s)
        if i is None or (offer.sx, offer.sy, offer.giver) != (s.sx, s.sy, i):
            return "!Orbit the planet first."
        if st.errand is not None:
            return "!One planet mission at a time."
        if not any(x is offer for x in self.open_offers(st, s.sx, s.sy, i)):
            return "!That one is gone."
        if TY_peace(s, offer) and offer.kind == "hunt":
            return "!They are your friends."
        if offer.kind == "freight" and cargo_kg(s.cargo) + offer.n * ITEMS[CRATE].mass_kg > sim.hold_capacity(s):
            return f"!The hold needs room for {offer.n * ITEMS[CRATE].mass_kg:,} kg."
        e = Errand(**{**asdict(offer), "limit": self.limit(s, offer), "intel": self.in_intel(st, offer)})
        if e.intel:
            st.clue_day = self.today()
        e.left = float(e.limit)
        st.errands_had.add(f"{s.sx},{s.sy},{i},{next(k for k, x in enumerate(self.offers(s.sx, s.sy, i)) if x is offer)}")
        st.errand, st.record_dirty = e, True
        self._end_scene(pid)
        if e.kind == "freight":
            s.cargo[CRATE] = s.cargo.get(CRATE, 0) + e.n
            sim._cargo_changed(s)
        if e.kind == "escort":
            e.span = V.dist(s.pos, sim.where(e.sx, e.sy)[e.place])
        self._tell(pid, f"{KINDS[e.kind].title.upper()}: {self.says(e)} {self.reward(st, e)}.")
        return f"Taken: {KINDS[e.kind].title.lower()}, {self.reward(st, e)}."

    def give_up(self, pid: int) -> str:
        """Costs nothing, but the planet's other jobs for the day."""
        st = self.sim.players[pid]
        e = st.errand
        if e is None:
            return "!No planet mission to give up."
        self._new_day(st)
        st.errands_had |= {f"{e.sx},{e.sy},{e.giver},{k}" for k in range(OFFERS)}
        self._drop(pid)
        return f"Given up. {self.name(e, e.giver)} has no more for you today."[:52]

    def course(self, pid: int) -> str:
        """Set the autopilot for the next place of the pilot's errand (or for the
        ship to meet there, once it shows)."""
        sim, s, e = self.sim, self.sim.ships[pid], self.sim.players[pid].errand
        c = self.scenes.get(pid)
        o = sim.ships.get(c.prop or c.prey) if c is not None and not (e.kind == "escort") else None
        if o is not None and e.stage == 0:
            return f"Course set: {o.name}." if sim.set_target(pid, o.id, intercept=True) else "!Out of range."
        to = self.goal(s, e)
        if s.orbit is not None and (s.sx, s.sy, s.orbit.body) == (e.sx, e.sy, to):
            return "You are there."
        if e.kind == "star" and to == e.place:
            self._star_course(s, e)
            return f"Course set: {self.name(e, to)}."
        return f"Course set: {self.name(e, to)}." if sim.set_course(pid, e.sx, e.sy, to) else "!Course refused."

    def _star_course(self, s: Ship, e: Errand) -> None:
        """Closer than the autopilot stops at a star by itself: just inside the reach asked for."""
        from .sim import Course
        self.sim.set_course(s.id, e.sx, e.sy, e.place)
        if s.course is not None:
            s.course = Course(e.sx, e.sy, e.place, s.course.pos, e.reach * 0.92)

    def goal(self, s: Ship, e: Errand) -> int:
        """The body to go to next."""
        info, here = self.sim.galaxy.sector(e.sx, e.sy), (s.sx, s.sy) == (e.sx, e.sy)

        def nearest(ks: list[int]) -> int:
            where = self.sim.where(e.sx, e.sy)
            return min(ks, key=lambda k: V.dist(where[k], s.pos)) if here else ks[0]
        if e.kind in ("collect", "supply"):
            if s.cargo.get(e.item, 0) >= e.n:
                return e.giver
            shops = [k for k, b in enumerate(info.bodies) if b.kind == BodyKind.STATION]
            return e.place if e.kind == "collect" else nearest(shops) if shops else e.giver
        if e.kind == "hunt":                               # a post with somebody left at it
            posts = [g.body for g in info.garrisons if (e.sx, e.sy, g.body) not in self.sim.posts
                     or self.sim._garrison_alive((e.sx, e.sy, g.body))]
            return nearest(posts) if posts else e.place
        if e.kind in ("rescue", "salvage") and e.stage:
            return e.giver
        if e.kind == "tour" and e.stops:
            return nearest(e.stops)
        return e.place

    # ---------------------------------------------------------------- its end
    def _drop(self, pid: int) -> None:
        """The pilot has no errand any more; its crates go with it."""
        st, s = self.sim.players[pid], self.sim.ships.get(pid)
        e, st.errand, st.record_dirty = st.errand, None, True
        self._end_scene(pid)
        if e is not None and e.item == CRATE and s is not None and s.cargo.pop(CRATE, 0):
            self.sim._cargo_changed(s)

    def finish(self, pid: int, text: str = "") -> None:
        st = self.sim.players[pid]
        e = st.errand
        self._drop(pid)
        if e.intel and (clue := CU.draw(self.sim, st, e.sx, e.sy)) is not None:
            return self._intel(pid, st, e, clue)
        self.sim.pay(pid, e.pay, CreditReason.MISSION,
                     f"{KINDS[e.kind].title.upper()} COMPLETE: {text}{e.pay:,} cr from {self.name(e, e.giver)}.")

    def _intel(self, pid: int, st: PlayerState, e: Errand, clue: int) -> None:
        """Paid with a clue: it is on their PDA."""
        from . import panel as PN
        st.clues.append(clue)
        st.record_dirty = True
        what, of, _ = CU.title(self.sim, clue)
        self._tell(pid, f"{KINDS[e.kind].title.upper()} COMPLETE. Intel: {of}, {what.lower()}. Map, PDA page.")
        if st.ui is not None and st.ui.panel == P.PanelId.PDA:
            st.ui.sel = 0
            self.sim.send(pid, PN.build(self.sim, pid))

    def fail(self, pid: int, why: str) -> None:
        e = self.sim.players[pid].errand
        self._drop(pid)
        self._tell(pid, f"{KINDS[e.kind].title.upper()} FAILED: {why}", alert=True)

    def wave_pay(self, e: Errand, waves: int) -> int:
        """What the first `waves` waves of a raid are worth (all: less the bonus)."""
        each = [a * b for a, b in zip(WAVE_SHIPS, WAVE_LEVEL)]
        return round(e.pay / (1.0 + RAID_BONUS) * sum(each[:waves]) / sum(each) / 50) * 50

    def _raid_ends(self, pid: int, why: str) -> None:
        """Before its last wave was beaten: the waves that were are paid for."""
        e = self.sim.players[pid].errand
        amount = self.wave_pay(e, e.stage)
        if not amount:
            return self.fail(pid, why)
        self._drop(pid)
        self.sim.pay(pid, amount, CreditReason.MISSION, f"RAID OVER: {why} {amount:,} cr for "
                                                        f"{e.stage} wave{'s' if e.stage > 1 else ''} beaten.")

    # ---------------------------------------------------------------- what the world tells it
    def killed(self, pid: int, v: Ship) -> None:
        """A pilot has destroyed a hostile."""
        st = self.sim.players.get(pid)
        e = st.errand if st is not None else None
        if e is not None and e.kind == "hunt" and (v.sx, v.sy) == (e.sx, e.sy):
            e.done += 1
            st.record_dirty = True
            if e.done >= e.n:
                self.finish(pid)
            else:
                self._tell(pid, f"Hunt: {int(e.done)}/{e.n} destroyed.")

    def down(self, v: Ship) -> bool:
        """A ship of an errand is destroyed. True: that is all there is to it (no
        bounty: it was not a hostile)."""
        c = self.scenes.get(v.errand)
        if c is None:
            return bool(v.ally)
        c.foes.discard(v.id)
        e = self.sim.players[v.errand].errand if v.errand in self.sim.players else None
        if c.prop == v.id:
            c.prop = 0
            if e is not None and (e.kind == "escort" or e.stage == 0):
                self.fail(v.errand, f"{v.name} was lost.")
        elif c.prey == v.id:
            c.prey = 0
            if e is not None:
                self.finish(v.errand)              # (whoever did it)
        return bool(v.ally)

    def pilot_down(self, pid: int) -> None:
        """A pilot's ship is destroyed, its hold with it."""
        e = self.sim.players[pid].errand if pid in self.sim.players else None
        if e is None:
            return
        if e.kind == "defend":
            self._raid_ends(pid, "you were shot down.")
        elif e.kind in ("freight", "courier") or e.kind in ("rescue", "salvage") and e.stage:
            self.fail(pid, "lost with your ship.")
        elif e.kind == "escort":
            self.fail(pid, f"{e.who} is on its own.")
        else:
            self._end_scene(pid)

    def left(self, pid: int) -> None:
        """A pilot signs off."""
        self._end_scene(pid)
        self._shown.pop(pid, None)

    def holds(self, s: Ship) -> bool:
        """Is a gravity trap keeping this ship out of warp?"""
        c = self.scenes.get(s.id)
        return c is not None and c.trap and bool(c.foes)

    # ---------------------------------------------------------------- scenes
    def _end_scene(self, pid: int) -> None:
        c = self.scenes.pop(pid, None)
        if c is not None:
            for i in (*c.foes, c.prop, c.prey):
                if i in self.sim.ships:
                    self.sim.discard(i)

    def _there(self, s: Ship, e: Errand, i: int) -> bool:
        """Is s at body i, out of warp?"""
        if (s.sx, s.sy) != (e.sx, e.sy) or s.warp or s.docked is not None or s.destroyed:
            return False
        b = self.sim.galaxy.sector(e.sx, e.sy).bodies[i]
        where = self.sim.where(e.sx, e.sy)[i]
        if b.kind == BodyKind.PLANET:
            return V.dist(s.pos, where) <= b.radius * AT_R
        return V.dist(s.pos, self.sim.body_arrival(self.sim.galaxy.sector(e.sx, e.sy), i)) <= AT_POINT

    def _open(self, s: Ship, c: Scene) -> bool:
        """May a scene open round s now? It does: s leaves its orbit for it."""
        if c.at is not None:
            return True
        if self.sim.in_safe_zone(s) or s.orbit is None and s.speed > AT_SPEED:
            return False
        if s.orbit is not None:
            self.sim._leave_orbit(s, "Leaving orbit: ships ahead.")
        s.vel, s.set_speed = V.ZERO, 0.0
        self._mark(s, c)
        return True

    def _mark(self, s: Ship, c: Scene) -> None:
        ref = self.sim.ref_of(s)
        at = self.sim.where(s.sx, s.sy)[ref] if ref >= 0 else V.ZERO
        c.at = (s.sx, s.sy, ref, V.sub(s.pos, at))

    def _gone(self, s: Ship, c: Scene) -> bool:
        """Has the pilot left where the scene is?"""
        if c.at is None:
            return False
        sx, sy, ref, off = c.at
        at = self.sim.where(sx, sy)[ref] if ref >= 0 else V.ZERO
        return s.warp or s.docked is not None or (s.sx, s.sy) != (sx, sy) or V.dist(s.pos, V.add(at, off)) > LEFT_R

    def _near(self, s: Ship, r: tuple[float, float]) -> V.Vec:
        rng = self.sim.rng
        off = V.norm((rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-0.4, 0.4)), (1.0, 0.0, 0.0))
        return V.add(s.pos, V.mul(off, rng.uniform(*r)))

    def _foe(self, s: Ship, e: Errand, k: float = 1.0, name: str = "", might: float = 1.0) -> Ship:
        """One of the sector's hostiles, come for this pilot."""
        sim = self.sim
        at = self._near(s, SCENE_R)
        if sim.galaxy.sector(e.sx, e.sy).env == SHIFTED:
            v = sim.endgame._ship(s.sx, s.sy, at, s.pos)
        else:
            v = sim.spawn_vex(s.sx, s.sy, at, level=e.level * k, might=e.might * might)
        if name:
            v.name = name
        v.errand, v.ref = s.id, s.ref
        v.frame = V.Frame(V.norm(V.sub(s.pos, at)))
        return v

    def _prop(self, s: Ship, name: str, at: V.Vec, hull=None) -> Ship:
        """A ship on the pilot's side: a freighter, or what is left of one."""
        sim = self.sim
        v = sim._make_ship(sim._alloc_id(), ContactKind.HOSTILE, name, s.sx, s.sy, at, TEMPLATES[2].design)
        if hull is not None:
            v.hull = hull
        else:
            v.hull.scale(FREIGHTER * max(1.0, self.sim.players[s.id].errand.level))
        v.errand, v.ally, v.ref, v.clan = s.id, s.id, s.ref, "Freighter"
        v.frame = V.Frame(s.frame.fwd)
        sim.ships[v.id] = v
        return v

    def _raiders(self, s: Ship, e: Errand, c: Scene, n: int, k: float, text: str) -> None:
        for _ in range(n):
            c.foes.add(self._foe(s, e, k).id)
        self._tell(s.id, text, alert=True)

    # ---------------------------------------------------------------- flying
    def fly(self, v: Ship) -> None:
        """A step of a ship of an errand's."""
        sim, p, c = self.sim, self.sim.ships.get(v.errand), self.scenes.get(v.errand)
        if p is None or c is None or v.id not in (*c.foes, c.prop, c.prey):
            return sim.discard(v.id)
        if v.ally:
            return self._fly_prop(v, p, c)
        f = sim.ships.get(c.prop)
        d = sim.dist(v, p) if p.in_space and sim.near(v, p.sx, p.sy) else math.inf
        e = sim.players[p.id].errand
        if f is not None and f.in_space and e is not None and e.kind == "escort" \
                and sim.ticks - v.last_hit > ticks(6) and (d > SHADOW_R or v.id % 2):
            sim._step_power(v)
            sim._reload(v)
            v.target = f.id
            return sim._vex_dogfight(v, f, sim.dist(v, f))
        if v.peaceful and not v.hostile and d < math.inf:      # it makes off, not very fast
            sim._step_power(v)
            v.set_speed = 120.0
            return sim._steer(v, V.sub(V.ZERO, sim.rel(v, p)))
        if p.in_space and not p.warp and p.docked is None and d < math.inf and CL.sees(v, p) \
                and not sim.tempers.spared(p.id, TE.group(v)):
            v.hostile.add(p.id)
        sim._step_vex(v)

    def _fly_prop(self, v: Ship, p: Ship, c: Scene) -> None:
        sim = self.sim
        sim._step_power(v)
        e = sim.players[p.id].errand
        if e is None or e.kind != "escort":
            v.vel = V.ZERO                                 # adrift: it goes with what it is near
            return
        v.sx, v.sy = p.sx, p.sy
        slot = V.sub(V.mul(p.frame.right, SLOT_R), V.mul(p.frame.fwd, SLOT_R))
        rel = V.add(sim.rel(v, p), slot)
        d = V.length(rel)
        if p.orbit is not None or p.speed > 800.0 or d > 20_000.0:      # it keeps up, whatever that takes
            v.pos, v.vel, v.ref = V.add(p.pos, slot), p.vel, p.ref
            v.frame = V.Frame(p.frame.fwd)
            return
        v.set_speed = min(700.0, p.speed + d / 5.0) if d > 150.0 else p.speed
        sim._steer(v, rel if d > 150.0 else p.frame.fwd)

    # ---------------------------------------------------------------- every second
    def step(self) -> None:
        for pid, st in list(self.sim.players.items()):
            s = self.sim.ships.get(pid)
            if s is None:
                continue
            e = st.errand
            if e is not None and st.practice is None and not s.spar:
                if e.limit:
                    e.left -= 1.0
                    if int(e.left) % 30 == 0:
                        st.record_dirty = True             # (a restart gives no more than that back)
                if e.limit and e.left <= 0 and not (e.kind == "rescue" and e.stage):
                    self.fail(pid, "the air ran out." if e.kind == "rescue" else "out of time.")
                elif not s.destroyed:
                    getattr(self, "_" + e.kind)(pid, st, s, e)
            self._push(pid, st)

    def _push(self, pid: int, st: PlayerState) -> None:
        """Keep an open Missions screen up to date."""
        from . import panel as PN
        if st.ui is None or st.ui.panel != P.PanelId.MISSIONS:
            self._shown.pop(pid, None)
            return
        if self.sim.ticks % ticks(PUSH_S) >= ticks(1):
            return
        ask, st.ui.sure = st.ui.sure, False
        msg = PN.build(self.sim, pid, PN.SURE if ask else "")
        st.ui.sure = ask
        now = P.encode(msg)
        if self._shown.get(pid) != now:
            self._shown[pid] = now
            self.sim.send(pid, msg)

    def shown(self, pid: int, msg: P.Panel) -> None:
        self._shown[pid] = P.encode(msg)

    def _scene(self, pid: int) -> Scene:
        return self.scenes.setdefault(pid, Scene())

    # ---- fetch and carry
    def _hand_in(self, pid: int, s: Ship, e: Errand) -> None:
        if self.orbiting(s) == e.giver and (s.sx, s.sy) == (e.sx, e.sy) and s.cargo.get(e.item, 0) >= e.n:
            s.cargo[e.item] -= e.n
            if not s.cargo[e.item]:
                del s.cargo[e.item]
            self.sim._cargo_changed(s)
            self.finish(pid)

    def _collect(self, pid, st, s, e) -> None:
        self._hand_in(pid, s, e)

    _supply = _collect

    def _at_orbit(self, s: Ship, e: Errand, i: int) -> bool:
        return s.orbit is not None and s.docked is None and (s.sx, s.sy, s.orbit.body) == (e.sx, e.sy, i)

    def _freight(self, pid, st, s, e) -> None:
        if s.cargo.get(CRATE, 0) < e.n:
            self.fail(pid, "the freight is gone.")
        elif self._at_orbit(s, e, e.place):
            self.finish(pid)                               # (its crates are taken with it)

    def _courier(self, pid, st, s, e) -> None:
        if self._at_orbit(s, e, e.place):
            self.finish(pid)

    def _race(self, pid, st, s, e) -> None:
        if self._there(s, e, e.place):
            self.finish(pid, f"{_clock(e.left)} to spare. ")

    def _tour(self, pid, st, s, e) -> None:
        for i in e.stops:
            if self._there(s, e, i):
                e.stops.remove(i)
                st.record_dirty = True
                if not e.stops:
                    return self.finish(pid)
                return self._tell(pid, f"Relay tour: {self.name(e, i)} done, {len(e.stops)} to go.")

    # ---- hold somewhere
    def _hold(self, pid: int, st: PlayerState, e: Errand, ok: bool) -> None:
        if not ok:
            return
        if not e.done:
            self._tell(pid, f"{KINDS[e.kind].title}: reading. Hold for {e.n} s.")
        e.done += 1
        if e.done % 15 == 0:
            st.record_dirty = True
        if e.done >= e.n:
            self.finish(pid)

    def _survey(self, pid, st, s, e) -> None:
        self._hold(pid, st, e, self._at_orbit(s, e, e.place))

    def _star(self, pid, st, s, e) -> None:
        self._hold(pid, st, e, (s.sx, s.sy) == (e.sx, e.sy) and not s.warp
                   and V.dist(s.pos, self.sim.where(e.sx, e.sy)[e.place]) <= e.reach)

    def _recon(self, pid, st, s, e) -> None:
        sim = self.sim
        near = (s.sx, s.sy) == (e.sx, e.sy) and not s.warp and s.docked is None and V.dist(
            s.pos, sim.body_arrival(sim.galaxy.sector(e.sx, e.sy), e.place)) <= RECON_R
        if near and e.done and sim.ticks - s.last_fire < ticks(1.5):
            e.done = 0.0
            return self._tell(pid, "Reconnaissance: you fired. The count starts again.", alert=True)
        self._hold(pid, st, e, near)

    # ---- fights
    def _hunt(self, pid, st, s, e) -> None:
        pass                                               # (killed)

    def _bounty(self, pid, st, s, e) -> None:
        c = self._scene(pid)
        if c.prey:
            if self._gone(s, c):
                self._end_scene(pid)
                self._tell(pid, f"{e.who} slips away. It will be back at {self.name(e, e.place)}.")
            return
        if self._there(s, e, e.place) and self._open(s, c):
            c.prey = self._foe(s, e, 1.8, e.who, 1.15).id
            self._tell(pid, f"{e.who} is here!", alert=True)

    def _strike(self, pid, st, s, e) -> None:
        c = self._scene(pid)
        if c.prey:
            if self._gone(s, c):
                self._end_scene(pid)
                self._tell(pid, "You lost the convoy. It waits for the next chance to leave.")
            return
        if self._there(s, e, e.place) and self._open(s, c):
            v = self._foe(s, e, 1.6, f"{self.foe(e).rstrip('s')} hauler", 0.5)
            v.peaceful = True                              # (until it is shot at)
            c.prey = v.id
            self._raiders(s, e, c, 1, 1.0, "The hauler, and an escort. Destroy the hauler!")

    def _defend(self, pid, st, s, e) -> None:
        c = self._scene(pid)
        if c.at is None:
            if not self._there(s, e, e.giver):             # (they come when the pilot is there)
                c.wait = 0.0
                return
            if c.wait == 0.0:
                c.wait = WAVE_GAP
                return self._tell(pid, f"The {'first' if not e.stage else 'next'} wave is {WAVE_GAP} s out.")
        elif self._gone(s, c) or s.docked is not None:
            return self._raid_ends(pid, "you left.")
        if c.foes:
            return
        if c.wait > 0:
            c.wait -= 1.0
            if c.wait > 0:
                return
        elif c.at is not None:                             # the wave is beaten
            e.stage += 1
            st.record_dirty = True
            if e.stage >= WAVES:
                return self.finish(pid, "all waves beaten, bonus paid. ")
            c.wait = WAVE_GAP
            return self._tell(pid, f"Wave {e.stage} beaten: {self.wave_pay(e, e.stage):,} cr so far. "
                                   f"The next is {WAVE_GAP} s out.")
        if not self._open(s, c):
            c.wait = 1.0                                   # (as soon as there is room for it)
            return
        c.wait = 0.0
        n = WAVE_SHIPS[e.stage]
        self._raiders(s, e, c, n, WAVE_LEVEL[e.stage], f"Wave {e.stage + 1} of {WAVES}: {n} "
                      f"{self.foe(e) if n > 1 else self.foe(e).rstrip('s')}!")

    def _escort(self, pid, st, s, e) -> None:
        """The freighter goes where the pilot goes. On the way a gravity trap drops
        them out of warp, and at the far end somebody waits."""
        sim, c = self.sim, self._scene(pid)
        f = sim.ships.get(c.prop)
        if s.warp:
            if f is not None:                              # at warp beside the pilot: not in sight
                c.hull, c.prop = f.hull, 0
                sim.discard(f.id)
            self._shake_off(c)
        elif f is None and s.docked is None:
            right = V.sub(V.mul(s.frame.right, SLOT_R), V.mul(s.frame.fwd, SLOT_R))
            f = self._prop(s, e.who, V.add(s.pos, right), c.hull)
            f.vel, c.prop = s.vel, f.id
        if c.foes and all(sim.dist(s, sim.ships[i]) > LEFT_R for i in c.foes if i in sim.ships):
            self._shake_off(c)
        if c.foes or (s.sx, s.sy) != (e.sx, e.sy) or s.docked is not None:
            return
        c.trap = False
        togo = V.dist(s.pos, sim.where(e.sx, e.sy)[e.place])
        if not c.sprung and e.stage == 0 and togo < e.span / 2 and not self._there(s, e, e.place) \
                and sim.well_at(s.sx, s.sy, s.pos) is None:
            c.sprung, c.trap, e.stage, st.record_dirty = True, True, 1, True
            sim._cancel_course(s)
            if s.warp:
                sim._drop_warp(s, P.WarpDrop.GRAVITY)
            s.vel, s.fall, s.set_speed = V.ZERO, V.ZERO, 0.0
            self._mark(s, c)
            return self._raiders(s, e, c, 1, 1.0, "A gravity trap! Raiders are after the freighter. No warp until "
                                                  "they are gone.")
        if self._there(s, e, e.place):
            if e.stage < 2:
                if not c.met:
                    c.at = None
                    if self._open(s, c):
                        c.met = True
                        self._raiders(s, e, c, 2, 0.9, "Raiders were waiting here! Cover the freighter.")
                    return
                e.stage = 2                                # they are beaten
                st.record_dirty = True
            self.finish(pid, f"{e.who} is safe. ")

    def _shake_off(self, c: Scene) -> None:
        """The raiders are left behind. At the far end they will be there again."""
        for i in c.foes:
            self.sim.discard(i)
        if c.foes and not c.trap:
            c.met = False
        c.foes.clear()

    # ---- somebody, or something, to bring back
    def _aboard(self, pid: int, s: Ship, c: Scene, what: str) -> bool:
        """Is the pilot alongside the prop, and has been for long enough?"""
        o = self.sim.ships.get(c.prop)
        if o is None or self.sim.dist(s, o) > PICKUP_R or V.length(V.sub(s.vel, o.vel)) > PICKUP_SPEED:
            if c.wait:
                self._tell(pid, "Too far, or too fast. Keep within 3 km and slow.")
            c.wait = 0.0
            return False
        if not c.wait:
            self._tell(pid, f"Taking {what} aboard: {PICKUP_S} s.")
        c.wait += 1.0
        return c.wait >= PICKUP_S

    def _rescue(self, pid, st, s, e) -> None:
        c = self._scene(pid)
        if e.stage:
            if self._gone(s, c):
                self._end_scene(pid)
            if self._at_orbit(s, e, e.giver):
                self.finish(pid, "all safe. ")
            return
        if c.prop:
            if self._gone(s, c):
                self._end_scene(pid)
            elif self._aboard(pid, s, c, "the crew"):
                e.stage, e.limit, st.record_dirty = 1, 0, True
                c.prop, prop = 0, c.prop
                self.sim.discard(prop)
                self._tell(pid, f"The crew of {e.who} is aboard. Take them to {self.name(e, e.giver)}.")
            return
        if self._there(s, e, e.place) and self._open(s, c):
            o = self._prop(s, e.who, self._near(s, PROP_R))
            self._batter(o)
            c.prop = o.id
            self._tell(pid, f"{e.who}, adrift, {self.sim.dist(s, o) / 1000:.0f} km off. Get within 3 km.")
            if (e.giver + e.place) % 2:                    # (about half of them)
                self._raiders(s, e, c, 1, 0.7, "You are not the first here!")

    def _salvage(self, pid, st, s, e) -> None:
        c = self._scene(pid)
        if e.stage:
            if self._gone(s, c):
                self._end_scene(pid)
            if s.cargo.get(CRATE, 0) < e.n:
                self.fail(pid, "the crates are gone.")
            elif self._at_orbit(s, e, e.giver):
                self.finish(pid)
            return
        if c.prop:
            if self._gone(s, c):
                self._end_scene(pid)
            elif self._aboard(pid, s, c, f"{e.n} crates"):
                if cargo_kg(s.cargo) + e.n * ITEMS[CRATE].mass_kg > self.sim.hold_capacity(s):
                    c.wait = 1.0
                    if self.sim.ticks % ticks(10) < ticks(1):
                        self._tell(pid, f"The hold needs room for {e.n * ITEMS[CRATE].mass_kg:,} kg.", alert=True)
                    return
                s.cargo[CRATE] = s.cargo.get(CRATE, 0) + e.n
                self.sim._cargo_changed(s)
                e.stage, st.record_dirty = 1, True
                self._tell(pid, f"{e.n} crates aboard. Take them to {self.name(e, e.giver)}.")
            return
        if self._there(s, e, e.place) and self._open(s, c):
            o = self._prop(s, f"Wreck: {e.who}"[:16], self._near(s, PROP_R))
            self._batter(o)
            c.prop = o.id
            self._raiders(s, e, c, 1, 1.0, f"The wreck is {self.sim.dist(s, o) / 1000:.0f} km off, and somebody "
                                           f"is at it.")

    @staticmethod
    def _batter(o: Ship) -> None:
        """Adrift: no shields, no power, half its hull gone."""
        o.shield = 0.0
        for x in o.hull.sections:
            x.armor, x.structure = 0.0, max(1.0, x.structure * 0.5)
        for m in o.hull.modules:
            m.hp = 0.0 if m.part in _POWERED else m.hp


def TY_peace(s: Ship, e: Errand) -> bool:
    from .treaty import land_key
    return land_key(e.sx, e.sy) in s.peace


_POWERED = {PartId.FUSION_DRIVE, PartId.WARP_DRIVE, PartId.LIGHT_SHIELD}

__all__ = ["Errand", "Errands", "KINDS", "Kind", "OFFERS", "Scene", "WAVES", "apart", "givers"]
