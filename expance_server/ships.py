"""Ship design system: hull frames, parts catalog, templates, validation.

A *design* is a hull frame plus the part installed in every slot of each of
the six sections (fore, aft, port, starboard, dorsal, ventral). Where a part
sits matters: a hit on a section damages the modules mounted in it, and
weapons fire along the nose whatever section they are mounted in.

Every part has a price in credits. A design needs a bridge, a generator and
an engine. Generators produce power (PU/s); systems draw it (see the power
model in sim.py and SHIPS.md). Engines have a sublight rating (a fraction of
c) and optionally a warp rating (max factor N, speed 2^N c).

The server validates and derives all stats, so the formulas live only here;
the calculator just shows the results. See SHIPS.md for the numbers.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum

C = 299_792_458.0             # m/s

# ---- sections ---------------------------------------------------------------


class Section(IntEnum):
    FORE = 0
    AFT = 1
    PORT = 2
    STARBOARD = 3
    DORSAL = 4
    VENTRAL = 5


SECTIONS = tuple(Section)
NSECT = 6
SECTION_NAMES = ("fore", "aft", "port", "starboard", "dorsal", "ventral")
OPPOSITE = {Section.FORE: Section.AFT, Section.AFT: Section.FORE,
            Section.PORT: Section.STARBOARD, Section.STARBOARD: Section.PORT,
            Section.DORSAL: Section.VENTRAL, Section.VENTRAL: Section.DORSAL}


_ADJACENT = {s: tuple(x for x in SECTIONS if x != s and x != OPPOSITE[s]) for s in SECTIONS}
# every pair of sections sharing an edge once, as plain ints (a < b)
ADJACENT_PAIRS = tuple((int(a), int(b)) for a in SECTIONS for b in _ADJACENT[a] if b > a)


def adjacent(s: Section) -> tuple[Section, ...]:
    """The four sections that share an edge with s (all but itself and its opposite)."""
    return _ADJACENT[Section(s)]


ALL = 0x3F


def mask(*secs: Section) -> int:
    m = 0
    for s in secs:
        m |= 1 << int(s)
    return m


NOT_AFT = ALL & ~mask(Section.AFT)

# ---- parts ------------------------------------------------------------------


class Cat(IntEnum):
    COMMAND = 1
    POWER = 2
    ENGINE = 3
    MANEUVER = 4
    WEAPON = 5
    ARMOR = 6
    THERMAL = 7
    UTILITY = 8
    SHIELD = 9
    SENSOR = 10


class PartId(IntEnum):
    BRIDGE = 1
    FISSION = 2          # generator
    FUSION_DRIVE = 3
    RCS = 4
    LASER = 5
    ROCKET_POD = 6
    ARMOR = 7
    RADIATOR = 8
    CARGO_HOLD = 9       # was MAGAZINE (pre-1.3 designs keep the id)
    FUSION_REACTOR = 10  # generator
    ION_DRIVE = 11
    WARP_DRIVE = 12
    SHIELD = 13
    SENSOR = 14
    CAPACITOR = 15
    BURST_LASER = 16
    BEAM_LASER = 17
    TORPEDO_TUBE = 18
    DART_RACK = 19
    HEAVY_SHIELD = 20
    LIGHT_SHIELD = 21


@dataclass(frozen=True)
class Part:
    id: int
    name: str           # <= 16 chars (wire)
    abbr: str           # <= 4 chars, HUD
    cat: int
    cost: int           # credits
    mass: int           # tonnes
    power: float        # PU/s: + generator output, - draw at full level
    sections: int       # allowed section bitmask
    hp: int             # module hit points (0 = not a module, e.g. armor)
    blurb: str          # <= 30 chars (wire)


@dataclass(frozen=True)
class Engine:
    thrust: float       # N (combat acceleration)
    sublight: float     # max sublight speed, fraction of c
    warp: float         # max warp factor, 0 = none


PARTS: dict[int, Part] = {p.id: p for p in (
    Part(PartId.BRIDGE, "Bridge", "BRDG", Cat.COMMAND, 0, 10, -1.0, ALL, 30,
         "Lose it, lose the ship."),
    Part(PartId.FISSION, "Fission reactor", "FISN", Cat.POWER, 900, 20, 12.0, ALL, 30,
         "Generator: 12 PU/s."),
    Part(PartId.FUSION_REACTOR, "Fusion reactor", "FUSN", Cat.POWER, 1500, 25, 20.0, ALL, 30,
         "Generator: 20 PU/s."),
    Part(PartId.ION_DRIVE, "Ion drive", "ION", Cat.ENGINE, 600, 14, -4.0, mask(Section.AFT),
         25, "0.1c sublight, no warp."),
    Part(PartId.FUSION_DRIVE, "Fusion drive", "FDRV", Cat.ENGINE, 1200, 18, -8.0,
         mask(Section.AFT), 25, "0.3c sublight, warp 2."),
    Part(PartId.WARP_DRIVE, "Warp drive", "WARP", Cat.ENGINE, 2600, 22, -12.0,
         mask(Section.AFT), 25, "0.2c sublight, warp 6."),
    Part(PartId.RCS, "RCS cluster", "RCS", Cat.MANEUVER, 400, 4, -1.0, ALL, 15,
         "Faster turning."),
    Part(PartId.LASER, "Pulse laser", "LASR", Cat.WEAPON, 1400, 6, -0.5, NOT_AFT, 20,
         "20 dmg, 3 km. 4 PU a shot."),
    Part(PartId.BURST_LASER, "Burst laser", "BRST", Cat.WEAPON, 1100, 5, -0.4, NOT_AFT, 18,
         "Rapid 8 dmg, 2 km. 1.5 PU."),
    Part(PartId.BEAM_LASER, "Beam laser", "BEAM", Cat.WEAPON, 2600, 11, -1.0, NOT_AFT, 24,
         "60 dmg, 4.5 km. 12 PU a shot."),
    Part(PartId.ROCKET_POD, "Rocket pod", "RCKT", Cat.WEAPON, 1000, 8, -0.5, NOT_AFT, 20,
         "4 rounds, 1 reload per 3s."),
    Part(PartId.TORPEDO_TUBE, "Torpedo tube", "TORP", Cat.WEAPON, 2400, 14, -0.5, NOT_AFT, 24,
         "Slow, heavy, 1 per 10s."),
    Part(PartId.DART_RACK, "Dart rack", "DART", Cat.WEAPON, 1200, 6, -0.5, NOT_AFT, 18,
         "8 fast darts, 1 per s."),
    Part(PartId.ARMOR, "Armor plate", "ARMR", Cat.ARMOR, 300, 15, 0.0, ALL, 0,
         "+20 armor on its section."),
    Part(PartId.RADIATOR, "Radiator", "COOL", Cat.THERMAL, 400, 4, -0.5, ALL, 12,
         "Dumps 8 heat/s."),
    Part(PartId.CARGO_HOLD, "Cargo hold", "HOLD", Cat.UTILITY, 400, 6, 0.0, ALL, 15,
         "Holds 10 t. Ammo is volatile."),
    Part(PartId.SHIELD, "Shield emitter", "SHLD", Cat.SHIELD, 1800, 8, -3.0, ALL, 15,
         "40 pt shield, 3 PU/s."),
    Part(PartId.HEAVY_SHIELD, "Heavy shield", "HSLD", Cat.SHIELD, 4200, 16, -7.0, ALL, 20,
         "100 pt shield, 7 PU/s."),
    Part(PartId.LIGHT_SHIELD, "Light shield", "LSLD", Cat.SHIELD, 700, 4, -1.5, ALL, 10,
         "15 pt shield, 1.5 PU/s."),
    Part(PartId.SENSOR, "Sensor array", "SENS", Cat.SENSOR, 700, 5, -2.0, ALL, 12,
         "+1 ls sensor range."),
    Part(PartId.CAPACITOR, "Capacitor bank", "BATT", Cat.UTILITY, 600, 8, 0.0, ALL, 15,
         "+60 PU stored power."),
)}

ENGINES: dict[int, Engine] = {
    PartId.ION_DRIVE: Engine(3.0e6, 0.1, 0.0),
    PartId.FUSION_DRIVE: Engine(4.5e6, 0.3, 2.0),
    PartId.WARP_DRIVE: Engine(3.5e6, 0.2, 6.0),
}
GENERATORS = (PartId.FISSION, PartId.FUSION_REACTOR)

# ---- weapons and shields ------------------------------------------------------
# Eight types: three lasers, three launchers, two shields. Lasers draw a shot's
# energy from the capacitor; launchers fire from a magazine that refills from
# the cargo hold; shields draw power while they recharge.


@dataclass(frozen=True)
class LaserSpec:
    cooldown: int          # ticks between shots
    energy: float          # PU per shot (from the capacitor)
    thermal: float         # damage inside `full`
    thermal_far: float     # damage at `range` (linear in between)
    full: float            # m
    range: float           # m
    heat: float            # heat put into its own section per shot
    speed: float           # bolt speed, m/s
    streak: float          # m: the bolt's drawn length (motion blur)
    style: int             # look: 0 pulse, 1 burst, 2 beam


@dataclass(frozen=True)
class LauncherSpec:
    item: int              # the round it fires (an ItemId)
    mag: int               # rounds ready in the magazine
    reload: int            # ticks per round brought up from the hold
    cooldown: int          # ticks between launches
    kinetic: float
    explosive: float
    launch_speed: float    # m/s added along the nose
    accel: float           # m/s^2
    max_speed: float       # m/s relative to the launch velocity
    turn: float            # deg/s homing
    burn: int              # ticks of motor
    ttl: int               # ticks before it self-destructs
    fuse: float            # m proximity fuse (+ the target's radius)
    lock_range: float      # m
    lock_cone: float       # deg off the nose
    blast: float           # m: the explosion's size
    style: int             # look: 0 rocket, 1 torpedo, 2 dart


@dataclass(frozen=True)
class ShieldSpec:
    pool: float            # points
    recharge: float        # points/s at full shield power
    draw: float            # PU/s while recharging


class ItemId(IntEnum):
    ROCKET = 1
    TORPEDO = 2
    DART = 3
    STEEL = 4            # alloy plates (see ALLOYS)
    TITANIUM = 5
    DURASTEEL = 6


LASERS: dict[int, LaserSpec] = {
    PartId.LASER: LaserSpec(5, 4.0, 20.0, 8.0, 1200.0, 4000.0, 3.0, 2000.0, 600.0, 0),
    PartId.BURST_LASER: LaserSpec(2, 1.5, 8.0, 3.0, 900.0, 3000.0, 1.5, 2400.0, 440.0, 1),
    PartId.BEAM_LASER: LaserSpec(12, 12.0, 60.0, 30.0, 2500.0, 6000.0, 8.0, 3500.0, 1200.0, 2),
}
LAUNCHERS: dict[int, LauncherSpec] = {
    PartId.ROCKET_POD: LauncherSpec(ItemId.ROCKET, 4, 30, 15, 8.0, 32.0, 80.0, 150.0, 600.0,
                                    90.0, 120, 160, 25.0, 8000.0, 30.0, 30.0, 0),
    PartId.TORPEDO_TUBE: LauncherSpec(ItemId.TORPEDO, 1, 100, 30, 30.0, 140.0, 40.0, 60.0,
                                      350.0, 25.0, 300, 350, 40.0, 12000.0, 20.0, 70.0, 1),
    PartId.DART_RACK: LauncherSpec(ItemId.DART, 8, 10, 3, 3.0, 9.0, 120.0, 300.0, 900.0,
                                   180.0, 50, 70, 15.0, 5000.0, 40.0, 14.0, 2),
}
SHIELDS: dict[int, ShieldSpec] = {
    PartId.SHIELD: ShieldSpec(40.0, 4.0, 3.0),
    PartId.HEAVY_SHIELD: ShieldSpec(100.0, 6.0, 7.0),
    PartId.LIGHT_SHIELD: ShieldSpec(15.0, 2.0, 1.5),
}
# Modules a station fits on the spot (Supplies screen): MARKET item id
# MODULE_ITEM | part id. Bought into a free slot, sold back out of one.
MODULE_ITEM = 0x80
PRACTICE_ITEM = 0xF0      # MARKET: book a practice drone (free; not cargo, not a module)
STATION_MODULES = (PartId.LIGHT_SHIELD,)


def fit_module(d: Design, part: int) -> Design | None:
    """The design with `part` in its first free slot that takes it, or None."""
    p = PARTS[part]
    for s, row in enumerate(d.slots):
        if not (p.sections >> s) & 1:
            continue
        for i, cur in enumerate(row):
            if cur == 0:
                slots = list(d.slots)
                slots[s] = row[:i] + (part,) + row[i + 1:]
                return Design(d.frame, tuple(slots))
    return None


def remove_module(d: Design, part: int) -> Design | None:
    """The design with one `part` taken out (its last one), or None."""
    for s in range(len(d.slots) - 1, -1, -1):
        row = d.slots[s]
        for i in range(len(row) - 1, -1, -1):
            if row[i] == part:
                slots = list(d.slots)
                slots[s] = row[:i] + (0,) + row[i + 1:]
                return Design(d.frame, tuple(slots))
    return None
WEAPON_PARTS = tuple(LASERS) + tuple(LAUNCHERS)

# ---- items (cargo) ------------------------------------------------------------
# RULE: everything with mass gets a realistic mass when it is added (parts
# in tonnes above, items in kg here). Cargo counts toward the ship's mass and
# the Cargo holds' capacity. SHIPS.md lists the references.


@dataclass(frozen=True)
class Item:
    id: int
    name: str           # <= 16 chars (wire)
    mass_kg: int        # per unit; > 0
    price: int          # credits per unit at a station
    explosive: bool = False
    stocked: bool = True  # stations sell it (they buy back everything)


ITEMS: dict[int, Item] = {i.id: i for i in (
    # a guided rocket: more than a 15 kg unguided 70 mm rocket, less than an
    # 85 kg short-range air-to-air missile
    Item(ItemId.ROCKET, "Homing rocket", 60, 50, explosive=True),
    # a heavy ship-killer: motor, guidance and a big warhead; between a
    # 150 kg medium-range air-to-air missile and a 690 kg anti-ship missile
    Item(ItemId.TORPEDO, "Torpedo", 500, 400, explosive=True),
    # a small guided rocket, like a laser-guided 70 mm rocket (about 15 kg)
    Item(ItemId.DART, "Dart", 15, 15, explosive=True),
    # alloy plates, all the same size: 1 m x 0.5 m x 25 mm (12.5 litres).
    # Steel 7.85 g/cm3 -> 98 kg; Ti-6Al-4V 4.43 -> 55 kg; durasteel, modelled
    # on maraging steel, 8.0 -> 100 kg. Titanium costs several times steel
    # (as it does); durasteel is not sold anywhere: Vex salvage only.
    Item(ItemId.STEEL, "Steel plate", 98, 25),
    Item(ItemId.TITANIUM, "Titanium plate", 55, 150),
    Item(ItemId.DURASTEEL, "Durasteel plate", 100, 400, stocked=False),
)}
SELL_RATE = 0.5               # stations buy items back at half price

# ---- alloys -------------------------------------------------------------------
# Every module (and armor plate) is built of an alloy; ships start in steel.
# A module inherits its alloy's strength (hit points; armor for an armor
# plate), its damage resistance per damage type, and its density (mass).


class Alloy(IntEnum):
    STEEL = 0
    TITANIUM = 1
    DURASTEEL = 2


@dataclass(frozen=True)
class AlloySpec:
    name: str
    item: int              # the plate it is built and repaired from (ItemId)
    strength: float        # module hit points / plate armor, x
    thermal: float         # damage taken from each kind, x (lower resists)
    kinetic: float
    explosive: float
    density: float         # relative to steel (the alloy share of a module's mass)


ALLOYS: dict[int, AlloySpec] = {
    # structural steel: ~350 MPa yield, 7.85 g/cm3, melts ~1500 C. The baseline.
    Alloy.STEEL: AlloySpec("Steel", ItemId.STEEL, 1.0, 1.0, 1.0, 1.0, 1.0),
    # Ti-6Al-4V: ~880 MPa at 56 % of steel's density, melts ~1650 C and keeps
    # its strength hotter: best against lasers, good against slugs, a little
    # less so against blast (it is less tough than steel for its strength).
    Alloy.TITANIUM: AlloySpec("Titanium", ItemId.TITANIUM, 1.3, 0.75, 0.85, 0.9, 0.56),
    # durasteel (fictional), modelled on maraging / armor steel: ~1900 MPa,
    # very tough, but it melts lower (~1410 C) than mild steel: the best
    # against slugs and blast, slightly worse than steel against lasers.
    Alloy.DURASTEEL: AlloySpec("Durasteel", ItemId.DURASTEEL, 1.6, 1.05, 0.65, 0.7, 1.02),
}
ALLOY_SHARE = 0.2             # of a module's mass is its alloy structure
PLATES_PER_TONNE = 2          # plates to (re)build a module, per tonne of it
REPAIR_SHARE = 0.25           # repairing from 0 to full costs this much of a rebuild
HULL_PLATES_PER_TONNE = 0.5   # plates to rebuild the hull frame, per tonne of the empty frame


def build_plates(part: int) -> int:
    """Plates of any alloy to build (or rebuild) one of this part."""
    return max(1, round(PARTS[part].mass * PLATES_PER_TONNE))


def hull_plates(frame: int) -> int:
    """Plates to rebuild a hull frame in another alloy."""
    return max(1, round(FRAMES[frame].mass * HULL_PLATES_PER_TONNE))


def alloy_mass(mass: float, alloy: int = Alloy.STEEL) -> float:
    """Tonnes of something `mass` t in steel, built in `alloy` instead: the
    alloy's density changes its structural share (ALLOY_SHARE)."""
    a = ALLOYS.get(alloy, ALLOYS[Alloy.STEEL])
    return mass * (1.0 - ALLOY_SHARE + ALLOY_SHARE * a.density)


def resist(alloy: int, kind: str) -> float:
    """Damage multiplier for a module of `alloy` against `kind`
    ("thermal", "kinetic" or "explosive")."""
    return getattr(ALLOYS.get(alloy, ALLOYS[Alloy.STEEL]), kind)


def part_mass(part: int, alloy: int = Alloy.STEEL) -> float:
    """Tonnes: the alloy's density changes the structural share."""
    return alloy_mass(PARTS[part].mass, alloy)


# what each launcher fires (and reloads from the hold)
AMMO: dict[int, int] = {p: spec.item for p, spec in LAUNCHERS.items()}


def cargo_kg(cargo: dict[int, int]) -> int:
    return sum(ITEMS[i].mass_kg * n for i, n in cargo.items() if i in ITEMS)

# ---- frames -----------------------------------------------------------------


@dataclass(frozen=True)
class HullFrame:
    id: int
    name: str           # <= 16 chars
    slots: tuple[int, int, int, int, int, int]   # per section, <= MAX_SLOTS
    structure: int      # structure points per section
    keel: int           # core integrity; 0 = ship destroyed
    mass: int           # tonnes, empty frame
    cost: int           # credits
    base_armor: int     # armor on every section before plates
    model: int          # wireframe id for rendering
    capacitor: float    # built-in capacitor, PU
    player: bool = True


class FrameId(IntEnum):
    SKIFF = 1
    CORVETTE = 2
    VEX_RAIDER = 100


FRAMES: dict[int, HullFrame] = {f.id: f for f in (
    HullFrame(FrameId.SKIFF, "Skiff", (2, 2, 2, 2, 1, 1), 40, 70, 60, 1000, 8, 1, 40.0),
    HullFrame(FrameId.CORVETTE, "Corvette", (3, 3, 2, 2, 2, 2), 60, 110, 140, 2500, 8, 2,
              60.0),
    HullFrame(FrameId.VEX_RAIDER, "Vex raider", (2, 2, 1, 1, 1, 1), 45, 60, 70, 0, 5, 3,
              40.0, player=False),
)}

MAX_SLOTS = 4                 # per section, wire limit
START_CREDITS = 15_000
REFUND_RATE = 0.5             # removed parts / old frame are bought back at half price
BASE_TURN = 25.0              # deg/s with no RCS
RCS_TURN_K = 6000.0           # deg/s * t per RCS cluster
MAX_TURN = 120.0
POD_ROCKETS = LAUNCHERS[PartId.ROCKET_POD].mag          # ready rounds in a pod's magazine
POD_RELOAD_TICKS = LAUNCHERS[PartId.ROCKET_POD].reload  # one round from the hold every 3 s
HOLD_KG = 10_000              # cargo capacity per Cargo hold, kg
ARMOR_PER_PLATE = 20
RADIATOR_COOLING = 8.0        # heat/s at full cooling level
SHIELD_POOL = SHIELDS[PartId.SHIELD].pool               # per (standard) emitter
CAPACITOR_BANK = 60.0         # PU per bank
SENSOR_BASE = 50_000.0        # m, bridge sensors at full level
SENSOR_PER_ARRAY = C          # +1 light-second per array
WARP_DRAW_FACTOR = 1.5        # engine draw at max warp, relative to full sublight


@dataclass(frozen=True)
class Design:
    frame: int
    slots: tuple[tuple[int, ...], ...]   # 6 tuples, part id or 0 per slot
    # the alloy of each slot's part (same shape as slots); None = all steel
    alloys: tuple[tuple[int, ...], ...] | None = None
    hull_alloy: int = Alloy.STEEL        # the frame's (structure and keel)

    def parts(self):
        """Yield (section, slot index, Part) for every filled slot."""
        for s, row in enumerate(self.slots):
            for i, pid in enumerate(row):
                if pid:
                    yield Section(s), i, PARTS[pid]

    def alloy(self, s: int, i: int) -> int:
        if self.alloys is None:
            return Alloy.STEEL
        try:
            a = self.alloys[s][i]
        except IndexError:
            return Alloy.STEEL
        return a if a in ALLOYS else Alloy.STEEL

    def with_alloy(self, s: int, i: int, alloy: int) -> "Design":
        rows = [list(r) for r in (self.alloys or [[0] * len(r) for r in self.slots])]
        rows[s][i] = int(alloy)
        out = tuple(tuple(r) for r in rows)
        return Design(self.frame, self.slots,
                      None if not any(a for r in out for a in r) else out, self.hull_alloy)

    def with_hull_alloy(self, alloy: int) -> "Design":
        return Design(self.frame, self.slots, self.alloys, int(alloy))

    def count(self, pid: int) -> int:
        counts = self.__dict__.get("_counts")
        if counts is None:                       # once per design (it is frozen)
            counts = {}
            for row in self.slots:
                for p in row:
                    counts[p] = counts.get(p, 0) + 1
            object.__setattr__(self, "_counts", counts)
        return counts.get(pid, 0)

    def part_ids(self) -> list[int]:
        return [p for row in self.slots for p in row if p]

    def to_json(self) -> dict:
        out = {"frame": int(self.frame), "slots": [list(r) for r in self.slots]}
        if self.alloys is not None:
            out["alloys"] = [list(r) for r in self.alloys]
        if self.hull_alloy:
            out["hull_alloy"] = int(self.hull_alloy)
        return out

    @classmethod
    def from_json(cls, d: dict) -> "Design":
        slots = tuple(tuple(int(p) for p in r) for r in d["slots"])
        alloys = None
        raw = d.get("alloys")
        if isinstance(raw, list) and len(raw) == len(slots) and all(
                isinstance(r, list) and len(r) == len(slots[i]) for i, r in enumerate(raw)):
            alloys = tuple(tuple(int(a) if int(a) in ALLOYS else 0 for a in r) for r in raw)
            if not any(a for r in alloys for a in r):
                alloys = None
        hull = d.get("hull_alloy", 0)
        hull = hull if isinstance(hull, int) and not isinstance(hull, bool) \
            and hull in ALLOYS else Alloy.STEEL
        return cls(int(d["frame"]), slots, alloys, hull)


def carry_alloys(old: Design | None, new: Design) -> Design:
    """`new` with the alloys of `old` wherever the same part stays in the
    same slot, and the hull frame's if it is the same frame (a refit keeps
    what was built; new parts and a new frame are steel)."""
    hull = old.hull_alloy if old is not None and old.frame == new.frame else Alloy.STEEL
    d = Design(new.frame, new.slots, None, hull)
    if old is None or old.alloys is None:
        return d
    for s, row in enumerate(new.slots):
        for i, pid in enumerate(row):
            if pid and s < len(old.slots) and i < len(old.slots[s]) \
                    and old.slots[s][i] == pid and old.alloy(s, i):
                d = d.with_alloy(s, i, old.alloy(s, i))
    return d


@dataclass(frozen=True)
class Template:
    name: str            # <= 16 chars
    blurb: str           # <= 30 chars
    design: Design


def _d(frame: int, *rows: tuple[int, ...]) -> Design:
    return Design(frame, tuple(tuple(r) for r in rows))


P = PartId
TEMPLATES: tuple[Template, ...] = (
    Template("Skiff Patrol", "Balanced starter: laser+rockets",
             _d(FrameId.SKIFF, (P.LASER, P.ARMOR), (P.FUSION_DRIVE, P.RADIATOR),
                (P.ROCKET_POD, P.RCS), (P.CARGO_HOLD, P.ARMOR), (P.BRIDGE,), (P.FISSION,))),
    Template("Skiff Lancer", "Twin lasers, big reactor",
             _d(FrameId.SKIFF, (P.LASER, P.ARMOR), (P.FUSION_DRIVE, P.RADIATOR),
                (P.LASER, P.RCS), (P.RADIATOR, P.ARMOR), (P.BRIDGE,), (P.FUSION_REACTOR,))),
    Template("Skiff Courier", "Warp 6 explorer, long sensors",
             _d(FrameId.SKIFF, (P.SENSOR, P.ARMOR), (P.WARP_DRIVE, P.RADIATOR),
                (P.LASER, P.RCS), (P.CAPACITOR, P.ARMOR), (P.BRIDGE,), (P.FUSION_REACTOR,))),
    Template("Corvette Warden", "Shielded, rocket barrage",
             _d(FrameId.CORVETTE, (P.LASER, P.ARMOR, P.SHIELD),
                (P.FUSION_DRIVE, P.FUSION_DRIVE, P.RADIATOR),
                (P.ROCKET_POD, P.ARMOR), (P.ROCKET_POD, P.ARMOR), (P.BRIDGE, P.RCS),
                (P.FUSION_REACTOR, P.CARGO_HOLD))),
)
DEFAULT_TEMPLATE = 0

VEX_DESIGN = _d(FrameId.VEX_RAIDER, (P.LASER, P.ARMOR), (P.FUSION_DRIVE, P.RADIATOR),
                (P.ROCKET_POD,), (P.RCS,), (P.BRIDGE,), (P.FISSION,))
del P


def empty_design(frame: int) -> Design:
    f = FRAMES[frame]
    return Design(frame, tuple((0,) * n for n in f.slots))

# ---- derived stats ----------------------------------------------------------


@dataclass
class Stats:
    price: int = 0             # credits, whole design
    mass: int = 0              # t
    gen: float = 0.0           # PU/s generator output
    draw: float = 0.0          # PU/s full-load continuous draw
    accel: float = 0.0         # m/s^2 combat acceleration
    sublight: float = 0.0      # m/s max sublight speed
    warp: float = 0.0          # max warp factor
    turn: float = BASE_TURN    # deg/s
    cooling: float = 0.0       # heat/s from radiators at full level
    rockets: int = 0           # ready rounds in all launchers' magazines
    hold_kg: int = 0           # cargo capacity, kg
    shields: float = 0.0       # shield pool
    capacitor: float = 0.0     # PU
    sensor_range: float = SENSOR_BASE   # m at full level
    armor: list[int] = field(default_factory=lambda: [0] * NSECT)
    weapons: int = 0


def derive(d: Design) -> Stats:
    f = FRAMES[d.frame]
    st = Stats(price=f.cost, mass=f.mass, armor=[f.base_armor] * NSECT,
               capacitor=f.capacitor)
    thrust = 0.0
    mass = alloy_mass(f.mass, d.hull_alloy)
    for sec, i, p in d.parts():
        a = d.alloy(sec, i)
        st.price += p.cost
        mass += part_mass(p.id, a)
        if p.power > 0:
            st.gen += p.power
        else:
            st.draw -= p.power
        if p.id == PartId.ARMOR:
            st.armor[sec] += round(ARMOR_PER_PLATE * ALLOYS[a].strength)
        elif p.id == PartId.RADIATOR:
            st.cooling += RADIATOR_COOLING
        elif p.id in LAUNCHERS:
            st.rockets += LAUNCHERS[p.id].mag
            st.weapons += 1
        elif p.id in LASERS:
            st.weapons += 1
        elif p.id in SHIELDS:
            st.shields += SHIELDS[p.id].pool
        elif p.id == PartId.SENSOR:
            st.sensor_range += SENSOR_PER_ARRAY
        elif p.id == PartId.CAPACITOR:
            st.capacitor += CAPACITOR_BANK
        eng = ENGINES.get(p.id)
        if eng is not None:
            thrust += eng.thrust
            st.sublight = max(st.sublight, eng.sublight * C)
            st.warp = max(st.warp, eng.warp)
    st.mass = round(mass)
    st.hold_kg = HOLD_KG * d.count(PartId.CARGO_HOLD)
    m = max(1, st.mass)
    st.accel = thrust / (m * 1000.0)
    st.turn = min(MAX_TURN, BASE_TURN + RCS_TURN_K * d.count(PartId.RCS) / m)
    return st


def refit_charge(old: Design | None, new: Design) -> int:
    """Credits to pay for turning `old` into `new` (negative = refund).
    A new pilot (no old design) pays the full price."""
    if old is None:
        return derive(new).price
    charge = 0.0
    if old.frame != new.frame:
        charge += FRAMES[new.frame].cost - FRAMES[old.frame].cost * REFUND_RATE
    have: dict[int, int] = {}
    for pid in old.part_ids():
        have[pid] = have.get(pid, 0) + 1
    want: dict[int, int] = {}
    for pid in new.part_ids():
        want[pid] = want.get(pid, 0) + 1
    for pid in set(have) | set(want):
        diff = want.get(pid, 0) - have.get(pid, 0)
        cost = PARTS[pid].cost
        charge += diff * cost if diff > 0 else diff * cost * REFUND_RATE
    return int(round(charge))


class DesignError(ValueError):
    pass


def validate(d: Design, allow_ai: bool = False) -> Stats:
    """Raise DesignError (player-readable, <= 40 chars) or return Stats.
    Affordability is checked by the caller (it needs the wallet)."""
    f = FRAMES.get(d.frame)
    if f is None or (not f.player and not allow_ai):
        raise DesignError("Unknown hull frame.")
    if len(d.slots) != NSECT:
        raise DesignError("Design needs all 6 sections.")
    for s, row in enumerate(d.slots):
        if len(row) != f.slots[s]:
            raise DesignError(f"Wrong slot count: {SECTION_NAMES[s]}.")
        for pid in row:
            if pid == 0:
                continue
            p = PARTS.get(pid)
            if p is None:
                raise DesignError("Unknown part.")
            if not (p.sections >> s) & 1:
                raise DesignError(f"{p.name} can't go {SECTION_NAMES[s]}.")
    if d.count(PartId.BRIDGE) != 1:
        raise DesignError("Needs exactly one bridge.")
    if not any(d.count(g) for g in GENERATORS):
        raise DesignError("Needs a generator.")
    if not any(d.count(e) for e in ENGINES):
        raise DesignError("Needs an engine (aft).")
    return derive(d)
