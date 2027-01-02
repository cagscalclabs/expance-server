"""Ship design system: hull frames, parts catalog, templates, validation.

A *design* is a hull frame plus the part installed in every slot of each of
the six sections (fore, aft, port, starboard, dorsal, ventral). Where a part
sits matters: a hit on a section damages the modules mounted in it, and a
weapon aims inside an arc about the facing of the section it is mounted in
(fore guns forward, port guns to port, ...; see actions.py).

Every part has a price in credits and a *tech* (tech.py): what it is, its
numbers, and references to the functions that act for it. A design needs a
bridge, a generator and an engine. Generators produce power (PU/s); systems
draw it (see the power model in sim.py and SHIPS.md). Engines have a
sublight rating (a fraction of c) and optionally a warp rating (max factor
N, speed 2^N c).

The server validates and derives all stats, so the formulas live only here
and in tech.py; the calculator just shows the results. See SHIPS.md for the
numbers.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from enum import IntEnum

from . import actions as A
from .clock import fticks, ticks
from .tech import (ENERGY_PARTS, FIELD, HEAT, PULL, SHIELD_PARTS, WARP_TOP, Amplifier, ArmorPlate, AutoRepair, Bridge, Capacitor,
                   Cloak, Collector, Drive, Emitter, Fabricator, Family, Fit, Generator, Hold,
                   Interposer, Launcher, Munition, Radiator, Rcs, Sensor, Shield, StatId, STATS, Tech, Teleporter,
                   level_limit, ship_warp)

ARC = A.WEAPON_ARC   # every weapon's half-angle (dorsal/ventral mounts see wider: A.mount_arc)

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
    PLASMA_CANNON = 22
    DISRUPTOR = 23
    ADVANCED_DRIVE = 24  # these three from blueprints (BLUEPRINTS)
    CORONA_DRIVE = 25
    SOLAR_PULSE = 26
    CLOAK = 27           # (from a blueprint too)
    SLIPSTREAM = 28      # (and this)
    AUTO_REPAIR = 29     # sold only from ring 1 outward (OUTER_PARTS)
    QI_DRIVE = 30        # (from a blueprint: the Relic's)
    ARC_CANNON = 31      # (from a blueprint: a magnetar's)
    FABRICATOR = 32      # (likewise; only starbases fit it: BASE_PARTS)
    ADVANCED_SHIELDS = 33    # these two from the heavy ships' blueprints (HullFrame.blueprint)
    ADVANCED_EMITTER = 34
    QUANTUM_DRIVE = 35   # sold from ring 3 outward (OUTER_PARTS)
    THERMAL_REACTOR = 36     # these three live off what is around them (harvest.py)
    INDUCTION_CORE = 37   # sold from ring 2 outward (OUTER_PARTS)
    GRAVITY_REACTOR = 38     # sold from ring 4 outward (OUTER_PARTS)
    QTEL = 39             # quantum teleporter: beam cargo, run intrusions (transport.py); sold from ring 2
    ANTIMATTER_CORE = 40  # sold from ring 1 outward (OUTER_PARTS)
    LARGE_HOLD = 41       # bigger cargo holds, sold from rings 1, 3 and 6 outward
    FREIGHT_HOLD = 42
    BULK_HOLD = 43


class ItemId(IntEnum):
    ROCKET = 1           # homing rocket (rocket family)
    TORPEDO = 2
    DART = 3
    STEEL = 4            # alloy plates (see ALLOYS)
    TITANIUM = 5
    DURASTEEL = 6
    HARDPOINT_KIT = 7    # adds a slot to a section (workshop)
    SALVO_ROCKET = 8     # unguided rocket (rocket family)
    HEAVY_TORPEDO = 9    # (torpedo family)
    TEMPORAL = 10        # the Time-shifters' charge (torpedo family, never sold)
    HYDROGEN = 11        # gas, by the kilogram: what fusion reactors burn (gas.py)
    DEUTERIUM = 12
    HELIUM3 = 13
    EXOTIC_GAS = 14      # void space's
    FREIGHT = 15         # a planet mission's crates (errands.py)
    ELECTRUM = 16        # the mineral, by the piece (electrum.py)
    ELECTRUM_PLATE = 17  # ... and its alloy with titanium
    GRAV_TORPEDO = 18    # (torpedo family; from a blueprint: the Baryx Maw's)
    EXOTIC_PARTICLE = 19 # dark-energy exotic matter harvested in void clouds
    NEUTRONIUM_PLATE = 20 # durasteel + electrum + deuterium alloy plate
    VOIDSTEEL_PLATE = 21  # durasteel + electrum + deuterium + exotic particles plate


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
    tech: Tech = Bridge()   # what it is and does (tech.py)

    @property
    def is_weapon(self) -> bool:
        return isinstance(self.tech, (Emitter, Launcher))


P_ = PartId
L, PL, DS, SL, EL = Family.LASER, Family.PLASMA, Family.DISRUPTOR, Family.SOLAR, Family.ELECTRIC
PARTS: dict[int, Part] = {p.id: p for p in (
    Part(P_.BRIDGE, "Bridge", "BRDG", Cat.COMMAND, 0, 10, -1.0, ALL, 30,
         "Lose it, lose the ship.", Bridge()),
    Part(P_.FISSION, "Fission reactor", "FISN", Cat.POWER, 900, 20, 12.0, ALL, 30,
         "12 PU/s. Needs no gas.", Generator(12.0)),
    Part(P_.FUSION_REACTOR, "Fusion reactor", "FUSN", Cat.POWER, 1500, 25, 20.0, ALL, 30,
         "20 PU/s. Burns gas.", Generator(20.0, 7.0)),
    # a fusion core (25 t) that makes antimatter of its gas and burns that, and the magnetic
    # traps that hold it: when they fail it goes off. Half of what the gas gives goes into the making
    Part(P_.ANTIMATTER_CORE, "Antimatter core", "ANTI", Cat.POWER, 8000, 32, 32.0, ALL, 30,
         "32 PU/s. 2x gas. Explosive!", Generator(32.0, 7.0, thirst=2.0, blast=60.0)),
    # reactors without fuel (harvest.py); `power` is what they make at x1. No core and no
    # shielding, but absorber panels, a heat engine and its cold side: under a fission reactor (20 t)
    Part(P_.THERMAL_REACTOR, "Thermal reactor", "THRM", Cat.POWER, 1200, 18, 8.0, ALL, 26,
         "8 PU/s by Earth, 25 by a star.", Collector(8.0, source=HEAT)),
    # superconducting pickup coils round the frame and their cryostat: near a fission reactor
    Part(P_.INDUCTION_CORE, "Induction core", "INDC", Cat.POWER, 4000, 21, 12.0, ALL, 28,
         "Magnetars, gas giants, nebulae", Collector(12.0, source=FIELD, most=4.0)),
    # heavy masses on long lever arms, worked by the pull: it is weight that makes its power
    Part(P_.GRAVITY_REACTOR, "Gravity reactor", "GRAV", Cat.POWER, 9000, 32, 14.0, ALL, 34,
         "Strong by planets, black holes", Collector(14.0, source=PULL)),
    Part(P_.ION_DRIVE, "Ion drive", "ION", Cat.ENGINE, 600, 14, -4.0, mask(Section.AFT),
         25, "0.1c sublight, no warp.", Drive(3.0e6, 0.1, 0.0)),
    Part(P_.FUSION_DRIVE, "Fusion drive", "FDRV", Cat.ENGINE, 1200, 18, -8.0,
         mask(Section.AFT), 25, "0.3c sublight, warp 2.", Drive(4.5e6, 0.3, 2.0)),
    Part(P_.WARP_DRIVE, "Warp drive", "WARP", Cat.ENGINE, 2600, 22, -12.0,
         mask(Section.AFT), 25, "0.2c sublight, warp 3.", Drive(3.5e6, 0.2, 3.0)),
    # (no drive a shipyard sells to everyone is rated above warp 4; the faster ones
    # are Vex designs, from blueprints, and the Quantum drive, sold from ring 3)
    # a bigger fusion chamber (18 t in the fusion drive) and a compact Vex warp coil:
    # still lighter than the Warp drive (22 t), whose coil is an older, bulkier one
    Part(P_.ADVANCED_DRIVE, "Advanced drive", "ADRV", Cat.ENGINE, 3400, 20, -10.0,
         mask(Section.AFT), 28, "0.35c sublight, warp 4.", Drive(5.5e6, 0.35, 4.0)),
    # a bigger coil than the Warp drive's, and shielding against a star: the heaviest
    Part(P_.CORONA_DRIVE, "Corona drive", "CDRV", Cat.ENGINE, 6800, 26, -14.0,
         mask(Section.AFT), 32, "0.4c sublight, warp 7.", Drive(7.0e6, 0.4, 7.0, holds=3)),
    # two coils round one core, to hold a second field inside the first: heavier than
    # the Corona drive's single one (26 t). Its field takes no other drive's beside it
    Part(P_.SLIPSTREAM, "Slipstream drive", "SLIP", Cat.ENGINE, 14000, 30, -18.0,
         mask(Section.AFT), 34, "0.4c, warp 10. Won't stack.", Drive(6.0e6, 0.4, 10.0, holds=1, field="slipstream")),
    # a Corona drive's coil (26 t) and the cryostat that keeps its core coherent: 2 t more.
    # It is the one fast drive a station sells (OUTER_PARTS). Its field takes one other like
    # it, and nearly all of that one's factor: two, fully upgraded, just beat three Corona drives
    Part(P_.QUANTUM_DRIVE, "Quantum drive", "QDRV", Cat.ENGINE, 12000, 28, -16.0,
         mask(Section.AFT), 33, "0.4c, warp 8.5. Two stack.",
         Drive(6.5e6, 0.4, 8.5, holds=2, field="quantum", share=0.9)),
    Part(P_.RCS, "RCS cluster", "RCS", Cat.MANEUVER, 400, 4, -1.0, ALL, 15,
         "Faster turning.", Rcs(6000.0)),
    # energy weapons: (family, arc, fire), then cooldown (ticks), energy, damage,
    # damage far, full, range, heat, bolt speed, streak, look, volley, hit
    Part(P_.LASER, "Pulse laser", "LASR", Cat.WEAPON, 1400, 6, -0.5, ALL, 20,
         "20 dmg, 4 km. 4 PU a shot.",
         Emitter(L, ARC, A.fire_emitter, fticks(0.5), 4.0, 20.0, 8.0, 1200.0, 4000.0, 3.0, 2000.0,
                 600.0, 0, 3, A.hit_laser)),
    Part(P_.BURST_LASER, "Burst laser", "BRST", Cat.WEAPON, 1100, 5, -0.4, ALL, 18,
         "Rapid 8 dmg, 3 km. 1.5 PU.",
         Emitter(L, ARC, A.fire_emitter, fticks(0.2), 1.5, 8.0, 3.0, 900.0, 3000.0, 1.5, 2400.0,
                 440.0, 1, 6, A.hit_laser)),
    Part(P_.BEAM_LASER, "Beam laser", "BEAM", Cat.WEAPON, 2600, 11, -1.0, ALL, 24,
         "60 dmg, 6 km. 12 PU a shot.",
         Emitter(L, ARC, A.fire_emitter, fticks(1.2), 12.0, 60.0, 30.0, 2500.0, 6000.0, 8.0, 3500.0,
                 1200.0, 2, 1, A.hit_laser)),
    Part(P_.PLASMA_CANNON, "Plasma cannon", "PLSM", Cat.WEAPON, 2200, 12, -1.0, ALL, 22,
         "48 dmg, 3.5 km, hot. 9 PU.",
         Emitter(PL, ARC, A.fire_emitter, fticks(1), 9.0, 48.0, 24.0, 1500.0, 3500.0, 6.0, 1400.0,
                 500.0, 3, 2, A.hit_plasma)),
    Part(P_.DISRUPTOR, "Disruptor bank", "DSRP", Cat.WEAPON, 2000, 9, -0.8, ALL, 20,
         "22 dmg 3.5 km, 1/2 pierce 7 PU",
         Emitter(DS, ARC, A.fire_emitter, fticks(0.8), 7.0, 22.0, 12.0, 1500.0, 3500.0, 4.0, 2600.0,
                 700.0, 4, 3, A.hit_disruptor)),
    # a beam laser's optics (11 t) and a collector: stronger near a star (A.star_gain)
    Part(P_.SOLAR_PULSE, "Solar pulse", "SOLR", Cat.WEAPON, 4800, 13, -1.2, ALL, 24,
         "18 dmg x starlight, 4.5 km.",
         Emitter(SL, ARC, A.fire_emitter, fticks(2), 10.0, 18.0, 10.0, 2000.0, 4500.0, 7.0, 2200.0,
                 700.0, 5, 2, A.hit_solar, A.star_gain)),
    # a capacitor stack and a plasma channel to throw it down: between a plasma cannon
    # (12 t) and a beam laser (11 t) and the solar pulse's collector (13 t)
    Part(P_.ARC_CANNON, "Arc cannon", "ARC", Cat.WEAPON, 5200, 12, -1.2, ALL, 22,
         "30 dmg 4 km, scrambles. 11 PU",
         Emitter(EL, ARC, A.fire_emitter, fticks(1.6), 11.0, 30.0, 14.0, 1500.0, 4000.0, 5.0, 2600.0,
                 600.0, 6, 2, A.hit_arc)),
    # launchers: (family, arc, fire), then magazine, reload, cooldown (ticks)
    Part(P_.ROCKET_POD, "Rocket pod", "RCKT", Cat.WEAPON, 1000, 8, -0.5, ALL, 20,
         "4 rounds, 1 reload per 3s.",
         Launcher(Family.ROCKET, ARC, A.fire_launcher, 4, ticks(3), fticks(1.5))),
    Part(P_.TORPEDO_TUBE, "Torpedo tube", "TORP", Cat.WEAPON, 2400, 14, -0.5, ALL, 24,
         "Slow, heavy, 1 per 10s.",
         Launcher(Family.TORPEDO, ARC, A.fire_launcher, 1, ticks(10), fticks(3), most=2)),
    Part(P_.DART_RACK, "Dart rack", "DART", Cat.WEAPON, 1200, 6, -0.5, ALL, 18,
         "8 fast darts, 1 per s.",
         Launcher(Family.DART, ARC, A.fire_launcher, 8, ticks(1), fticks(0.3))),
    Part(P_.ARMOR, "Armor plate", "ARMR", Cat.ARMOR, 300, 15, 0.0, ALL, 0,
         "+20 armor on its section.", ArmorPlate(20)),
    Part(P_.RADIATOR, "Radiator", "COOL", Cat.THERMAL, 400, 4, -0.5, ALL, 12,
         "Dumps 8 heat/s.", Radiator(8.0)),
    Part(P_.CARGO_HOLD, "Cargo hold", "HOLD", Cat.UTILITY, 400, 6, 0.0, ALL, 15,
         "Holds 10 t. Ammo is volatile.", Hold(10_000.0)),
    # the same box, bigger: its walls grow with its skin, the load with its volume, so
    # its mass goes as the load to the power of 2/3 (6 t for 10 t)
    Part(P_.LARGE_HOLD, "Large hold", "LHLD", Cat.UTILITY, 1500, 8, 0.0, ALL, 18,
         "Holds 16 t. Sold in ring 1+", Hold(16_000.0)),
    Part(P_.FREIGHT_HOLD, "Freight hold", "FHLD", Cat.UTILITY, 3500, 11, 0.0, ALL, 22,
         "Holds 24 t. Sold in ring 3+", Hold(24_000.0)),
    Part(P_.BULK_HOLD, "Bulk hold", "BHLD", Cat.UTILITY, 7000, 13, 0.0, ALL, 26,
         "Holds 32 t. Sold in ring 6+", Hold(32_000.0)),
    Part(P_.SHIELD, "Shield emitter", "SHLD", Cat.SHIELD, 1800, 8, -3.0, ALL, 15,
         "40 pt shield, 3 PU/s.", Shield(40.0, 4.0, 3.0)),
    Part(P_.HEAVY_SHIELD, "Heavy shield", "HSLD", Cat.SHIELD, 4200, 16, -7.0, ALL, 20,
         "100 pt shield, 7 PU/s.", Shield(100.0, 6.0, 7.0)),
    Part(P_.LIGHT_SHIELD, "Light shield", "LSLD", Cat.SHIELD, 700, 4, -1.5, ALL, 10,
         "15 pt shield, 1.5 PU/s.", Shield(15.0, 2.0, 1.5)),
    Part(P_.SENSOR, "Sensor array", "SENS", Cat.SENSOR, 700, 5, -2.0, ALL, 12,
         "+1 ls sensors, +5% gun range.", Sensor(C)),
    Part(P_.CAPACITOR, "Capacitor bank", "BATT", Cat.UTILITY, 600, 8, 0.0, ALL, 15,
         "+60 PU stored power.", Capacitor(60.0)),
    # field coils all round the frame and the emitter that drives them: heavier than a
    # shield emitter (8 t), lighter than a heavy shield (16 t)
    Part(P_.CLOAK, "Cloaking device", "CLOK", Cat.UTILITY, 9000, 12, -6.0, ALL, 20,
         "Hides you till you fire. 6 PU", Cloak(1.0, 6.0)),
    # a rack of repair drones, their spares and the rails to every section: near a
    # capacitor bank or a shield emitter (8 t). Its power is what it uses while it mends
    Part(P_.AUTO_REPAIR, "Auto-repair", "REPR", Cat.UTILITY, 6500, 8, -1.0, ALL, 18,
         "Mends modules. Sold in ring 1+", AutoRepair(1.0)),
    # Quantum Interposition: the Relic's own way of being elsewhere. Superconducting rings
    # and their cryostats: heavier than any warp coil (the Slipstream's two: 30 t)
    Part(P_.QI_DRIVE, "QI Drive", "QI", Cat.UTILITY, 24000, 34, -4.0, ALL, 26,
         "Be anywhere on the map. 300 PU", Interposer(1_000e3, 300.0)),
    # a small factory: furnace, mass separator, presses and machine tools (a big
    # five-axis machining centre alone is about 20 t). No section takes it: a ship can't
    Part(P_.FABRICATOR, "Fabricator", "FAB", Cat.UTILITY, 12000, 40, -6.0, 0, 24,
         "Makes goods from steel. 6 PU/s", Fabricator(0.5)),
    # a bank of field shapers and the phase clock that keeps the emitters in step: an
    # emitter's own coils (8 t) and a quarter as much again in control gear
    Part(P_.ADVANCED_SHIELDS, "Advanced shields", "ASHD", Cat.UTILITY, 16000, 10, -3.0, ALL, 20,
         "+1 level on all shield stats.", Amplifier(SHIELD_PARTS)),
    # a pulse-forming network and cooled bus bars to every energy weapon: the same mass
    # as a beam laser with its optics and supply (11 t)
    Part(P_.ADVANCED_EMITTER, "Advanced emitter", "AEMT", Cat.UTILITY, 18000, 11, -3.0, ALL, 20,
         "+1 level on energy gun stats.", Amplifier(ENERGY_PARTS)),
    # coherent phase-locked emitter coils for matter dematerialisation and receiver pads
    # on every section: near a capacitor bank (8 t). Draw is baseline; intrusion costs
    # more (see transport.py). Sold from ring 2 outward
    Part(P_.QTEL, "Quantum teleport", "QTEL", Cat.UTILITY, 8000, 14, -2.0, ALL, 20,
         "Beam cargo. Run intrusions.", Teleporter()),
)}
del P_, L, PL, DS, SL, EL

# parts no shipyard sells until a blueprint is handed in: a boss drops it
# (sim.BOSSES), the pilot's own station unlocks the part for them, a Waypoint
# for everyone (Sim.redeem_blueprint)
# an item's blueprint: its number among the parts' (a part's own is its id). Unlocked,
# stations sell the item (advanced.sold)
ITEM_PRINTS = {ItemId.GRAV_TORPEDO: 128 + ItemId.GRAV_TORPEDO}
BLUEPRINT_PAY = 10_000       # cr for sharing one at a Waypoint (and a diplomacy point)
BLUEPRINTS = frozenset({PartId.ADVANCED_DRIVE, PartId.CORONA_DRIVE, PartId.SOLAR_PULSE,
                        PartId.CLOAK, PartId.SLIPSTREAM, PartId.QI_DRIVE, PartId.ARC_CANNON,
                        PartId.FABRICATOR, PartId.ADVANCED_SHIELDS, PartId.ADVANCED_EMITTER,
                        *ITEM_PRINTS.values()})
# these come with a ship the pilot bought (HullFrame.blueprint): theirs alone wherever they are
# handed in, never shared, and no pay for it
PERSONAL = frozenset({PartId.ADVANCED_SHIELDS, PartId.ADVANCED_EMITTER})
AMPLIFIERS = (PartId.ADVANCED_SHIELDS, PartId.ADVANCED_EMITTER)
BASE_PARTS = frozenset({PartId.FABRICATOR})     # only starbases fit them (stations.STATION_PARTS)


# parts only sold to pilots who have docked this many rings out (PlayerState.reach); from then
# on every station sells them (session.handle_design)
OUTER_PARTS = {PartId.AUTO_REPAIR: 1, PartId.ANTIMATTER_CORE: 1, PartId.INDUCTION_CORE: 2,
               PartId.QTEL: 2, PartId.QUANTUM_DRIVE: 3, PartId.GRAVITY_REACTOR: 4,
               PartId.LARGE_HOLD: 1, PartId.FREIGHT_HOLD: 3, PartId.BULK_HOLD: 6}


def sold_further_out(old: Design | None, new: Design, ring: int) -> int | None:
    """A part `new` has more of than `old` that no station sells a pilot who has
    got as far as `ring`."""
    for part, least in OUTER_PARTS.items():
        if ring < least and new.count(part) > (old.count(part) if old is not None else 0):
            return part
    return None


def print_name(k: int) -> str:
    """What a blueprint (one of BLUEPRINTS) is of."""
    return PARTS[k].name if k in PARTS else ITEMS[k - 128].name


def buildable(part: int, unlocked=()) -> bool:
    """A pilot with these blueprints `unlocked` can have this part built."""
    return part not in BLUEPRINTS or part in unlocked


# ---- munitions ------------------------------------------------------------------
# A launcher fires any round of its family; the pilot picks which (Systems,
# [stat]). Fields: item, family, kinetic, explosive, launch speed, accel, max
# speed, homing turn, burn, ttl (in ticks, written in seconds), fuse, lock range,
# blast, look, hit.
MUNITIONS: dict[int, Munition] = {m.item: m for m in (
    Munition(ItemId.ROCKET, Family.ROCKET, 8.0, 32.0, 80.0, 150.0, 600.0, 90.0, ticks(12), ticks(16),
             25.0, 8000.0, 30.0, 0, A.hit_warhead),
    # unguided: faster and harder-hitting casing, no lock, no homing
    Munition(ItemId.SALVO_ROCKET, Family.ROCKET, 14.0, 22.0, 120.0, 260.0, 900.0, 0.0, ticks(6), ticks(9),
             20.0, 0.0, 24.0, 0, A.hit_warhead),
    Munition(ItemId.TORPEDO, Family.TORPEDO, 30.0, 140.0, 43.0, 65.0, 378.0, 25.0, ticks(30), ticks(35),
             40.0, 12000.0, 70.0, 1, A.hit_warhead, 180.0, 8.0),
    Munition(ItemId.HEAVY_TORPEDO, Family.TORPEDO, 45.0, 260.0, 32.0, 43.0, 270.0, 15.0, ticks(36),
             ticks(45), 50.0, 14000.0, 110.0, 1, A.hit_warhead, 300.0, 10.0),
    Munition(ItemId.TEMPORAL, Family.TORPEDO, 40.0, 320.0, 40.0, 55.0, 330.0, 20.0, ticks(34),
             ticks(42), 50.0, 14000.0, 130.0, 1, A.hit_temporal, 300.0, 10.0),
    # a heavy torpedo's yield, but part of it goes straight to the ship (A.hit_grav)
    Munition(ItemId.GRAV_TORPEDO, Family.TORPEDO, 45.0, 260.0, 32.0, 43.0, 270.0, 15.0, ticks(36),
             ticks(45), 50.0, 14000.0, 110.0, 1, A.hit_grav, 300.0, 10.0),
    Munition(ItemId.DART, Family.DART, 3.0, 9.0, 120.0, 300.0, 900.0, 180.0, ticks(5), ticks(7),
             15.0, 5000.0, 14.0, 2, A.hit_warhead, 30.0, 4.0),
)}


def munitions_for(family: int) -> list[int]:
    """Item ids of the rounds a launcher of `family` can fire."""
    return [m.item for m in MUNITIONS.values() if m.family == family]


# tables by kind (lookups for the simulation; the techs are in PARTS)
EMITTERS: dict[int, Emitter] = {p.id: p.tech for p in PARTS.values()
                                if isinstance(p.tech, Emitter)}
LASERS: dict[int, Emitter] = {pid: t for pid, t in EMITTERS.items() if t.family == Family.LASER}
LAUNCHERS: dict[int, Launcher] = {p.id: p.tech for p in PARTS.values()
                                  if isinstance(p.tech, Launcher)}
SHIELDS: dict[int, Shield] = {p.id: p.tech for p in PARTS.values()
                              if isinstance(p.tech, Shield)}
ENGINES: dict[int, Drive] = {p.id: p.tech for p in PARTS.values() if isinstance(p.tech, Drive)}
GENERATORS = tuple(p.id for p in PARTS.values() if isinstance(p.tech, Generator))
GAS_BURNERS = tuple(p.id for p in PARTS.values() if isinstance(p.tech, Generator) and p.tech.radiation)
COLLECTORS = tuple(p.id for p in PARTS.values() if isinstance(p.tech, Collector))
HOLDS = tuple(p.id for p in PARTS.values() if isinstance(p.tech, Hold))
WEAPON_PARTS = tuple(EMITTERS) + tuple(LAUNCHERS)
# what a pilot may switch off on the Systems screen, besides the weapons and shield emitters
SWITCHED = frozenset({PartId.CLOAK, PartId.QTEL})


def switchable(part: int) -> bool:
    """May the pilot switch it off? Only what fights: a ship needs the rest."""
    return part in SWITCHED or part in SHIELDS or (part in PARTS and PARTS[part].is_weapon)


# what each launcher loads until the pilot picks otherwise
AMMO: dict[int, int] = {pid: munitions_for(t.family)[0] for pid, t in LAUNCHERS.items()}

# Modules a station fits on the spot (Supplies screen): MARKET item id
# MODULE_ITEM | part id. Bought into a free slot, sold back out of one.
MODULE_ITEM = 0x80
PRACTICE_ITEM = 0xF0      # MARKET: book a practice drone (free; not cargo, not a module)
STATION_MODULES = (PartId.LIGHT_SHIELD, PartId.RADIATOR, PartId.SENSOR, PartId.CAPACITOR,
                   PartId.RCS, PartId.ARMOR,
                   # launchers, so the rounds sold here have something to fire them
                   PartId.ROCKET_POD, PartId.TORPEDO_TUBE, PartId.DART_RACK)


AFT_WEAPONS = 1           # a single tail gun, of any type


def aft_full(row: tuple[int, ...], part: int) -> bool:
    """A weapon can't join the aft row: it holds AFT_WEAPONS already."""
    return part in WEAPON_PARTS and sum(p in WEAPON_PARTS for p in row) >= AFT_WEAPONS


def fit_module(d: Design, part: int) -> Design | None:
    """The design with `part` in its first free slot that takes it, or None.
    (Alloys and upgrades follow the parts that stay: carry_alloys.)"""
    p = PARTS[part]
    for s, row in enumerate(d.slots):
        if not (p.sections >> s) & 1 or (s == Section.AFT and aft_full(row, part)):
            continue
        for i, cur in enumerate(row):
            if cur == 0:
                slots = list(d.slots)
                slots[s] = row[:i] + (part,) + row[i + 1:]
                return dataclasses.replace(d, slots=tuple(slots), alloys=None, mods=None)
    return None


def remove_module(d: Design, part: int) -> Design | None:
    """The design with one `part` taken out (its last one), or None."""
    for s in range(len(d.slots) - 1, -1, -1):
        row = d.slots[s]
        for i in range(len(row) - 1, -1, -1):
            if row[i] == part:
                slots = list(d.slots)
                slots[s] = row[:i] + (0,) + row[i + 1:]
                return dataclasses.replace(d, slots=tuple(slots), alloys=None, mods=None)
    return None

# ---- items (cargo) ------------------------------------------------------------
# RULE: everything with mass gets a realistic mass when it is added (parts
# in tonnes above, items in kg here). Cargo counts toward the ship's mass and
# the Cargo holds' capacity. SHIPS.md lists the references.


class ItemCat(IntEnum):
    """MARKET categories (the Supplies screen groups by them)."""
    MATERIALS = 1
    MODULES = 2
    AMMUNITION = 3
    UPGRADES = 4
    GAS = 5
    SERVICES = 6         # (last on the list)


@dataclass(frozen=True)
class Item:
    id: int
    name: str           # <= 16 chars (wire)
    mass_kg: int        # per unit; > 0
    price: int          # credits per unit at a station
    explosive: bool = False
    stocked: bool = True  # stations sell it to anyone (they buy back everything)
    cat: int = ItemCat.AMMUNITION


ITEMS: dict[int, Item] = {i.id: i for i in (
    # a guided rocket: more than a 15 kg unguided 70 mm rocket, less than an
    # 85 kg short-range air-to-air missile
    Item(ItemId.ROCKET, "Homing rocket", 60, 50, explosive=True),
    # an unguided salvo rocket: between a 15 kg 70 mm rocket and a 48 kg
    # 127 mm (Zuni-class) rocket
    Item(ItemId.SALVO_ROCKET, "Salvo rocket", 30, 20, explosive=True),
    # a heavy ship-killer: motor, guidance and a big warhead; between a
    # 150 kg medium-range air-to-air missile and a 690 kg anti-ship missile
    Item(ItemId.TORPEDO, "Torpedo", 500, 400, explosive=True),
    # bigger still: between a 690 kg anti-ship missile and a 1,676 kg
    # heavyweight (Mk 48-class) torpedo
    Item(ItemId.HEAVY_TORPEDO, "Heavy torpedo", 1200, 950, explosive=True),
    # a heavy torpedo's motor and guidance round a warhead nobody can explain,
    # lead-dense: a little more than the heavy torpedo
    Item(ItemId.TEMPORAL, "Temporal charge", 1400, 2400, explosive=True, stocked=False),
    # a heavy torpedo (1,200 kg) with a pair of dense masses that spin up and collide as it
    # goes off: 100 kg of tungsten more. Sold to who has its blueprint (ITEM_PRINTS)
    Item(ItemId.GRAV_TORPEDO, "Grav torpedo", 1300, 1600, explosive=True, stocked=False),
    # a small guided rocket, like a laser-guided 70 mm rocket (about 15 kg)
    Item(ItemId.DART, "Dart", 15, 15, explosive=True),
    # alloy plates, all the same size: 1 m x 0.5 m x 25 mm (12.5 litres).
    # Steel 7.85 g/cm3 -> 98 kg; Ti-6Al-4V 4.43 -> 55 kg; durasteel, modelled
    # on maraging steel, 8.0 -> 100 kg. Titanium costs several times steel
    # (as it does); durasteel is not sold anywhere: Vex salvage only.
    Item(ItemId.STEEL, "Steel plate", 98, 25, cat=ItemCat.MATERIALS),
    Item(ItemId.TITANIUM, "Titanium plate", 55, 150, cat=ItemCat.MATERIALS),
    Item(ItemId.DURASTEEL, "Durasteel plate", 100, 400, stocked=False, cat=ItemCat.MATERIALS),
    # a module hardpoint: mounting frame, rails, power and data conduits and
    # coolant lines for one more slot. About an aircraft weapon pylon (100-300
    # kg) scaled to a ship's 4-25 t modules: 1.2 t (HARDPOINT_T)
    Item(ItemId.HARDPOINT_KIT, "Hardpoint kit", 1200, 2500, cat=ItemCat.UPGRADES),
    # reactor gas, sold by weight: a unit is a kilogram (the tank or bottle is
    # the reactor's or the hold's). Only hydrogen is for sale.
    Item(ItemId.HYDROGEN, "Hydrogen", 1, 2, cat=ItemCat.GAS),
    Item(ItemId.DEUTERIUM, "Deuterium", 1, 6, stocked=False, cat=ItemCat.GAS),
    Item(ItemId.HELIUM3, "Helium-3", 1, 12, stocked=False, cat=ItemCat.GAS),
    Item(ItemId.EXOTIC_GAS, "Exotic gas", 1, 40, stocked=False, cat=ItemCat.GAS),
    # a planet mission's crate, somebody else's: worth nothing to a station. A
    # loaded half pallet, 1.2 x 0.5 x 1 m: 250 kg
    Item(ItemId.FREIGHT, "Freight crate", 250, 0, stocked=False, cat=ItemCat.MATERIALS),
    # native gold and silver, about 15 g/cm3: a piece of 0.7 litres
    Item(ItemId.ELECTRUM, "Electrum", 10, 20, stocked=False, cat=ItemCat.MATERIALS),
    # a plate like the others (12.5 litres), a quarter of its weight electrum: 6 g/cm3
    Item(ItemId.ELECTRUM_PLATE, "Electrum plate", 75, 600, stocked=False, cat=ItemCat.MATERIALS),
    # exotic matter harvested from dark-energy clusters in void sectors
    Item(ItemId.EXOTIC_PARTICLE, "Exotic particle", 2, 40, stocked=False, cat=ItemCat.MATERIALS),
    # dense durasteel-electrum-deuterium composite forged in a starbase fabricator
    Item(ItemId.NEUTRONIUM_PLATE, "Neutronium plate", 115, 850, stocked=False, cat=ItemCat.MATERIALS),
    # neutronium-grade void-infused alloy plate: resists temporal charges and disrupts homing
    Item(ItemId.VOIDSTEEL_PLATE, "Voidsteel plate", 110, 1000, stocked=False, cat=ItemCat.MATERIALS),
)}
# not `stocked`, but sold to pilots who have docked this many rings out (advanced.sold)
OUTER_ITEMS = {ItemId.ELECTRUM_PLATE: 6}


def amount(item: int, n: int) -> str:
    """"3 darts", "20 kg of hydrogen"."""
    it = ITEMS[item]
    name = it.name.lower()
    return f"{n} kg of {name}" if it.cat == ItemCat.GAS else \
        f"{n} {name}{'s' if n > 1 and item != ItemId.ELECTRUM else ''}"


SELL_RATE = 0.5               # stations buy items back at half price

# ---- alloys -------------------------------------------------------------------
# Every module (and armor plate) is built of an alloy; ships start in steel.
# A module inherits its alloy's strength (hit points; armor for an armor
# plate), its damage resistance per damage type, and its density (mass).


class Alloy(IntEnum):
    STEEL = 0
    TITANIUM = 1
    DURASTEEL = 2
    ELECTRUM = 3
    NEUTRONIUM = 4
    VOIDSTEEL = 5


@dataclass(frozen=True)
class AlloySpec:
    name: str
    item: int              # the plate it is built and repaired from (ItemId)
    strength: float        # module hit points / plate armor, x
    thermal: float         # damage taken from each kind, x (lower resists)
    kinetic: float
    explosive: float
    electric: float
    density: float         # relative to steel (the alloy share of a module's mass)


ALLOYS: dict[int, AlloySpec] = {
    # structural steel: ~350 MPa yield, 7.85 g/cm3, melts ~1500 C. The baseline.
    Alloy.STEEL: AlloySpec("Steel", ItemId.STEEL, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0),
    # Ti-6Al-4V: ~880 MPa at 56 % of steel's density, melts ~1650 C and keeps
    # its strength hotter: best against lasers, good against slugs, a little
    # less so against blast (it is less tough than steel for its strength). It is a poor
    # conductor (a third of steel's) and not magnetic: best against electric charge.
    Alloy.TITANIUM: AlloySpec("Titanium", ItemId.TITANIUM, 1.3, 0.75, 0.85, 0.9, 0.6, 0.56),
    # durasteel (fictional), modelled on maraging / armor steel: ~1900 MPa,
    # very tough, but it melts lower (~1410 C) than mild steel: the best
    # against slugs and blast, slightly worse than steel against lasers. Magnetic, like
    # steel, and it holds a field longer.
    Alloy.DURASTEEL: AlloySpec("Durasteel", ItemId.DURASTEEL, 1.6, 1.05, 0.65, 0.7, 1.1, 1.02),
    # electrum plate (fictional): titanium with a skin and veins of gold-silver alloy, the
    # best conductors there are. Charge and heat run off along them, and titanium carries
    # the load: the best all round, and against electric charge by far.
    Alloy.ELECTRUM: AlloySpec("Electrum", ItemId.ELECTRUM_PLATE, 1.7, 0.7, 0.65, 0.7, 0.3, 0.76),
    # neutronium plate: durasteel + electrum + deuterium; denser and stronger than electrum
    # across hull, thermal, kinetic and blast.
    Alloy.NEUTRONIUM: AlloySpec("Neutronium", ItemId.NEUTRONIUM_PLATE, 1.9, 0.65, 0.55, 0.60, 0.40, 1.15),
    # voidsteel plate: neutronium-grade durability infused with exotic void particles;
    # resists temporal weapons and subtly disrupts incoming projectile tracking.
    Alloy.VOIDSTEEL: AlloySpec("Voidsteel", ItemId.VOIDSTEEL_PLATE, 1.9, 0.65, 0.55, 0.60, 0.40, 1.10),
}
ALLOY_SHARE = 0.2             # of a module's mass is its alloy structure
PLATES_PER_TONNE = 2          # plates to (re)build a module, per tonne of it
REPAIR_SHARE = 0.25           # repairing from 0 to full costs this much of a rebuild
HULL_PLATES_PER_TONNE = 0.5   # plates to rebuild the hull frame, per tonne of the empty frame
HARDPOINT_T = 1.2             # t of frame a fitted hardpoint kit adds (its item's mass)
SLOT_PLATE_SHARE = 0.25       # fitting a hardpoint: this x a frame rebuild's plates


def build_plates(part: int) -> int:
    """Plates of any alloy to build (or rebuild) one of this part."""
    return max(1, round(PARTS[part].mass * PLATES_PER_TONNE))


def hull_plates(frame: int) -> int:
    """Plates to rebuild a hull frame in another alloy."""
    return max(1, round(FRAMES[frame].mass * HULL_PLATES_PER_TONNE))


def slot_plates(frame: int) -> int:
    """Plates of the frame's alloy to fit one hardpoint kit (a new slot)."""
    return max(2, round(hull_plates(frame) * SLOT_PLATE_SHARE))


def alloy_mass(mass: float, alloy: int = Alloy.STEEL) -> float:
    """Tonnes of something `mass` t in steel, built in `alloy` instead: the
    alloy's density changes its structural share (ALLOY_SHARE)."""
    a = ALLOYS.get(alloy, ALLOYS[Alloy.STEEL])
    return mass * (1.0 - ALLOY_SHARE + ALLOY_SHARE * a.density)


def resist(alloy: int, kind: str) -> float:
    """Damage multiplier for a module of `alloy` against `kind`
    ("thermal", "kinetic", "explosive" or "electric")."""
    return getattr(ALLOYS.get(alloy, ALLOYS[Alloy.STEEL]), kind)


def part_mass(part: int, alloy: int = Alloy.STEEL) -> float:
    """Tonnes: the alloy's density changes the structural share."""
    return alloy_mass(PARTS[part].mass, alloy)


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
    bridge_fatal: bool = True   # losing the bridge destroys it (a station: only its keel)
    room: int = 4               # slots a section can grow to with hardpoint kits (<= MAX_SLOTS)
    drive: float = 1.0          # x its engines' thrust and its RCS's turning
    swift: float = 1.0          # x its engines' sublight speed and warp factor
    thrift: float = 1.0         # x what its systems draw (not life support, nor shots)
    ring: int = 0               # sold only at a Waypoint this far out or further (0: anywhere)
    blueprint: int = 0          # the part whose blueprint comes with it (PERSONAL)


class FrameId(IntEnum):
    SKIFF = 1
    CORVETTE = 2
    HEAVY_CRUISER = 3
    HEAVY_CORVETTE = 4
    VEX_RAIDER = 100
    VEX_CHAMPION = 101   # boss: Pluto's champion
    VEX_CORONA = 102     # boss: in orbit around the Sun
    STARBASE = 200       # a player station (stations.py; never a pilot's design)


FRAMES: dict[int, HullFrame] = {f.id: f for f in (
    HullFrame(FrameId.SKIFF, "Skiff", (2, 2, 2, 2, 1, 1), 40, 70, 60, 1000, 8, 1, 40.0),
    HullFrame(FrameId.CORVETTE, "Corvette", (3, 3, 2, 2, 2, 2), 60, 110, 140, 2500, 8, 2,
              60.0),
    # the heavy ships. The cruiser is built for speed: a corvette's beam, half as long
    # again (56 m), so by its skin 1.4 x a corvette's 140 t, less for a lighter truss. The
    # heavy corvette is the battleship: 60 m, 1.5 x a corvette every way (2.25 x the skin:
    # 315 t) and thicker plating on it
    HullFrame(FrameId.HEAVY_CRUISER, "Heavy Cruiser", (3, 3, 3, 3, 3, 3), 70, 140, 180, 30_000, 8, 6,
              120.0, room=5, drive=1.3, swift=1.15, thrift=0.8, ring=4,
              blueprint=PartId.ADVANCED_SHIELDS),
    HullFrame(FrameId.HEAVY_CORVETTE, "Heavy Corvette", (3, 3, 3, 3, 3, 3), 120, 260, 340, 40_000, 16, 7,
              160.0, room=5, ring=4, blueprint=PartId.ADVANCED_EMITTER),
    HullFrame(FrameId.VEX_RAIDER, "Vex raider", (2, 2, 1, 1, 1, 1), 45, 60, 70, 0, 5, 3,
              40.0, player=False),
    # the bosses (easter eggs): a corvette-sized champion and a heavy ship
    # (a boss's command is spread through its hull: shooting out the bridge
    # does not end it, only its keel does)
    HullFrame(FrameId.VEX_CHAMPION, "Vex champion", (4, 3, 2, 2, 3, 2), 60, 110, 150, 0, 8, 4,
              80.0, player=False, bridge_fatal=False),
    HullFrame(FrameId.VEX_CORONA, "Vex corona", (4, 3, 3, 3, 3, 2), 90, 180, 280, 0, 10, 5,
              120.0, player=False, bridge_fatal=False),
    # a player station: a control hub and up to 12 modules round six sections;
    # 2,500 t of prefabricated modules (the founding price) skinned in the
    # steel plates its owner brings (stations.py). Built to take a siege:
    # 50 corvettes' structure a section, its keel 136 corvettes' and the hub
    # is not its life (only the keel is): a Lancer alone takes about four
    # minutes to bring down a bare one, four Lancers three
    HullFrame(FrameId.STARBASE, "Starbase", (3, 3, 3, 2, 2, 2), 3000, 15000, 2500, 0, 120, 1,
              400.0, player=False, bridge_fatal=False),
)}

MAX_SLOTS = 5                 # per section, wire limit (hardpoint kits stop at HullFrame.room)
START_CREDITS = 15_000
DAILY_CREDITS = 2_500            # every pilot, once a day
DAILY_PER_STATION = 500          # ... and for each finished starbase they own
REFUND_RATE = 0.5             # removed parts / old frame are bought back at half price
BASE_TURN = 25.0              # deg/s with no RCS
RCS_TURN_K = PARTS[PartId.RCS].tech.turn_k       # deg/s * t per RCS cluster
MAX_TURN = 120.0
POD_ROCKETS = LAUNCHERS[PartId.ROCKET_POD].mag          # ready rounds in a pod's magazine
POD_RELOAD_TICKS = LAUNCHERS[PartId.ROCKET_POD].reload  # one round from the hold every 3 s
HOLD_KG = int(PARTS[PartId.CARGO_HOLD].tech.kg)          # cargo capacity per Cargo hold, kg
ARMOR_PER_PLATE = PARTS[PartId.ARMOR].tech.points
RADIATOR_COOLING = PARTS[PartId.RADIATOR].tech.cooling   # heat/s at full cooling level
SHIELD_POOL = SHIELDS[PartId.SHIELD].pool               # per (standard) emitter
CAPACITOR_BANK = PARTS[PartId.CAPACITOR].tech.charge     # PU per bank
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
    # slots added to each section by hardpoint kits (None = none)
    extra: tuple[int, ...] | None = None
    # upgrade levels: sorted (section, slot, stat, level), level >= 1 (None = none)
    mods: tuple[tuple[int, int, int, int], ...] | None = None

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
        return dataclasses.replace(self, alloys=None if not any(a for r in out for a in r)
                                   else out)

    def with_hull_alloy(self, alloy: int) -> "Design":
        return dataclasses.replace(self, hull_alloy=int(alloy))

    # -- hardpoints
    def extra_at(self, s: int) -> int:
        return self.extra[s] if self.extra is not None and s < len(self.extra) else 0

    def with_extra_slot(self, s: int) -> "Design":
        """One more (empty) slot in section s."""
        extra = list(self.extra or (0,) * NSECT)
        extra[s] += 1
        slots = list(self.slots)
        slots[s] = slots[s] + (0,)
        alloys = None if self.alloys is None else tuple(
            r + (0,) if k == s else r for k, r in enumerate(self.alloys))
        return dataclasses.replace(self, slots=tuple(slots), alloys=alloys, extra=tuple(extra))

    # -- upgrades
    def levels(self, s: int, i: int) -> dict[int, int]:
        """{stat: level} of the part in (s, i)."""
        return {stat: lvl for ms, mi, stat, lvl in (self.mods or ()) if ms == s and mi == i}

    def level(self, s: int, i: int, stat: int) -> int:
        return self.levels(s, i).get(stat, 0)

    def with_level(self, s: int, i: int, stat: int, level: int) -> "Design":
        rest = [m for m in (self.mods or ()) if (m[0], m[1], m[2]) != (s, i, stat)]
        if level > 0:
            rest.append((int(s), int(i), int(stat), int(level)))
        return dataclasses.replace(self, mods=tuple(sorted(rest)) or None)

    def tech_at(self, s: int, i: int, gains: dict[str, int] | None = None) -> Tech:
        """The tech of the part in (s, i) as built: with its upgrades, and the
        free levels of the amplifiers aboard (`gains`: of those that work now)."""
        tech, levels = PARTS[self.slots[s][i]].tech, self.levels(s, i)
        if tech.fed_by:
            free = (self.gains() if gains is None else gains).get(tech.fed_by, 0)
            if free:
                levels = {stat: levels.get(stat, 0) + free for stat in tech.upgrades}
        return tech.upgraded(levels)

    def gains(self) -> dict[str, int]:
        """{Amplifier.feeds: free levels}, every amplifier aboard working."""
        got = self.__dict__.get("_gains")
        if got is None:                          # once per design (it is frozen)
            got = {}
            if any(self.count(p) for p in AMPLIFIERS):
                for s, i, p in self.parts():
                    if p.id in AMPLIFIERS:
                        t = p.tech.upgraded(self.levels(s, i))
                        got[t.feeds] = max(got.get(t.feeds, 0), t.gain)
            object.__setattr__(self, "_gains", got)
        return got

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
        if self.extra is not None and any(self.extra):
            out["extra"] = [int(n) for n in self.extra]
        if self.mods:
            out["mods"] = [list(m) for m in self.mods]
        return out

    @classmethod
    def from_json(cls, d: dict) -> "Design":
        def whole(v) -> bool:
            return isinstance(v, int) and not isinstance(v, bool)
        slots = tuple(tuple(int(p) for p in r) for r in d["slots"])
        alloys = None
        raw = d.get("alloys")
        if isinstance(raw, list) and len(raw) == len(slots) and all(
                isinstance(r, list) and len(r) == len(slots[i]) for i, r in enumerate(raw)):
            alloys = tuple(tuple(int(a) if int(a) in ALLOYS else 0 for a in r) for r in raw)
            if not any(a for r in alloys for a in r):
                alloys = None
        hull = d.get("hull_alloy", 0)
        hull = hull if whole(hull) and hull in ALLOYS else Alloy.STEEL
        extra = d.get("extra")
        extra = tuple(min(MAX_SLOTS, max(0, n)) for n in extra) if isinstance(extra, list) \
            and len(extra) == NSECT and all(whole(n) for n in extra) and any(extra) else None
        mods = []
        for m in d.get("mods") or ():
            if isinstance(m, list) and len(m) == 4 and all(whole(v) for v in m):
                s, i, stat, lvl = m
                if 0 <= s < len(slots) and 0 <= i < len(slots[s]) and slots[s][i] in PARTS \
                        and stat in PARTS[slots[s][i]].tech.upgrades \
                        and 1 <= lvl <= level_limit(PARTS[slots[s][i]].tech, stat):
                    mods.append((s, i, stat, lvl))
        return cls(int(d["frame"]), slots, alloys, hull, extra, tuple(sorted(mods)) or None)


@dataclass(frozen=True)
class Kept:
    """What a pilot put into a module that is off the ship now: the yard
    puts it into the next such part they fit (refit_design)."""
    part: int
    alloy: int = Alloy.STEEL
    levels: tuple[tuple[int, int], ...] = ()      # sorted (stat, level)

    @property
    def worth(self) -> tuple[int, int]:
        return sum(lvl for _, lvl in self.levels), self.alloy

    def to_json(self) -> list:
        return [int(self.part), int(self.alloy), [[int(s), int(n)] for s, n in self.levels]]

    @classmethod
    def from_json(cls, raw) -> "Kept | None":
        """None if it makes no sense (any more)."""
        def whole(v) -> bool:
            return isinstance(v, int) and not isinstance(v, bool)
        if not (isinstance(raw, list) and len(raw) == 3 and whole(raw[0]) and whole(raw[1])
                and isinstance(raw[2], list) and raw[0] in PARTS and raw[1] in ALLOYS):
            return None
        tech = PARTS[raw[0]].tech
        ok = tech.upgrades
        levels = {m[0]: m[1] for m in raw[2] if isinstance(m, list) and len(m) == 2
                  and all(whole(v) for v in m) and m[0] in ok 
                  and 1 <= m[1] <= level_limit(tech, m[0])}
        k = cls(raw[0], raw[1], tuple(sorted(levels.items())))
        return k if any(k.worth) else None


KEPT_MAX = 100                # of these a pilot can have (the least improved go first)


def refit_design(old: Design | None, new: Design, kept=()) -> tuple[Design, tuple[Kept, ...]]:
    """carry_alloys(), and no improved module is ever lost: one that comes off
    (or moves) leaves its alloy and upgrades with the yard, and a part newly
    fitted takes the best that are there for its kind, `kept` from earlier
    refits included. Returns the design and what the yard still keeps."""
    d = carry_alloys(old, new)

    def stays(s: int, i: int, pid: int) -> bool:
        return s < len(d.slots) and i < len(d.slots[s]) and d.slots[s][i] == pid
    pool = list(kept)
    if old is not None:
        for s, i, part in old.parts():
            if not stays(s, i, part.id):
                pool.append(Kept(part.id, old.alloy(s, i), tuple(sorted(old.levels(s, i).items()))))
    pool = sorted((k for k in pool if any(k.worth)), key=lambda k: k.worth, reverse=True)
    for s, row in enumerate(d.slots):
        for i, pid in enumerate(row):
            if not pid or (old is not None and s < len(old.slots) and i < len(old.slots[s])
                           and old.slots[s][i] == pid):
                continue
            k = next((k for k in pool if k.part == pid), None)
            if k is None:
                continue
            pool.remove(k)
            if k.alloy:
                d = d.with_alloy(s, i, k.alloy)
            for stat, lvl in k.levels:
                d = d.with_level(s, i, stat, lvl)
    return d, tuple(pool[:KEPT_MAX])


def carry_alloys(old: Design | None, new: Design) -> Design:
    """`new` as a refit of `old`: the alloys and upgrades of every part that
    stays in the same slot, and (the same frame) the frame's alloy and its
    hardpoints, rows padded with empty slots up to them. New parts and a
    new frame are steel and stock."""
    same = old is not None and old.frame == new.frame
    hull = old.hull_alloy if same else Alloy.STEEL
    extra = old.extra if same else None
    slots = new.slots
    if extra is not None and len(slots) == NSECT and new.frame in FRAMES:
        want = [FRAMES[new.frame].slots[s] + extra[s] for s in range(NSECT)]
        slots = tuple(r + (0,) * max(0, want[s] - len(r)) for s, r in enumerate(slots))
    d = Design(new.frame, slots, None, hull, extra)
    if old is None:
        return d
    mods = []
    for s, row in enumerate(d.slots):
        for i, pid in enumerate(row):
            if pid and s < len(old.slots) and i < len(old.slots[s]) and old.slots[s][i] == pid:
                if old.alloy(s, i):
                    d = d.with_alloy(s, i, old.alloy(s, i))
                mods += [(s, i, stat, lvl) for stat, lvl in old.levels(s, i).items()]
    return dataclasses.replace(d, mods=tuple(sorted(mods)) or None)


@dataclass(frozen=True)
class Template:
    name: str            # <= 16 chars
    blurb: str           # <= 30 chars
    design: Design


def _d(frame: int, *rows: tuple[int, ...]) -> Design:
    return Design(frame, tuple(tuple(r) for r in rows))


# Weapons aim about their section's facing: the starters mount theirs fore
P = PartId
TEMPLATES: tuple[Template, ...] = (
    Template("Skiff Patrol", "Balanced starter: laser+rockets",
             _d(FrameId.SKIFF, (P.LASER, P.ROCKET_POD), (P.FUSION_DRIVE, P.RADIATOR),
                (P.ARMOR, P.RCS), (P.CARGO_HOLD, P.ARMOR), (P.BRIDGE,), (P.FISSION,))),
    Template("Skiff Lancer", "Twin lasers, big reactor",
             _d(FrameId.SKIFF, (P.LASER, P.LASER), (P.FUSION_DRIVE, P.RADIATOR),
                (P.ARMOR, P.RCS), (P.RADIATOR, P.ARMOR), (P.BRIDGE,), (P.FUSION_REACTOR,))),
    Template("Skiff Courier", "Warp 3 explorer, long sensors",
             _d(FrameId.SKIFF, (P.LASER, P.SENSOR), (P.WARP_DRIVE, P.RADIATOR),
                (P.ARMOR, P.RCS), (P.CAPACITOR, P.ARMOR), (P.BRIDGE,), (P.FUSION_REACTOR,))),
    Template("Corvette Warden", "Shielded, rocket barrage",
             _d(FrameId.CORVETTE, (P.LASER, P.ROCKET_POD, P.ROCKET_POD),
                (P.FUSION_DRIVE, P.FUSION_DRIVE, P.RADIATOR),
                (P.SHIELD, P.ARMOR), (P.ARMOR, P.ARMOR), (P.BRIDGE, P.RCS),
                (P.FUSION_REACTOR, P.CARGO_HOLD))),
)
DEFAULT_TEMPLATE = 0

VEX_DESIGN = _d(FrameId.VEX_RAIDER, (P.LASER, P.ROCKET_POD), (P.FUSION_DRIVE, P.RADIATOR),
                (P.ARMOR,), (P.RCS,), (P.BRIDGE,), (P.FISSION,))


def _armed(d: Design, level: int) -> Design:
    """d with every weapon's upgradeable stats at `level` (a boss's guns),
    but for a torpedo tube's magazine (a boss has the one torpedo in it), the
    speed of its rounds (a pilot can still outfly them) and solar pulses (the Sun is upgrade enough)."""
    mods = []
    for sec, i, part in d.parts():
        if part.cat == Cat.WEAPON and part.tech is not None:
            mods += [(int(sec), i, int(stat), level) for stat in part.tech.upgrades
                     if (part.id, stat) != (PartId.TORPEDO_TUBE, StatId.MAGAZINE)
                     and stat != StatId.SPEED and part.id != PartId.SOLAR_PULSE]
    return dataclasses.replace(d, mods=tuple(sorted(mods)) or None)


# Pluto's champion: twin beam lasers and a torpedo tube (one torpedo, no
# spares) fore, burst lasers on the flanks and a tail gun (no blind side to
# sit in), guns upgraded to the top level, armour, a light shield
VEX_CHAMPION_DESIGN = _armed(_d(
    FrameId.VEX_CHAMPION, (P.BEAM_LASER, P.BEAM_LASER, P.TORPEDO_TUBE, P.LIGHT_SHIELD),
    (P.FUSION_DRIVE, P.FUSION_DRIVE, P.BEAM_LASER),  # a tail gun
    (P.BURST_LASER, P.ARMOR), (P.BURST_LASER, P.ARMOR), (P.BRIDGE, P.RADIATOR, P.AUTO_REPAIR),
    (P.FUSION_REACTOR, P.FISSION)), 3).with_level(Section.DORSAL, 2, StatId.REPAIR, 3)
# the Sun's corona: heavy shields both sides, solar pulses fore, dorsal and
# aft (most ships fight it from behind), a rocket pod fore, burst lasers on
# the flanks, all but the pulses upgraded to the top level, a titanium hull
VEX_CORONA_DESIGN = _armed(dataclasses.replace(
    _d(FrameId.VEX_CORONA, (P.SOLAR_PULSE, P.SOLAR_PULSE, P.ROCKET_POD, P.RADIATOR),
       (P.FUSION_DRIVE, P.FUSION_DRIVE, P.SOLAR_PULSE),  # a tail gun
       (P.HEAVY_SHIELD, P.BURST_LASER, P.RADIATOR), (P.HEAVY_SHIELD, P.BURST_LASER, P.RADIATOR),
       (P.BRIDGE, P.SOLAR_PULSE, P.AUTO_REPAIR), (P.FUSION_REACTOR, P.FUSION_REACTOR)),
    hull_alloy=Alloy.TITANIUM), 3).with_level(Section.DORSAL, 2, StatId.REPAIR, 3)
# void space's hunters: a raider's frame with a cloak where its armor was, and a bigger
# reactor to feed it
SHADE_DESIGN = _d(FrameId.VEX_RAIDER, (P.DISRUPTOR, P.LASER), (P.FUSION_DRIVE, P.RADIATOR),
                  (P.CLOAK,), (P.RCS,), (P.BRIDGE,), (P.FUSION_REACTOR,)) \
    .with_level(Section.PORT, 0, StatId.CLOAK, 1)
# what rides the wake of ships at warp (wake.py): a long gun and a short one
GHOST_DESIGN = _d(FrameId.VEX_RAIDER, (P.BEAM_LASER, P.LASER), (P.WARP_DRIVE, P.RADIATOR),
                  (P.ARMOR,), (P.RCS,), (P.BRIDGE,), (P.FUSION_REACTOR,))
# the Umbra: disruptors fore and aft, one torpedo, a shield, a strong cloak and sensors that
# may find a pilot's
UMBRA_DESIGN = _armed(_d(
    FrameId.VEX_CHAMPION, (P.DISRUPTOR, P.DISRUPTOR, P.TORPEDO_TUBE, P.SHIELD),
    (P.FUSION_DRIVE, P.FUSION_DRIVE, P.DISRUPTOR),
    (P.BURST_LASER, P.CLOAK), (P.BURST_LASER, P.SENSOR), (P.BRIDGE, P.RADIATOR, P.AUTO_REPAIR),
    (P.FUSION_REACTOR, P.FUSION_REACTOR)), 2) \
    .with_level(Section.DORSAL, 2, StatId.REPAIR, 3) \
    .with_level(Section.PORT, 1, StatId.CLOAK, 3).with_level(Section.STARBOARD, 1, StatId.RANGE, 3)
# a magnetar's (magnetar.py): Magnars, and their Dynamo with arcs all round
MAGNAR_DESIGN = _d(FrameId.VEX_RAIDER, (P.ARC_CANNON, P.LASER), (P.FUSION_DRIVE, P.RADIATOR),
                   (P.SHIELD,), (P.RCS,), (P.BRIDGE,), (P.FUSION_REACTOR,))
DYNAMO_DESIGN = _armed(dataclasses.replace(
    _d(FrameId.VEX_CORONA, (P.ARC_CANNON, P.LASER, P.TORPEDO_TUBE, P.SHIELD),
       (P.FUSION_DRIVE, P.FUSION_DRIVE, P.ARC_CANNON),
       (P.SHIELD, P.BURST_LASER, P.RADIATOR), (P.SHIELD, P.BURST_LASER, P.RADIATOR),
       (P.BRIDGE, P.ARC_CANNON, P.AUTO_REPAIR), (P.FUSION_REACTOR, P.FUSION_REACTOR)),
    hull_alloy=Alloy.TITANIUM), 2).with_level(Section.DORSAL, 2, StatId.REPAIR, 3)
# a black hole's (singularity.py): Baryx, with a grav torpedo each, and their Maw, whose guns
# reach into modules (disruptors) and burn (plasma)
BARYX_DESIGN = _d(FrameId.VEX_RAIDER, (P.BEAM_LASER, P.TORPEDO_TUBE), (P.FUSION_DRIVE, P.RADIATOR),
                  (P.SHIELD,), (P.RCS,), (P.BRIDGE,), (P.FUSION_REACTOR,))
MAW_DESIGN = _armed(dataclasses.replace(
    _d(FrameId.VEX_CORONA, (P.DISRUPTOR, P.PLASMA_CANNON, P.TORPEDO_TUBE, P.SHIELD),
       (P.FUSION_DRIVE, P.FUSION_DRIVE, P.DISRUPTOR),
       (P.HEAVY_SHIELD, P.BURST_LASER, P.RADIATOR), (P.HEAVY_SHIELD, P.BURST_LASER, P.RADIATOR),
       (P.BRIDGE, P.DISRUPTOR, P.AUTO_REPAIR), (P.FUSION_REACTOR, P.FUSION_REACTOR)),
    hull_alloy=Alloy.TITANIUM), 2).with_level(Section.DORSAL, 2, StatId.REPAIR, 3)
# the Relic's (relic.py): its Custodian, shielded on both sides with guns all round, and the
# Sentinels that feed those shields
CUSTODIAN_DESIGN = _armed(dataclasses.replace(
    _d(FrameId.VEX_CORONA, (P.DISRUPTOR, P.BEAM_LASER, P.TORPEDO_TUBE, P.HEAVY_SHIELD),
       (P.FUSION_DRIVE, P.FUSION_DRIVE, P.DISRUPTOR),
       (P.HEAVY_SHIELD, P.PLASMA_CANNON, P.RADIATOR), (P.HEAVY_SHIELD, P.PLASMA_CANNON, P.RADIATOR),
       (P.BRIDGE, P.DISRUPTOR, P.AUTO_REPAIR), (P.FUSION_REACTOR, P.FUSION_REACTOR)),
    hull_alloy=Alloy.DURASTEEL), 3).with_level(Section.DORSAL, 2, StatId.REPAIR, 3)
SENTINEL_DESIGN = _d(FrameId.VEX_RAIDER, (P.BEAM_LASER, P.LASER), (P.FUSION_DRIVE, P.RADIATOR),
                     (P.SHIELD,), (P.RCS,), (P.BRIDGE,), (P.FUSION_REACTOR,))
# the Time-shifters' ships (fleet.py), guns fore; their tubes hold temporal charges
FLICKER_DESIGN = _d(FrameId.VEX_RAIDER, (P.DISRUPTOR, P.LASER), (P.FUSION_DRIVE, P.FUSION_DRIVE),
                    (P.SHIELD,), (P.RCS,), (P.BRIDGE,), (P.FUSION_REACTOR,))
PARADOX_DESIGN = _d(FrameId.VEX_CHAMPION, (P.DISRUPTOR, P.PLASMA_CANNON, P.DISRUPTOR, P.TORPEDO_TUBE),
                    (P.FUSION_DRIVE, P.FUSION_DRIVE, P.RADIATOR), (P.SHIELD, P.RADIATOR), (P.SHIELD, P.CAPACITOR),
                    (P.BRIDGE, P.RCS, P.CAPACITOR), (P.FUSION_REACTOR, P.FUSION_REACTOR))
MONOLITH_DESIGN = _d(FrameId.VEX_CHAMPION, (P.DISRUPTOR, P.TORPEDO_TUBE, P.HEAVY_SHIELD, P.ARMOR),
                     (P.FUSION_DRIVE, P.FUSION_DRIVE, P.ARMOR), (P.HEAVY_SHIELD, P.ARMOR), (P.HEAVY_SHIELD, P.ARMOR),
                     (P.BRIDGE, P.RADIATOR, P.AUTO_REPAIR), (P.FUSION_REACTOR, P.FUSION_REACTOR))
# who attacks a station whose defenses are tested, in turn, and how many (drill.py): the starters, then two
# corvettes with better guns, and those upgraded
ATTACK_SHIPS = (
    ("AI skiff", 2, TEMPLATES[0].design),
    ("AI corvette", 2, TEMPLATES[3].design),
    ("Raider corvette", 3, _armed(_d(
        FrameId.CORVETTE, (P.BEAM_LASER, P.BURST_LASER, P.DART_RACK), (P.FUSION_DRIVE, P.FUSION_DRIVE, P.RADIATOR),
        (P.SHIELD, P.ARMOR), (P.ARMOR, P.ARMOR), (P.BRIDGE, P.RCS), (P.FUSION_REACTOR, P.RADIATOR)), 2)),
    ("Siege corvette", 4, _armed(dataclasses.replace(_d(
        FrameId.CORVETTE, (P.PLASMA_CANNON, P.PLASMA_CANNON, P.TORPEDO_TUBE),
        (P.FUSION_DRIVE, P.FUSION_DRIVE, P.RADIATOR), (P.HEAVY_SHIELD, P.ARMOR), (P.HEAVY_SHIELD, P.ARMOR),
        (P.BRIDGE, P.RCS), (P.FUSION_REACTOR, P.FUSION_REACTOR)), hull_alloy=Alloy.TITANIUM), 3)),
)

# 5 × 1v1 duels (level 1–5), then 5 siege swarms for the base self-test (drill.py).
# Levels: 1=stock skiff, 2=armed skiff, 3=armed corvette, 4=heavy guns corvette, 5=fully upgraded heavy corvette.
_DUEL_L3 = _armed(_d(
    FrameId.CORVETTE, (P.BEAM_LASER, P.BURST_LASER, P.DART_RACK),
    (P.FUSION_DRIVE, P.FUSION_DRIVE, P.RADIATOR),
    (P.SHIELD, P.ARMOR), (P.ARMOR, P.ARMOR), (P.BRIDGE, P.RCS),
    (P.FUSION_REACTOR, P.CARGO_HOLD)), 1)
_DUEL_L4 = _armed(_d(
    FrameId.CORVETTE, (P.BEAM_LASER, P.PLASMA_CANNON, P.TORPEDO_TUBE),
    (P.FUSION_DRIVE, P.FUSION_DRIVE, P.RADIATOR),
    (P.HEAVY_SHIELD, P.ARMOR), (P.BURST_LASER, P.ARMOR), (P.BRIDGE, P.RCS),
    (P.FUSION_REACTOR, P.FUSION_REACTOR)), 2)
_DUEL_L5 = _armed(dataclasses.replace(_d(
    FrameId.HEAVY_CORVETTE, (P.BEAM_LASER, P.PLASMA_CANNON, P.TORPEDO_TUBE),
    (P.FUSION_DRIVE, P.FUSION_DRIVE, P.RADIATOR),
    (P.HEAVY_SHIELD, P.BURST_LASER, P.ARMOR),
    (P.HEAVY_SHIELD, P.BURST_LASER, P.ARMOR),
    (P.BRIDGE, P.RCS, P.SENSOR),
    (P.FUSION_REACTOR, P.FUSION_REACTOR, P.CAPACITOR)),
    hull_alloy=Alloy.TITANIUM), 4)

DUEL_SHIPS = (
    ("Recruit skiff",    1, TEMPLATES[0].design),              # level 1: stock skiff
    ("Veteran skiff",    1, _armed(TEMPLATES[0].design, 1)),   # level 2: armed skiff
    ("Patrol corvette",  1, _DUEL_L3),                         # level 3: armed corvette
    ("Assault corvette", 1, _DUEL_L4),                         # level 4: heavy guns
    ("Ace corvette",     1, _DUEL_L5),                         # level 5: fully upgraded heavy
)
SIEGE_SHIPS = (
    ("Skiff squad",     3, TEMPLATES[0].design),               # 3 stock skiffs
    ("Skiff wing",      4, _armed(TEMPLATES[0].design, 1)),    # 4 armed skiffs
    ("Corvette patrol", 4, _DUEL_L3),                          # 4 armed corvettes
    ("Siege wing",      5, _DUEL_L4),                          # 5 heavy guns
    ("Assault force",   6, _DUEL_L5),                          # 6 fully upgraded heavies
)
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
    warp: float = 0.0          # max warp factor (tech.ship_warp of the warp engines)
    turn: float = BASE_TURN    # deg/s
    cooling: float = 0.0       # heat/s from radiators at full level
    rockets: int = 0           # ready rounds in all launchers' magazines
    hold_kg: int = 0           # cargo capacity, kg
    shields: float = 0.0       # shield pool
    capacitor: float = 0.0     # PU
    sensor_range: float = SENSOR_BASE   # m at full level
    armor: list[int] = field(default_factory=lambda: [0] * NSECT)
    weapons: int = 0
    thrust: float = 0.0        # N, all engines
    turn_k: float = 0.0        # RCS turning (deg/s x t)
    warp_drives: list = field(default_factory=list)          # each warp engine: (factor, its Drive)


def derive(d: Design) -> Stats:
    """The design's stats: each part's tech (with its upgrades) adds its share."""
    f = FRAMES[d.frame]
    st = Stats(price=f.cost, mass=f.mass, armor=[f.base_armor] * NSECT,
               capacitor=f.capacitor)
    mass = alloy_mass(f.mass + HARDPOINT_T * sum(d.extra or ()), d.hull_alloy)
    for sec, i, p in d.parts():
        a = d.alloy(sec, i)
        st.price += p.cost
        mass += part_mass(p.id, a)
        if p.power < 0:
            st.draw -= p.power
        t = d.tech_at(sec, i)
        t.contribute(st, Fit(int(sec), ALLOYS[a].strength))
        if isinstance(t, Launcher):
            st.rockets += t.mag
        if p.is_weapon:
            st.weapons += 1
    st.warp = min(WARP_TOP, ship_warp(st.warp_drives) * f.swift)
    st.sublight *= f.swift
    st.thrust *= f.drive
    st.turn_k *= f.drive
    st.draw *= f.thrift
    st.mass = round(mass)
    m = max(1, st.mass)
    st.accel = st.thrust / (m * 1000.0)
    st.turn = min(MAX_TURN, BASE_TURN + st.turn_k / m)
    return st


def refit_charge(old: Design | None, new: Design, price=None) -> int:
    """Credits to pay for turning `old` into `new` (negative = refund).
    A new pilot (no old design) pays the full price. `price`: part -> what
    it costs this pilot (advanced.part_price); refunds go by the list price."""
    price = price or (lambda pid: PARTS[pid].cost)
    if old is None:
        return FRAMES[new.frame].cost + sum(price(pid) for pid in new.part_ids())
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
        charge += diff * price(pid) if diff > 0 else diff * PARTS[pid].cost * REFUND_RATE
    return int(round(charge))


def sold_elsewhere(old: Design | None, new: Design, ring: int) -> str:
    """Why the frame of `new` can't be bought where the pilot is ('' if it can, or is
    theirs already): `ring` of the Waypoint they are docked at, -1 if at none."""
    f = FRAMES[new.frame]
    if not f.ring or ring >= f.ring or old is not None and old.frame == new.frame:
        return ""
    return f"{f.name}: a Waypoint in ring {f.ring}+."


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
        if len(row) != f.slots[s] + d.extra_at(s) or len(row) > f.room:
            raise DesignError(f"Wrong slot count: {SECTION_NAMES[s]}.")
        for pid in row:
            if pid == 0:
                continue
            p = PARTS.get(pid)
            if p is None:
                raise DesignError("Unknown part.")
            if not (p.sections >> s) & 1:
                raise DesignError(f"{p.name} can't go {SECTION_NAMES[s]}.")
        if s == Section.AFT and sum(pid in WEAPON_PARTS for pid in row) > AFT_WEAPONS:
            raise DesignError("One weapon aft at most.")
    if d.count(PartId.BRIDGE) != 1:
        raise DesignError("Needs exactly one bridge.")
    if not any(d.count(g) for g in GENERATORS):
        raise DesignError("Needs a generator.")
    if not any(d.count(e) for e in ENGINES):
        raise DesignError("Needs an engine (aft).")
    return derive(d)


__all__ = [n for n in dir() if not n.startswith("_")]
