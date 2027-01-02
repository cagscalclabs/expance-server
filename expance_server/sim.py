"""Authoritative 3-D game simulation (clock.TICK_RATE ticks/s).

The sim knows nothing about sockets. Sessions feed it inputs and pull
messages out of per-player outboxes after each ``step()``.

Space is continuous and metric. Every entity has a sector ``(sx, sy)`` and a
position in metres relative to that sector's centre; crossing a sector edge
moves it into the neighbour (``_wrap``). Relative vectors between entities
are computed with the sector offset (``rel``), so nothing ever needs a
galaxy-wide coordinate.

Ships fly with *flight assist*: the pilot sets a speed (a ladder of sublight
steps up to the engine rating, or a warp factor N for 2^N c) and the engines
push the velocity toward ``set speed x nose``. The approach is the engines'
acceleration plus an exponential term, so dogfight speeds feel like thrust
and 0.3c is reached in seconds rather than weeks.

Power: generators supply PU/s, systems draw it (levels 0..10), a capacitor
buffers the difference, and an empty capacitor means brownout (every system
gets supply/demand). See SHIPS.md.
"""
from __future__ import annotations

import copy
from collections import Counter
import datetime
import dataclasses
import functools
import heapq
import logging
import itertools
import json
import math
import random
from dataclasses import dataclass, field

import numpy as np

from . import blackhole as BH
from . import clock as CK
from . import defaults as D
from . import drill as DR
from . import fairplay as FP
from . import fx as FX
from . import protocol as P
from . import raster as R
from . import vec as V
from . import view as VW
from .policy import AssetPolicy
from .sprites import SpriteCache
from .spatial import MIN_ENTITIES, SpatialIndex
from . import workshop as WS
from . import spar as SQ
from . import shields as SD
from . import stations as SN
from . import panel as PN
from .clock import fticks, ticks
from .fights import FIGHT_QUIET, Fight
from .combat import DK_SHIELDED, GENERATOR_SCRAM_HEAT, HEAT_BASE_DISSIPATION, Damage, HitReport, Hull, section_hit
from . import physics as PH
from . import pointdefense as PD
from .galaxy import (FINAL_RING, MAX_RINGS, HEAT_CLEAR, HOME, LS, SECTOR_HALF, SECTOR_M, STAR_NAMES, VOID, Galaxy,
                     SBody, SectorInfo, ring_of)
from .protocol import (Action, AssetFormat, AssetTag, BodyKind, Channel, Color, ContactKind,
                       Controls, CreditReason, EventKind, StatusFlags, StatusFlags2, System,
                       WarpDrop,
                       WeaponState)
from . import actions as A
from . import advanced as AD
from . import pvp as DU
from . import cloak as CL
from . import endgame as EG
from . import electrum as EL
from . import errands as ER
from . import fabricator as FB
from . import guide as GD
from . import treaty as TY
from . import gas as GA
from . import harvest as HV
from . import glow as GL
from . import qi as QI
from . import magnetar as MG
from . import pulsar as PU
from . import singularity as SG
from . import stellar as ST
from . import supernova as SNV
from . import relic as RE
from . import repair as RP
from . import temporal as TM
from . import void as VD
from . import sensors as SE
from . import intel as IN
from . import transport as TR
from . import temper as TE
from . import wake as WK
from .news import News, lines
from .tech import AIM_MAX, SHIELD_PARTS, WARP_TOP, Collector, Emitter, Launcher, Munition, ship_warp
from .store import POINTS, SharedBook
from .ships import (ALLOYS, AMMO, BLUEPRINT_PAY, ITEM_PRINTS, PERSONAL, print_name, EMITTERS, HOLDS, LASERS, LAUNCHERS, MUNITIONS, SHIELDS, WEAPON_PARTS,
                    C, ENGINES, FRAMES, GENERATORS, ITEMS, PARTS, POD_RELOAD_TICKS,
                    POD_ROCKETS, REFUND_RATE, SECTION_NAMES, SELL_RATE, SENSOR_BASE,
                    SENSOR_PER_ARRAY, START_CREDITS, DAILY_CREDITS, DAILY_PER_STATION, VEX_DESIGN, WARP_DRAW_FACTOR, Design,
                    CUSTODIAN_DESIGN, DYNAMO_DESIGN, GENERATORS, GHOST_DESIGN, MAW_DESIGN, SHADE_DESIGN, UMBRA_DESIGN, VEX_CHAMPION_DESIGN, VEX_CORONA_DESIGN, ItemId,
                    BASE_PARTS, MODULE_ITEM, OUTER_ITEMS, PRACTICE_ITEM, STATION_MODULES, DesignError, ItemCat, PartId, amount,
                    Section, cargo_kg,
                    Alloy, build_plates, fit_module, refit_design, remove_module,
                    validate, REPAIR_SHARE)

SEC_FORE, SEC_PORT, SEC_STBD = Section.FORE, Section.PORT, Section.STARBOARD
SEC_DORSAL, SEC_VENTRAL = Section.DORSAL, Section.VENTRAL
# the per-tick paths test plain ints (an IntFlag & is an enum call each time)
_PITCH_UP, _PITCH_DOWN = int(Controls.PITCH_UP), int(Controls.PITCH_DOWN)
_YAW_LEFT, _YAW_RIGHT = int(Controls.YAW_LEFT), int(Controls.YAW_RIGHT)
_ROLL_LEFT, _ROLL_RIGHT = int(Controls.ROLL_LEFT), int(Controls.ROLL_RIGHT)
_FIRE = int(Controls.FIRE)
_SUBLIGHT_DRIVES = tuple(ENGINES)
_WARP_DRIVES = tuple(pid for pid, d in ENGINES.items() if d.warp > 0)


@functools.lru_cache(maxsize=256)
def _field_scatter(seed: int, radius: float) -> tuple[V.Vec, ...]:
    """The ten far-off dots of an asteroid field, about its centre (fixed
    per field, so worked out once, not per VIEW)."""
    rr = random.Random(seed)
    return tuple((rr.uniform(-1, 1) * radius, rr.uniform(-1, 1) * radius,
                  rr.uniform(-0.3, 0.3) * radius) for _ in range(10))

log = logging.getLogger("expance.sim")

TICK = CK.TICK
# steering replays the pilot's timeline (set_input): bounds on how far the
# client's clock may run ahead of / behind what the server applied, and how
# fast an offset is forgiven (clock drift; 1 ms/s is 1000 ppm)
LEAD_AHEAD = 0.25
LEAD_BEHIND = 0.5
LEAD_FORGIVE = 0.001
INPUT_GAP_MAX = 30.0                # s: a longer gap starts the timeline afresh
# a ship within this range is drawn at least SHIP_MIN_PX (radius) on screen,
# however far: an 11 m Vex is a 2 px dot past 1 km, and fights are at kilometres
SHIP_GROW_RANGE = 12_000.0
SHIP_MIN_PX = 7.0
NSYS = 7
LEVEL_MAX = 10

# ---- flight
SPEED_K = 0.5                     # 1/s exponential part of the speed approach
SPEED_LADDER = ([0.0, 10.0, 25.0, 50.0, 100.0, 150.0, 200.0, 300.0, 500.0,
                 1e3, 2e3, 5e3, 1e4, 2e4, 5e4, 1e5, 2e5, 5e5, 1e6]
                + [k * 0.01 * C for k in (1, 2, 5)]
                + [k * 0.05 * C for k in range(2, 21)])     # .. 1.0c
WARP_MIN = 1.0
WARP_STEP = 0.1
WARP_FIRE_LOCK = ticks(1.0)       # after firing, before warp is allowed
ROLL_FACTOR = 1.5                 # roll rate relative to turn rate
DOCK_EXTRA = 600.0                # m beyond the station radius
DOCK_MAX_SPEED = 30.0             # m/s
DOCK_REPAIR = 0.2 * TICK          # fraction a second, per tick
# ---- orbit (planets). Real gravity from the planet's size and a typical
# density, so orbital speeds and periods are believable (Earth, 3 radii
# out: 4.6 km/s, a 7 h lap).
G = PH.G                          # m^3 / (kg s^2)
ROCKY_DENSITY = PH.ROCKY_DENSITY  # kg/m^3 (Earth-like)
GAS_DENSITY = PH.GAS_DENSITY      # kg/m^3 (Jupiter-like)
GAS_GIANT_R = PH.GAS_GIANT_R      # m: planets bigger than this are gas giants
SITE_TICKS = ticks(10)            # after leaving orbit [y=] opens the station screen for so long
ORBIT_RANGE = 6.0                 # planet radii from the centre (high orbit is 3)
ORBIT_FLOOR = 1.02                # planet radii: no closer (about 130 km up on Earth)
RESPAWN_TICKS = ticks(3.0)
SPAWN_OFFSET = 2500.0             # m from the station
SECTOR_REFRESH = ticks(30)        # SECTOR again this often where bodies move (the chart keeps up)
DUST_MAX_SPEED = 3000.0           # no dust motes above this (they would strobe)

# ---- autopilot
AP_MARGIN = 0.6                   # plan to stop within this fraction of the distance left
AP_ALIGN_DEG = 3.0
AP_DONE = 200.0                   # m from the stop point
AP_STOP_POINT = 5000.0            # m from a point target
AP_STATION_STOP = 300.0           # m beyond a station's radius (inside dock range)
AP_STAR_STOP = 3.0                # star radii, at least
AP_WELL_LS, AP_WELL_SUNS = 100.0, 100      # by a hole of that many suns or more: only so far into its well
STAR_STOP_G = 10.0                # m/s^2: ... and no closer than where the pull is this
AP_BODY_CLEAR = 2.0               # radii: the autopilot keeps this far from a body it passes
AP_GOAL_CLEAR = 2.4               # ... and from the one it is going to (it arrives 3 out)
AP_LOW_CLEAR = 1.15               # ... and at the least, when the goal is low over it
AP_ROUND_RATE = 0.08              # rad/s round it at most (its velocity trails its nose ~2 s)
AP_ROUND_TURN = 0.5               # ... and at most this share of the ship's turn rate
AP_TANGENT = 1.1                  # it passes a body this far beyond that clearance
AP_DETOUR = 1.25                  # it rounds what is in the way this far beyond its edge
WELL_EXIT = 0.25                  # dropped out at a well: slowed to stop in this share of the way down
AP_SURFACE = 0.5                  # the autopilot can always stop in this share of the way to a surface
HEAT_FLUX_K = 6.0                 # heat/s per squared decade of starlight over physics.HEAT_SAFE_FLUX
TIDE_WARN_GAP = ticks(10)         # between warnings of a black hole's tides
HEAT_QUIET = ticks(60)            # one alert for a spell of heat (the HUD's flame does the rest); this long without, and the next is news
AP_HEAT_DOSE = 80.0               # the autopilot goes round a star's heat if crossing it could heat a bare hull this much
TIDAL_K = 2.0                     # structure/s per multiple of physics.TIDAL_SAFE over it
TIDAL_LENGTH = 200.0              # m: the longest ship the autopilot keeps clear of tides
AP_TIDE_CLEAR = 1.5               # x where tides start on it: the autopilot's black-hole stop
FIELD_CORE = 100_000e3            # m: an asteroid field's rocks are in this much of the middle
FIELD_CROSS_S = 30.0              # s: a field's safe speed takes a ship across its core this fast
IMPACT_PATH = 4.0                 # core radii flown there, on average, per rock met
IMPACT_DUST = 0.2                 # dust clouds: as many rocks as that
IMPACT_KG = (1.0, 20.0)           # a rock's mass
IMPACT_DUST_KG = (0.01, 0.5)
IMPACT_REF = 5.0                  # damage of a 10 kg rock met at the field's safe speed
IMPACT_MAX = 100.0                # the most one rock does

# ---- power (PU/s at level 10)
LIFE_DRAW = 1.0
SENSOR_BASE_DRAW = 0.5
SENSOR_ARRAY_DRAW = 2.0
SHIELD_DRAW = 3.0                 # per emitter while recharging
SHIELD_HOLD = 0.1                 # fraction of SHIELD_DRAW while full
WEAPON_DRAW = 0.5                 # per weapon
RADIATOR_DRAW = 0.5
RCS_DRAW = 1.0
ENGINE_IDLE = 0.1                 # fraction of the drive draw when moving at all
GEN_FLOOR = 0.25                  # generator output at 0 hp (online) .. 1.0 at full
SHIELD_RECHARGE = 4.0             # points/s per emitter at level 10
SHIELD_DELAY = ticks(2.0)         # after a hit, before shields recharge
POWER_EVERY = ticks(0.5)          # POWER to the client this often
FIRE_AT_WILL_PU = 5.0             # the order's own cost, from the capacitor
BLACKOUT_RESTART = 0.25           # out of power: systems come back at this capacitor share

# ---- weapons (see SHIPS.md for the balance notes)
# per-weapon numbers live in ships.LASERS / LAUNCHERS / SHIELDS; these are the
# Pulse laser's and Rocket pod's (the Vex fit and the older tests use them)
_PULSE = EMITTERS[PartId.LASER]
_POD = MUNITIONS[AMMO[PartId.ROCKET_POD]]     # the homing rocket
LASER_RANGE = _PULSE.range
LASER_FULL = _PULSE.full          # full damage inside this range
LASER_THERMAL = _PULSE.thermal
LASER_THERMAL_FAR = _PULSE.thermal_far
LASER_COOLDOWN = _PULSE.cooldown  # ticks
LASER_ENERGY = _PULSE.energy      # PU per shot, from the capacitor
LASER_SELF_HEAT = _PULSE.heat
LASER_ASSIST_DEG = 2.5            # aim assist cone beyond the target silhouette
LASER_GIMBAL_DEG = 12.0           # mounts swivel onto the *selected* target this far
LASER_BOLT_SPEED = _PULSE.speed   # m/s (rockets top out near 600): 2 s for the full range,
                                  # so a bolt is seen crossing the space to its target
BOLT_STREAK = _PULSE.streak       # m: a bolt's streak, two ticks of travel (motion blur:
                                  # the calculator shows 4-10 VIEWs/s, so it bridges skipped ones)
ROCKET_COOLDOWN = LAUNCHERS[PartId.ROCKET_POD].cooldown
ROCKET_LAUNCH_SPEED = _POD.launch_speed   # m/s added along the nose
ROCKET_ACCEL = _POD.accel
ROCKET_MAX_SPEED = _POD.max_speed         # relative to launch velocity
ROCKET_BURN = _POD.burn                   # ticks of fuel (12 s)
ROCKET_TTL = _POD.ttl
EFFECT_MAX_PX = 64.0              # an explosion on your own hull must not blank the view
SPARK_M = 9.0                     # m: effect radii
BLAST_M = 30.0
DEATH_SCALE = 2.2                 # x the ship's radius
ROCKET_TURN_DEG = _POD.turn               # deg/s homing
ROCKET_FUSE = _POD.fuse                   # m proximity fuse (+ target radius)
ROCKET_LOCK_RANGE = _POD.lock_range
ROCKET_LOCK_CONE_DEG = 30.0   # Vex launch a rocket only this near the nose (firing discipline; the pod's arc is wider)
ROCKET_DAMAGE = Damage(thermal=0.0, kinetic=_POD.kinetic, explosive=_POD.explosive)
ROCKET_TRAIL = 6                  # exhaust puffs: the rocket's last positions,
TRAIL_EVERY = ticks(0.1)          # one every this many ticks

# ---- Vex AI
STREAM_S = 0.6                    # shots of one gun this close behind each other are drawn as one
STREAM_COS = math.cos(math.radians(3.0))   # ... while they fly the same way
BOLT_TRACK_DEG_S = 1.0            # how fast a bolt can bend onto its target
NO_TARGET_GAP = ticks(4)          # between two "holding fire" lines
BOLT_HIT_PAD = 4.0                # m beyond the target's radius still hits
VEX_SENSOR = 15000.0
VEX_LASER_CONE_DEG = 12.0         # fires within its mounts' swivel (LASER_GIMBAL_DEG)
VEX_LASER_COOLDOWN = fticks(0.7)
VEX_ROCKET_COOLDOWN = ticks(10.0)
VEX_ATTACK_SPEED = 260.0          # attack run (cruise in from afar)
VEX_CIRCLE_SPEED = 260.0          # circling the target
VEX_EVADE_SPEED = 360.0           # jinking out of the target's sights
VEX_EXTEND_SPEED = 300.0          # breaking away after a pass
VEX_SLOW_SPEED = 60.0
VEX_PATROL_SPEED = 40.0
# fights are fought at kilometres, where the weapons reach (pulse laser 4 km)
VEX_ORBIT_R = 2500.0              # m: the circle a Vex flies around its target
VEX_BREAK_R = 900.0               # m: closer than this, the attack run breaks off
VEX_BREAK_S = 3.0                 # s: ... or this close to impact at the closing speed
VEX_EXTEND_R = 4500.0             # m: extend out to this before turning back in
VEX_CLOSE_R = 1600.0              # m: the attack run slows to circling speed inside this
VEX_MIN_SEP = 400.0               # m: never closer (collision avoidance)
VEX_THREAT_DEG = 9.0              # the target's nose this close: in its sights
VEX_COMMIT_DEG = 30.0             # an attack run this lined up holds its nerve
VEX_EVADE_CHANCE = CK.chance(0.335)  # per tick in the sights, a third a second (always, if just hit)
# committed to an attack run, a hit breaks it 72% of the time (the chance is
# rolled on every tick of the hit window, so it is spread across them)
VEX_EVADE_HIT_CHANCE = 1.0 - 0.275 ** (1.0 / (ticks(0.2) + 1))
VEX_EVADE_COOLDOWN = ticks(3.0)   # between evasions
VEX_JINK_TICKS = ticks(0.7)       # each jink before reversing
VEX_LEASH = 60_000.0              # roaming Vex turn back toward their post beyond this
VEX_DETECT = 60_000.0             # m: a Vex notices ships (not in warp) this close
# Vex only exist and move near pilots. A post spawns its garrison the first
# time a pilot comes within that pilot's wake range of it, and a Vex with no
# pilot within wake range of it stops where it is and isn't stepped at all.
# A pilot's wake range is beyond anything they could see a Vex at (their
# ship detection range) and beyond a Vex's own interest (VEX_FORGET), so
# nobody sees one appear or freeze. Checked every VEX_WAKE_TICKS.
VEX_WAKE_MARGIN = 1.25
VEX_WAKE_TICKS = ticks(1.0)
MIN_INDEXED_PILOTS = 8           # small crews use a direct scan
VEX_FORGET = 120_000.0            # m: ... and loses interest in them beyond this
VEX_ROAM_R = 40_000.0             # m: roaming waypoints around the post
VEX_ROAM_SPEED = 400.0
VEX_ROAM_DONE = 1500.0            # m from a waypoint: pick the next one
VEX_ROAM_TICKS = ticks(120)       # ... or after this long
VEX_INSPECT_R = 3000.0            # m: an investigating Vex shadows a ship this close
VEX_INSPECT_TICKS = (ticks(5), ticks(11))   # it shadows before it makes up its mind
VEX_INSPECT_MAX = ticks(240)      # gives up if it cannot catch the ship
VEX_HOSTILE_CHANCE = 0.55         # ... then it attacks, else it withdraws
VEX_WITHDRAW_SPEED = 900.0
VEX_WITHDRAW_TICKS = ticks(15)
VEX_WARY_TICKS = ticks(90)        # after withdrawing it leaves that ship alone this long
VEX_CALL_R = 15_000.0             # m: a Vex under fire brings its mates within this
ALERT_GAP = ticks(3.0)            # between hostile alerts to one pilot
TRAINING_FIRE_SLOWDOWN = 2      # training drones: half laser rate, no rockets,
TRAINING_SPEED = 0.5            # half speed in a dogfight,
TRAINING_TURN = 0.5             # half turn rate (any stock ship out-turns it),
TRAINING_RANGE = 1.0            # fight ranges (the base ones are already kilometres),
TRAINING_EVADE = 0.5            # and half as quick to jink;
TRAINING_JINK_TICKS = ticks(1.5)  # each jink leg and
TRAINING_EVADE_COOLDOWN = ticks(6.0)  # the gap between evasions leave a human time to react
VEX_ROCKET_MIN, VEX_ROCKET_MAX = 2000.0, 6500.0
VEX_RESPAWN_TICKS = ticks(90)     # only while no player is near the sector
# A post wakes with one Vex. Reinforcements come one at a time: every
# VEX_REINFORCE_TICKS while a pilot is near the post it rolls for one more,
# each roll less likely than the last (the chance of the 2nd, 3rd, 4th, 5th
# Vex), and a failed roll ends the chain. Losing a Vex reopens it, at the
# better odds of the smaller count. The garrison's count is the hard cap.
# So: 1 Vex all but always, 2 about a third of the time, 3 rarely (~9 %),
# 4 almost never (~1 %).
VEX_REINFORCE_TICKS = ticks(120)  # between rolls
VEX_REINFORCE_CHANCE = (0.35, 0.25, 0.10, 0.02)
TRAINING_RESPAWN_TICKS = ticks(20)
TRAINING_DISTANCE = 3500.0

# ---- sensors / messages / economy
RADAR_RANGE = 12000.0
SHIP_DETECT = 20.0                # ships (drive signatures) show this many sensor ranges out
FOE_MEMORY = ticks(60)            # a player who shot at you counts as hostile ...
GRUDGE = ticks(600)               # ... and shows as one who attacked you (CONTACTS)
INTERCEPT_STOP = 2500.0           # m: an intercept course ends this close to the ship
FOLLOW_DIST = 2000.0              # m: follow mode paces the locked ship at most this far back,
FOLLOW_DIST_MIN = 800.0           # at least this far (no ramming), and in between at
FOLLOW_FULL_SHARE = 0.8           # this share of the selected emitter's full-damage range
FOLLOW_DIST_LAUNCHER = 1500.0     # m: with a launcher selected
FOLLOW_K = 0.5                    # 1/s: m/s of closing speed per m off that distance
FOLLOW_SENSORS = 0.5              # follow mode needs sensors above this effectiveness
# combat modes while engaged (X,T,θ,n locks and follows; keys 1-3 pick the mode)
ATK_Z80, ATK_EZ80, DEFENSE = 0, 1, 2  # turn the selected weapon to bear / pilot steers and
#                                     the guns that bear are selected / strongest shield to the foe
COMBAT_MODES = ("ATK Z80", "ATK eZ80", "DEFENSE")
GUARD_KEEP = 0.8                  # DEFENSE keeps its facing until another is this much stronger
CONTACTS_EVERY = ticks(0.5)       # CONTACTS to the client this often
TARGET_RANGE = 30000.0
DRAW_SHIP_RANGE = 200_000.0       # m: farther ships are not drawn
ROUND_BODIES = (BodyKind.STAR, BodyKind.PLANET, BodyKind.NEBULA, BodyKind.BLACK_HOLE)
HALO_ROOM = (1, 6)                 # primitives, bytes: the light's halo (glow.halo) goes in last
# (primitives, bytes) held per round body: a disc + its ring, or a texture
BODY_RESERVE = (2, 2 * (1 + max(P.OP_SIZES[VW.Op.DISC], P.OP_SIZES[VW.Op.SPRITE])))
MAX_RESERVED_BODIES = 8
INSIDE_MAX = ticks(7)              # past a horizon, the centre has a ship by then however big the hole
HOLE_NEAR = 20.0                       # horizon radii: in here relativity adds to a hole's pull (_plunge)
HOLE_STEP = 0.03                       # ... and a ship moves by at most this share of its distance at a time
HOLE_CORE = 0.01                       # of a horizon's radius: as good as the centre (1 ms from it)
CLAIM_TICKS = ticks(4.5)           # ... and its pilot sees red, then nothing, for so long
CLAIM_RGB = (150, 14, 6)
SCAN_COOLDOWN = ticks(1.0)
MISSION_RETRY_TICKS = ticks(5.0)
PRACTICE_CLEAR = 3_000.0          # m clear of the station's ring before a practice drone launches
PRACTICE_QUIET = ticks(60)        # without a shot or hit: the drone is recalled
PRACTICE_LEASH = 30_000.0         # m: flying this far from the drone ends practice
INCOMING_RANGE = 4_000.0          # m: a round homing on you this close sets off an alert
INCOMING_GAP = ticks(2.0)         # between incoming-round alerts to one pilot
MISSION_MAX_KILLS = 3
MISSION_RING = 2                  # sectors searched for patrol orders
BOUNTY = 400                      # mean credits a destroyed Vex pays its killer
BOUNTY_SPREAD = 200               # +- (uniform)
# salvage from a destroyed Vex, straight into the killer's hold:
# (alloy, chance, fewest, most) plates
def _vex_salvage(ring: int) -> tuple:
    """Drop table for a Vex at this ring: (alloy, base_chance, lo, hi).
    Steel dominates near home; titanium and durasteel odds climb each ring out."""
    t = min(ring, MAX_RINGS) / MAX_RINGS
    return (
        (Alloy.STEEL,     0.90 - 0.30 * t, 2, 5),
        (Alloy.TITANIUM,  0.08 + 0.42 * t, 1, 2 + ring // 3),
        (Alloy.DURASTEEL, 0.02 + 0.28 * t, 1, 1 + ring // 4),
    )
VEX_LEVEL_MIN, VEX_LEVEL_MAX = 0.2, 9.0   # garrison levels (galaxy.Garrison.level)
SAFE_ZONE = 20_000.0              # m around a station: no player-vs-player damage
VEX_RESPAWN_CLEAR = 100_000.0     # m: one-sector worlds respawn a garrison once no
                                  # player is this close to it
# patrol pay: MISSION_PAY_PER_LEVEL a Vex destroyed, times its level (how
# tough it is: its hull scales with it), at least MISSION_PAY_MIN a patrol
RING_PAY = 0.25                   # bounties and patrols pay this much more each ring out (ring_pay)
MISSION_PAY_PER_LEVEL = 1500
MISSION_PAY_MIN = 1000
MISSION_PAY = MISSION_PAY_PER_LEVEL   # (a level-1 Vex)
# which posts a pilot is sent to: up to this level for a new pilot, and
# MISSION_LEVEL_STEP higher for each patrol they have flown
MISSION_LEVEL_START = 0.6
MISSION_LEVEL_STEP = 0.35
MISSION_EXCLUDE = frozenset({"Pluto"})   # its champion's post (a boss, not a patrol)

PLAYER, HOSTILE, NEUTRAL = (P.ContactKind.PLAYER, P.ContactKind.HOSTILE,
                           P.ContactKind.NEUTRAL)
STARBASE = P.ContactKind.STARBASE     # a player station (stations.py)


def pct(v: float, vmax: float) -> int:
    if vmax <= 0:
        return 0
    return int(round(max(0.0, min(100.0, v * 100.0 / vmax))))


# the gravity indicator (STATUS grav): the pull as a share of what the drive
# holds against; below both floors there is no meaningful gravity (no line)
GRAV_MIN_G = 0.05                 # m/s^2
GRAV_SHOW = 0.05                  # of the drive's tolerance
GRAV_WARN = 0.90                  # this share or more: red, and a warning
GRAV_REARM = 0.80                 # back under this: the warning may come again
GRAV_WARN_S = 15.0                # s between warnings while it stays above
COLLIDE_LEAD_S = 5.0              # warn this long before full braking could no longer stop short
COLLIDE_REARM_S = 8.0             # clear again with this much in hand (or off the collision course)
COLLIDE_HORIZON_S = 30.0          # unable to brake: warn this long before impact
COLLIDE_WARN_S = 10.0             # s between warnings while it lasts


def u8_angle(x: float, y: float) -> int:
    """Chart angle (0 = +x, 64 = +y) of a vector's x/y components."""
    if x == 0 and y == 0:
        return 0
    return int(round(math.atan2(y, x) * 256 / math.tau)) & 0xFF


def u32(v: float) -> int:
    return max(0, min(0xFFFFFFFF, int(v)))


def body_name(info: SectorInfo, idx: int) -> str:
    """"Planet 2", "Asteroid field 1": kind + 1-based ordinal (the client
    names bodies the same way)."""
    b = info.bodies[idx]
    if b.name:
        return b.name
    n = sum(1 for x in info.bodies[:idx + 1] if x.kind == b.kind)
    name = {BodyKind.STAR: "Star", BodyKind.PLANET: "Planet", BodyKind.STATION: "Station",
            BodyKind.ASTEROIDS: "Asteroid field", BodyKind.NEBULA: "Nebula",
            BodyKind.BLACK_HOLE: "Black hole"}[b.kind]
    return f"{name} {n}"


@dataclass(eq=False)
class Weapon:
    """A fitted weapon: its part's tech as built (tech.Emitter / Launcher,
    upgrades applied) and its state. Firing is the tech's: tech.fire."""
    part: int
    module_index: int      # index into hull.modules
    tech: Emitter | Launcher | None = None
    section: int = 0       # where it is mounted (its arc faces that way)
    slot: int = 0
    munition: int = 0      # launchers: the round it loads (an item of its family)
    cooldown: float = 0.0  # ticks until it may fire (fractions carry over)
    mag: int = 0           # launchers: ready rounds (fires from here)
    reload: int = 0        # ticks until the next round comes up from the hold
    salvo: int = 0         # fire at will: shots / rounds still to fire
    last: int = 0          # several ships locked: the one its last shot was for

    def __post_init__(self) -> None:
        if self.tech is None:
            self.tech = PARTS[self.part].tech
        if not self.munition and self.part in AMMO:
            self.munition = AMMO[self.part]

    @property
    def ammo(self) -> int | None:
        """The item this weapon fires and reloads, or None (energy weapons)."""
        return self.munition or None


@dataclass
class Course:
    sx: int
    sy: int
    body: int              # 0xFF = sector centre
    pos: V.Vec             # target point in its sector
    stop: float            # m short of pos
    ship: int = 0          # intercept: the ship followed (pos tracks it), else 0
    follow: bool = False   # engaged (follow mode): stay on `ship` (never arrives), sublight only
    manual: bool = False   # engaged: the pilot's speed keys took the throttle (set_speed)
    guard: int = -1        # engaged, DEFENSE: the section kept toward the enemy
    seek: bool = False     # an intercept that needs no contact: a spar's (spar.py)
    rounding: float = 0.0  # going round a body close by: m, its speed limit a rad/s, else 0


@dataclass
class Orbit:
    body: int              # index into the sector's bodies
    centre: V.Vec          # the planet, in the ship's sector coordinates
    axis: V.Vec            # unit normal of the orbital plane
    radius: float          # m from the centre
    speed: float           # m/s, circular


def orbital_speed(planet_radius: float, r: float) -> float:
    """Circular orbit speed (m/s) at r metres from a planet's centre."""
    rho = GAS_DENSITY if planet_radius > GAS_GIANT_R else ROCKY_DENSITY
    gm = G * rho * 4.0 / 3.0 * math.pi * planet_radius ** 3
    return math.sqrt(gm / r)


@dataclass(eq=False)
class Ship:
    id: int
    kind: int              # ContactKind.PLAYER / HOSTILE
    name: str
    sx: int
    sy: int
    pos: V.Vec
    design: Design
    hull: Hull
    frame: V.Frame = field(default_factory=V.Frame)
    vel: V.Vec = V.ZERO
    set_speed: float = 0.0
    warp: bool = False
    warp_set: float = WARP_MIN
    capacitor: float = 0.0
    # shield charge per facet: each section with a working emitter is a
    # facet, covering the hits nearest its axis (see facet_for); `shield`
    # is their total
    facets: dict[int, float] = field(default_factory=dict)
    shield_face: bool = False      # the charge follows the locked ships (shields.step) ...
    facing: dict[int, int] = field(default_factory=dict)      # ... each one's id -> the facet facing it
    shield_cd: int = 0
    levels: list[int] = field(default_factory=lambda: [LEVEL_MAX] * NSYS)
    req: list[float] = field(default_factory=lambda: [0.0] * NSYS)   # PU/s asked
    reach_gain: float = 1.0   # its sensor arrays': x the reach of its weapons (Sim._reach_gain)
    mending: int = -1      # the module its auto-repair is on (repair.py)
    ratio: float = 1.0     # supply / demand when the capacitor is empty
    blackout: bool = False  # out of power: everything dead until the capacitor is at 25 %
    gen: float = 0.0       # PU/s produced this tick
    gen_full: float = 0.0  # PU/s its reactors would make here undamaged, all running
    cargo: dict[int, int] = field(default_factory=dict)   # item id -> count (players:
    #                        the PlayerState's dict, so it persists)
    controls: int = 0
    seq: int = 0
    turned: float = 0.0    # s of this tick interval already turned (INPUTs between ticks)
    # steering replays the pilot's own timeline (INPUT `t`, the client's ms):
    held: float = 0.0      # s the current INPUT's controls have been applied
    sent_ms: int | None = None   # client clock when it sent the current INPUT
    lead: float = 0.0      # s the client's timeline is ahead of what was applied
    weapons: list[Weapon] = field(default_factory=list)
    weapon_sel: int = 0
    weapon_none: bool = False   # ATK eZ80: nothing bears, nothing selected (STATUS 0xFF)
    combat_mode: int = 0        # ATK_Z80 / ATK_EZ80 / DEFENSE (kept between engagements)
    loadout: dict[tuple[int, int], int] = field(default_factory=dict)  # (sec, slot) -> munition
    target: int = 0
    multi: bool = False         # multi-target: lock as many as the sensors keep (lock_max)
    extra: list[int] = field(default_factory=list)   # ... those besides `target` (_step_locks)
    aim: int = 0                # ... the one the shot being fired is for (_fire)
    point_defense: bool = False  # ACTION 20: its lasers shoot at incoming rounds (pointdefense.py)
    third_person: bool = True
    docked: int | None = None
    orbit: Orbit | None = None
    left_orbit: int = -10_000   # tick [y=] last took it out of orbit
    ref: int = -2           # the body it moves with (Sim.frame_at; -1: the sector, -2: not placed yet)
    fall: V.Vec = V.ZERO    # m/s it has been pulled off its course (a pull the drive cannot hold)
    g: V.Vec = V.ZERO       # the pull on it last step (m/s^2; zero in warp)
    g_hold: float = 0.0     # m/s^2 its drive could hold against then (its tolerance)
    g_alarm: bool = False   # the gravity warning is on (until the pull eases, GRAV_REARM)
    g_warned: int = -10_000         # tick of its last gravity warning
    collide: bool = False           # on course into a body, too fast to stop (STATUS COLLIDE)
    c_warned: int = -10_000         # tick of its last collision warning
    tide_warned: int = -10_000      # tick of its last warning of tides
    inside: int = 0                 # the tick it crossed a black hole's horizon (0: it has not)
    claimed: bool = False           # a black hole's centre has it (until it respawns)
    heat_felt: dict[str, int] = field(default_factory=dict)     # by cause: tick it last heated it (Sim.warn_heat)
    heat_src: str = ""              # the star heating its hull lately, and when
    heat_at: int = -10_000
    lit_at: int = -10_000           # tick a star's light was last too strong for it (HUD: Overheat)
    in_field: int = -1              # the asteroid field core it is in
    dock_req: int | None = None    # [y=] in range while too fast: dock once slow
    berth: int = 0                 # docked at a player station: its id (docked: its chart index)
    destroyed_ticks: int = 0
    scan_cd: int = 0
    last_hit: int = -10_000
    last_fire: int = -10_000
    course: Course | None = None
    ap_speed: float = 0.0          # autopilot overrides while a course is set
    ap_warp: float | None = None
    ap_brake: bool = False         # the autopilot is above its braking curve: stopping
    training: bool = False
    practice: bool = False  # a practice drone (booked at a station; see Practice)
    level: float = 1.0      # Vex: strength of its garrison (galaxy.Garrison.level)
    boss: Boss | None = None  # a Vex boss (BOSSES)
    led: set[int] = field(default_factory=set)   # a boss: pilots its wake carries (told once)
    fought: set[str] = field(default_factory=set)   # a boss: callsigns (lower) that damaged it
    awake: bool = True      # Vex: a pilot is in wake range (else not stepped; see VEX_WAKE_MARGIN)
    owner: int = 0          # training/practice drones: the pilot it was spawned for
    post: tuple[int, int, V.Vec] | None = None    # Vex: garrison sector + position
    garrison: tuple[int, int, int] | None = None  # Vex: (sx, sy, body index)
    ai: int = 0             # Vex combat mode (AI_*)
    ai_t: int = 0           # ticks left in that mode
    ai_dir: V.Vec = V.ZERO  # EXTEND: heading out; EVADE: jink direction
    ai_axis: V.Vec = (0.0, 0.0, 1.0)  # CIRCLE: the axis it circles the target about
    ai_cd: int = 0          # ticks until it may evade again
    hostile: set[int] = field(default_factory=set)        # Vex: players it attacks
    wary: dict[int, int] = field(default_factory=dict)    # Vex: player -> tick it may look again
    focus: int = 0          # Vex: the ship it is investigating / withdrawing from
    waypoint: V.Vec | None = None  # Vex: roaming destination (sector coordinates)
    ai_age: int = 0         # Vex: ticks in INSPECT (gives up after VEX_INSPECT_MAX)
    clan: str = "Vex"       # HOSTILE: whose ship it is
    might: float = 1.0      # HOSTILE: the damage it does, times this (galaxy.danger)
    ward: float = 1.0       # a station: its shields' pool and recharge, times this (stations.STATION_WARD)
    # at warp with another ship (wake.py). A Ghost: the pilot whose wake it rides, where in it
    # (behind, right, up of that ship) and the warp factor it keeps up with
    wake: int = 0
    offset: V.Vec = V.ZERO
    drift: V.Vec = V.ZERO   # m/s relative to the warp field it is in
    drift_at: V.Vec | None = None
    warp_top: float = 0.0
    dropped: int = 0        # why it last left warp (WarpDrop)
    # the cloaking device (cloak.py): switched on, hidden now, and since when
    cloak_on: bool = False
    cloaked: bool = False
    cloak_at: int = 0
    scans: dict[int, tuple[int, bool]] = field(default_factory=dict)   # cloaked ship's id ->
    #                         (tick its next check is due, this ship's sensors have it)
    rewinds: bool = False   # a base that turns back time (temporal.py)
    raid: int = 0           # HOSTILE: the station it is out to destroy (endgame.py)
    craft: int = 0          # HOSTILE: which of the Time-shifters' fleet it is (fleet.Craft.id)
    fragment: int = 0       # HOSTILE: supernova ejecta fragment id (supernova.py)
    flee_at: int = 0        # ... and the tick it broke off, hurt
    pace: float = 1.0       # HOSTILE: x how fast it flies in a fight
    drill: int = 0          # ... only to test it (drill.py)
    watch: int = 0          # a pilot's: the station's ship they watch being tested
    # treaties (treaty.py)
    ally: int = 0           # HOSTILE: a boss that flies with this pilot
    errand: int = 0         # a planet mission's ship: the pilot whose it is (errands.py)
    peaceful: bool = False  # ... one that does not fight unless it is shot at
    spar: int = 0           # a pilot's opponent in the dogfight they agreed to, while it is on (spar.py)
    parley: int = 0         # HOSTILE: it holds its fire on this pilot, for now
    unpaid: bool = False    # HOSTILE: nothing to be had for destroying it
    peace: frozenset[str] = frozenset()   # a pilot's: the sectors (treaty.land_key) that are friends
    truce: str = ""         # ... and the one that talks with them now
    # reactor gas (gas.py): kg of each in the tank; None: the server's ships need none
    gas: dict[int, float] | None = None
    gas_use: float = 0.0    # PU/s of what it burns now, at Efficiency 0
    gas_warned: int = 0     # the last warning given
    gas_from: tuple[int, int] | None = None   # collecting: (gas, body) ...
    gas_got: int = 0        # ... kg so far
    gas_acc: float = 0.0
    gas_full: bool = False
    ore_from: int | None = None    # electrum.py: the body it is collecting by, ...
    ore_got: int = 0               # ... pieces so far, and seconds toward the next
    ore_s: int = 0
    ore_full: bool = False
    void_cloud: int | None = None  # void.py: dark-energy cluster it is inside
    void_got: int = 0              # ... exotic particles collected so far
    void_s: int = 0
    void_full: bool = False
    void_exposure: int = 0         # ... seconds lingering in exotic matter
    void_pinged: tuple[int, int] | None = None  # last void sector whose clusters were reported
    active_intrusion: dict | None = None   # transport.py: running intrusion state dict, or None

    @property
    def model(self) -> int:
        return FRAMES[self.design.frame].model

    @property
    def radius(self) -> float:
        if self.fragment:
            return SNV.FRAG_RADIUS
        if self.kind == STARBASE:
            return SN.STATION_RADIUS
        return VW.model_radius(self.model)

    @property
    def is_player(self) -> bool:
        return self.kind == PLAYER

    @property
    def destroyed(self) -> bool:
        return self.destroyed_ticks > 0 or self.hull.dead

    @property
    def in_space(self) -> bool:
        return not self.destroyed

    @property
    def speed(self) -> float:
        return V.length(self.vel)

    @property
    def seen_vel(self) -> V.Vec:
        """Its velocity to those it shares a warp field with (else its own)."""
        return self.drift if self.warp else self.vel

    def facet_max(self) -> dict[int, float]:
        """Section -> shield pool of its working emitters, each scaled by
        its module's condition. Emitters in one section make one facet."""
        out: dict[int, float] = {}
        for part in SHIELDS:
            for m in self.hull.working(part):
                if m.efficiency > 0:
                    out[m.section] = out.get(m.section, 0.0) + m.tech.pool * m.efficiency * self.ward
        return out

    @property
    def shield(self) -> float:
        return sum(self.facets.values())

    @shield.setter
    def shield(self, value: float) -> None:
        """Set the total charge, shared across the facets by their pools."""
        fmax = self.facet_max()
        total = sum(fmax.values())
        self.facets = {sec: max(0.0, value) * m / total for sec, m in fmax.items()} \
            if total > 0 else {}

    def facet_for(self, body_dir: V.Vec, fmax: dict[int, float] | None = None) -> int | None:
        """The facet covering a hit from body direction `body_dir` (toward
        the source): the facet whose section axis is nearest it. One facet
        covers the whole ship, two split it in half, and so on up to six.
        Ties (a hit square between two facets) go to the stronger."""
        fmax = self.facet_max() if fmax is None else fmax
        best, key = None, None
        for sec in set(fmax) | set(self.facets):
            ax = A.SECTION_AXES[sec]
            k = (round(V.dot(ax, body_dir), 6), self.facets.get(sec, 0.0))
            if key is None or k > key:
                best, key = sec, k
        return best

    def eff(self, system: int) -> float:
        """0..1 power the system actually gets (level x brownout)."""
        if system == System.LIFE:
            return self.ratio
        return self.levels[system] / LEVEL_MAX * self.ratio


@dataclass(eq=False)
class Rocket:
    id: int
    owner: int
    faction: int
    sx: int
    sy: int
    pos: V.Vec
    vel: V.Vec
    base_vel: V.Vec
    target: int
    fuel: int = ROCKET_BURN
    ttl: int = ROCKET_TTL
    trail: list = field(default_factory=list)   # [(sx, sy, pos)], oldest first
    spec: Munition = _POD           # what kind of round (tech.Munition)
    name: str = "launcher"          # what fired it (fight statistics)
    warned: bool = False            # its target has had the incoming alert
    side: int = 0                   # an ally's: the pilot it flies with (treaty.py)
    wake: int = 0                   # fired at warp: the pilot whose wake it flies in (wake.py)
    ref: int = -1                   # the body it moves with (its launcher's)
    hp: float = 0.0                 # left before point defense has it (pointdefense.py)

    def __post_init__(self) -> None:
        self.hp = self.hp or self.spec.tough


@dataclass(eq=False)
class Bolt:
    """A laser bolt in flight. It leaves aimed at where its target will be
    (lead), steers a little (BOLT_TRACK_DEG_S) and hits only if it passes
    through the target: a ship that changes course after the shot can
    dodge it."""
    id: int
    owner: int
    team: int               # fx.TEAM_PLAYER / TEAM_VEX (films record it; its colour is its weapon's)
    sx: int
    sy: int
    pos: V.Vec
    dir: V.Vec
    target: int             # 0: a miss, flying out to LASER_RANGE
    offset: V.Vec           # aim point relative to the target's centre
    amount: float = 0.0     # damage it does (spec.hit applies it)
    travelled: float = 0.0
    spec: Emitter = _PULSE          # what fired it (speed, range, look, hit)
    name: str = "laser"             # what fired it (fight statistics)
    ref: int = -1                   # the body it moves with (its shooter's)
    section: int = SEC_FORE         # the mount it left (views draw it from there: _bolt_seen)
    reach: float = 0.0              # m to what it was aimed at (a miss: its range)
    wake: int = 0                   # as Rocket's
    round: int = 0                  # point defense: the round it will hit (target: 0)

    @property
    def vel(self) -> V.Vec:
        return V.mul(self.dir, self.spec.speed)


AI_PATROL, AI_ATTACK, AI_CIRCLE, AI_EVADE, AI_EXTEND, AI_INSPECT, AI_WITHDRAW = range(7)
AI_NAMES = ("patrol", "attack", "circle", "evade", "extend", "inspect", "withdraw")


# what gives points only once in a pilot's life: a boss's key (or the invasion's end) ->
# ((what is noted in PlayerState.feats, kind (store.POINTS), how many), ...). A second row is
# what was added later: who has had the first gets it the next time they do it.
FEATS = {
    "champion": (("champion", "combat", 1),),
    "corona": (("corona", "combat", 1), ("corona+", "combat", 1)),
    RE.KEY: ((RE.KEY, "combat", 2), (RE.KEY + "+", "combat", 3)),
    EG.FEAT: ((EG.FEAT, "combat", 3),),
}
HUNT_POINTS, HUNT_RINGS = 2, 3       # combat points for the boss of a hunt (void.Voids), and one more every so many rings


def feat_points(feat: str) -> tuple[tuple[str, str, int], ...]:
    """The rows (as FEATS has them) of a feat, () if it gives nothing. The bosses that every
    ring has (key "kind:x,y") give theirs once in each of their sectors: the further out, the
    tougher they are and the more it is."""
    if feat in FEATS:
        return FEATS[feat]
    kind, _, at = feat.partition(":")
    if kind not in (VOID, MG.MAGNETAR, SG.SINGULAR) or not at:
        return ()
    sx, sy = (int(v) for v in at.split(","))
    n = HUNT_POINTS + (max(1, ring_of(sx, sy)) - 1) // HUNT_RINGS
    return ((feat, "stealth", VD.STEALTH_POINTS), (feat + "+", "combat", n)) if kind == VOID else ((feat, "combat", n),)


# ---- the Vex bosses (easter eggs, the solar system only)
@dataclass(frozen=True)
class Boss:
    key: str
    name: str
    body: str                  # the body it is found at (by name)
    design: Design
    toughness: float           # its hull (structure, keel, armor, modules) times this
    rockets: int               # spare rounds aboard (its pods reload from them)
    rocket_cd: int             # ticks between a pod's rounds (a raider: VEX_ROCKET_COOLDOWN)
    bounty: int                # credits to the pilot who destroys it
    salvage: tuple             # (alloy, plates) into the killer's hold, as far as it has room
    heatproof: bool = False    # built for where it lives (the Sun's): starlight does not heat it
    gun_cd: float = 1.0        # its energy weapons' rest between shots: x VEX_LASER_COOLDOWN
    drops: tuple = ()          # blueprints (ships.BLUEPRINTS) to the pilot who destroys it,
                               # but those already shared with everyone
    wake: float = 0.0          # m/s: it draws a fight toward its body (the Sun) this fast
    might: float = 1.0         # x the damage it does
    surge: float = 1.0         # x the electric charge its arc cannons carry
    aim: frozenset = frozenset()     # the parts it goes for (temper.py), not the bridge ...
    bite: float = 0.0          # ... and what a shot does to one of them besides, past everything: x its damage
    round: int = ItemId.ROCKET # what its spare rounds are (`rockets`)


BOSSES = (
    # Pluto's champion: a corvette-sized Vex with upgraded beam and burst
    # lasers that fire all round (_boss_fire), one torpedo, a light shield
    # and a bridge it can lose; about an even fight for one Warden with
    # upgraded weapons (toughness also soaks heat)
    Boss("champion", "Vex Champion", "Pluto", VEX_CHAMPION_DESIGN, 4.0, 0, ticks(6), 5000,
         ((Alloy.STEEL, 10), (Alloy.TITANIUM, 4), (Alloy.DURASTEEL, 2)),
         gun_cd=4.0, drops=(PartId.ADVANCED_DRIVE,)),
    # in orbit around the Sun: heavy shields, a solar pulse (stronger the
    # nearer the Sun, and it draws the fight there: _boss_wakes), burst
    # lasers, a rocket pod, a titanium hull. Heat is what
    # kills: an even fight for a Warden with one radiator, not for three
    Boss("corona", "Vex Corona", "Sun", VEX_CORONA_DESIGN, 5.0, 0, ticks(10), 20000,
         ((Alloy.TITANIUM, 10), (Alloy.DURASTEEL, 6)), heatproof=True,
         drops=(PartId.CORONA_DRIVE, PartId.SOLAR_PULSE), wake=0.3 * C),
    # the Relic's, in the last ring that grows (relic.py): the end of the ordinary map, and
    # not meant for one ship
    Boss(RE.KEY, RE.CUSTODIAN, "Relic", CUSTODIAN_DESIGN, 11.0, 2, ticks(8), 40000,
         ((Alloy.TITANIUM, 12), (Alloy.DURASTEEL, 12)), gun_cd=1.5,
         drops=(PartId.QI_DRIVE,), might=1.2),
)
# void space's (void.py sends it, after its Shades, in each void sector)
SHADE_BOSS = Boss("void", VD.UMBRA, "", UMBRA_DESIGN, 4.0, 0, ticks(6), 12000,
                  ((Alloy.TITANIUM, 6), (Alloy.DURASTEEL, 4)), gun_cd=2.0,
                  drops=(PartId.CLOAK, PartId.SLIPSTREAM))     # (the drive only far out: void.DROP_RING)
# a magnetar's (magnetar.py sends it, after its Magnars): what it hits goes dark
DYNAMO_BOSS = Boss("magnetar", MG.DYNAMO, "", DYNAMO_DESIGN, 3.5, 0, ticks(8), 14000,
                   ((Alloy.TITANIUM, 10), (Alloy.DURASTEEL, 4)), heatproof=True, gun_cd=2.5,
                   drops=(PartId.ARC_CANNON, PartId.FABRICATOR), surge=4.0)
# a black hole's (singularity.py sends it, after its Baryx): it shoots out drives and
# reactors, then leaves the ship to fall in
MAW_BOSS = Boss(SG.SINGULAR, SG.MAW, "", MAW_DESIGN, 7.0, 3, ticks(12), 15000,
                ((Alloy.TITANIUM, 8), (Alloy.DURASTEEL, 6)), heatproof=True, gun_cd=2.5,
                drops=(ITEM_PRINTS[ItemId.GRAV_TORPEDO],), aim=frozenset({*ENGINES, *GENERATORS}), bite=0.7,
                might=0.7, round=ItemId.GRAV_TORPEDO)
BOSS_RESPAWN_TICKS = ticks(1800)  # 30 min after it is destroyed (and only out of sight)
BOSS_SPAWN_OFF = 30_000.0         # m from the pilot it wakes for (the Sun), out of sight
WAKE_START = 8_000.0              # m: a boss's wake runs while a pilot it fights is this close
WAKE_R = 30_000.0                 # m: ... and carries all this close (a wing stays together)
WAKE_STOP = 1.15                  # x the gravity well: no nearer (warp still works there)
BOSS_SUN_ZONE = 1.1               # x the star stop (166 ls): pilots this close to the Sun wake its
#                                   boss (183 ls: not those at Mercury, 193 ls out)
AI_COMBAT = (AI_ATTACK, AI_CIRCLE, AI_EVADE, AI_EXTEND)


@dataclass(eq=False)
class Effect:
    id: int
    sx: int
    sy: int
    pos: V.Vec
    kind: int               # fx.SPARK / BLAST / DEATH
    size: float             # m
    shield: bool = False    # burst against a shield: a blue flare behind it
    vel: V.Vec = V.ZERO     # drifts with what was hit
    on: int = 0             # the ship it hit (not drawn from that ship's cockpit)
    age: int = 0
    victim: int = 0         # DEATH: the ship destroyed, and who destroyed it (battle films)
    by: int = 0
    ref: int = -1           # the body it moves with
    wake: int = 0           # as Rocket's
    way: V.Vec | None = None    # a hit on ship `on`: the direction it came from, as the ship saw it (films)


@dataclass
class Mission:
    sector: tuple[int, int]
    body: int
    required: int
    progress: int = 0
    earned: float = 0.0     # pay so far: MISSION_PAY_PER_LEVEL x each kill's level


# what a player may customise: tag -> accepted formats
CUSTOM_ASSETS = {AssetTag.SHIP: (AssetFormat.MODEL, AssetFormat.TEXTURE, AssetFormat.MESH),
                 AssetTag.PALETTE: (AssetFormat.PALETTE,)}
_LOOK_SERIAL = itertools.count(1)   # custom texture sprite keys never repeat
_PLAYER_SERIAL = itertools.count(1)  # tells a returning player id from its last owner


@dataclass
class Practice:
    """A practice drone booked at a station: "armed" until the pilot is
    clear of the station, then "active". When the fight ends the ship is
    put back exactly as it launched (hull, shields, power, magazines and
    hold), so practice damage is never permanent."""
    state: str = "armed"
    drone: int = 0
    snapshot: tuple | None = None
    start: int = 0


@dataclass
class PlayerState:
    name: str
    credits: int = START_CREDITS
    credits_dirty: bool = False
    cargo: dict[int, int] = field(default_factory=dict)   # item id -> count, saved
    cargo_dirty: bool = False
    outbox: list = field(default_factory=list)
    mission: Mission | None = None
    mission_retry: int = 0
    missions_done: int = 0               # patrols flown (saved: record_dirty)
    last_patrol: tuple[int, int, int] | None = None   # its post, not sent there twice running
    record_dirty: bool = False           # missions_done or the vault to save
    vault: dict[int, int] = field(default_factory=dict)   # item -> count: at every Waypoint and base of theirs
    shared: object = None       # the server's SharedBook (advanced.sold)
    unlocked: set[int] = field(default_factory=set)      # blueprints redeemed for them alone
    blueprints: set[int] = field(default_factory=set)    # aboard, lost with the ship
    catalog_dirty: bool = False          # Sim.builds has grown: send PARTS again
    no_target_at: int = -10_000          # tick of the last "holding fire"
    points: dict[str, int] = field(default_factory=lambda: dict.fromkeys(POINTS, 0))
    feats: set[str] = field(default_factory=set)         # FEATS done (each gives its point once)
    # treaty.land_key -> {"boss": whose boss flies with them, "back": unix time it is back}
    treaties: dict[str, dict] = field(default_factory=dict)
    errand: ER.Errand | None = None      # the planet mission under way, and today's taken so far
    errands_day: str = ""
    errands_had: set[str] = field(default_factory=set)
    clues: list[int] = field(default_factory=list)   # intel they have, by number, the oldest first (clues.py)
    wins: dict[str, float] = field(default_factory=dict)   # pilot beaten (lower case) -> unix time of the point for it (pvp.py)
    prey: dict[str, dict] = field(default_factory=dict)    # weaker pilots they have hunted (fairplay.py)
    peak: tuple[float, float] = (0.0, 0.0)   # (tech level, unix time) of the strongest ship they have flown lately
    clue_day: str = ""                   # the last day they took a mission that pays in it
    reach: int = 0                       # the furthest ring they have docked in (advanced.py)
    known: set[int] = field(default_factory=set)     # goods not sold that they have had (fabricator.py)
    daily: str = ""                      # the last day they had the daily pay (YYYY-MM-DD)
    advanced: dict[str, int] = field(default_factory=dict)   # branch -> rank (advanced.py)
    charted: set[tuple[int, int]] = field(default_factory=set)   # sectors entered (sensors.py)
    ui: object = None                    # the PANEL open and its carts (panel.UiState)
    formats: dict[int, int] = field(default_factory=dict)   # asset tag -> format
    models: dict[int, dict] = field(default_factory=dict)   # tag -> unit render model
    textures: dict[int, np.ndarray] = field(default_factory=dict)   # tag -> palette image
    uploads: dict[int, bytearray] = field(default_factory=dict)     # ASSET chunks so far
    sprites: SpriteCache = field(default_factory=SpriteCache)
    palette: R.Palette = D.PALETTE                                  # the client's colours
    looks: dict[int, D.FlatLook] = field(default_factory=dict)      # textures in RGB
    design_dirty: bool = False          # refitted in space (Supplies): save the design
    last_alert: int = -10_000                                       # tick of the last ALERT
    attacked_by: dict[int, int] = field(default_factory=dict)       # player id -> tick (PvP)
    combat: dict[str, int] = field(default_factory=lambda: dict.fromkeys(
        ("shots", "on_target", "hits", "hit_by", "kills", "deaths"), 0))  # session stats
    fight: Fight | None = None          # the engagement under way (see fights.py)
    practice: Practice | None = None    # a practice drone booked or flying
    jobs: list = field(default_factory=list)     # the workshop's queue, current first (workshop.py)
    # what the pilot set offline (saved): (section, slot) -> the part it was, so
    # another part fitted there later is not off too
    offline_slots: dict[tuple[int, int], int] = field(default_factory=dict)
    kept: tuple = ()                    # improved modules off the ship (ships.Kept)
    away_work: list[str] = field(default_factory=list)   # done while signed off (told at launch)
    # repairs paid for but not yet done, per (section, slot): a plate is never
    # lost by switching jobs
    repair_credit: dict = field(default_factory=dict)
    last_incoming: int = -10_000        # tick of the last incoming-round alert
    last_shot_down: int = -10_000       # ... and of the last word of one its point defense got
    # for the render workers (render_pool.py): who this is, and when their
    # custom assets or the client's sprite pool last changed
    serial: int = field(default_factory=lambda: next(_PLAYER_SERIAL))
    assets_rev: int = 0
    sprites_epoch: int = 0
    last_pacify_date: str = ""                              # YYYY-MM-DD of the last hidden pacify (transport.py)
    # attacker name (lower) -> backtrace stack count (1-3); each successful backtrace
    # from transport.py raises the counter, making future detection easier (transport.py)
    cloak_backtrace_stacks: dict[str, int] = field(default_factory=dict)

    @property
    def job(self) -> WS.Job | None:
        """The workshop job under way (the head of the queue)."""
        return self.jobs[0] if self.jobs else None

    def texture(self, tag: int) -> D.FlatLook | None:
        """The client's texture `tag`, if listed and uploaded (in RGB, so
        any viewer's palette can quantise it)."""
        if self.formats.get(tag) != AssetFormat.TEXTURE or tag not in self.textures:
            return None
        look = self.looks.get(tag)
        if look is None:
            img = self.textures[tag]
            rgb = self.palette.rgb[img].astype(np.float32)
            alpha = (img != P.TRANSPARENT).astype(np.float32)
            look = self.looks[tag] = D.FlatLook(f"own:{tag}:{next(_LOOK_SERIAL)}", rgb, alpha)
        return look

    def set_palette(self, pal: R.Palette) -> None:
        """New colours: every sprite so far was quantised to the old ones."""
        self.palette = pal
        self.looks = {}
        self.sprites = SpriteCache()
        self.assets_rev += 1
        self.sprites_epoch += 1

    def model(self, tag: int) -> dict | None:
        if self.formats.get(tag, AssetFormat.MODEL) not in (AssetFormat.MODEL, AssetFormat.MESH):
            return None
        return self.models.get(tag)


class Sim:
    TICK = TICK                     # s a tick (for actions.py)
    def __init__(self, galaxy: Galaxy, training_drones: bool = False,
                 seed: int = 1, policy: AssetPolicy | None = None,
                 stock_only: bool = False, pvp: bool | None = None,
                 stations: SN.StationBook | None = None,
                 shared: SharedBook | None = None, news: News | None = None,
                 endgame: EG.Endgame | None = None,
                 novae: SNV.Supernovae | None = None) -> None:
        self.galaxy = galaxy
        self.policy = policy             # takedown strikes (policy.py)
        self.stock_only = stock_only     # never show one player's custom art to another
        self.training_drones = training_drones
        # one-sector worlds (the alpha) are for testing combat: players can
        # fight each other
        self.pvp = pvp if pvp is not None else galaxy.single
        self.rng = random.Random(seed)
        # the clock: `ticks` counts base ticks (clock.TICK_RATE a second of
        # game time, whatever the server's rate); each step advances `n` of
        # them (1 at the full rate, 1 or 2 while the server runs slower:
        # set_rate), `dt` seconds. Durations are in base ticks, per-step
        # amounts scale with n (counters) or dt (rates).
        self.ticks = 0
        self.rate = CK.TICK_RATE         # steps a second (the server's tick rate)
        self.n = 1
        self.dt = TICK
        self._acc = 0.0
        self.ships: dict[int, Ship] = {}
        self._output_index: SpatialIndex | None = None
        self._output_batch = False
        self.rockets: dict[int, Rocket] = {}
        self.bolts: dict[int, Bolt] = {}
        self.safe_warned: dict[int, int] = {}      # pid -> tick of the last warning
        self.effects: list[Effect] = []
        self.players: dict[int, PlayerState] = {}
        self.active: set[tuple[int, int]] = set()      # sectors a pilot has been near
        self.posts: set[tuple[int, int, int]] = set()  # (sx, sy, body): garrisons spawned
        self.vex_timers: dict[tuple[int, int], int] = {}
        self.bosses: dict[str, int] = {}          # boss key -> its ship id while it lives
        self.boss_back: dict[str, int] = {}       # boss key -> tick it may come back
        # (sx, sy, body) -> tick its next reinforcement roll is due (absent: chain over)
        self.reinforce: dict[tuple[int, int, int], int] = {}
        self.towed: dict[int, V.Vec] = {}         # ship id -> how far a boss's wake took it this step
        self.training_timers: dict[int, int] = {}      # player id -> ticks
        self.duels = DU.Duels(self)               # fights between pilots, and their points
        self.fair = FP.FairPlay(self)             # ... and those that are none
        self.voids = VD.Voids(self)               # void space's hunters
        self.singulars = SG.Singularities(self)   # ... and a black hole's, its bursts and who falls in
        self.magnetars = MG.Magnetars(self)       # ... and a magnetar's, and its flares
        self.pulsars = PU.Pulsars(self)           # ... and a pulsar's sweeping beam
        self.stellar = ST.StellarFlares(self)     # ... and ordinary stars' flares
        self.treaties = TY.Treaties(self)         # who has been won over
        self.errands = ER.Errands(self)           # planet missions
        self.spars = SQ.Spars(self)               # dogfights agreed to
        self.drills = DR.Drills(self)             # stations whose defenses are being tested
        self.guide = GD.Guide(self)               # ... and where they lead
        self.aims: dict[int, list[tuple[int, GD.Aim]]] = {}   # pid -> (colour, aim), the planet mission's first
        self.wakes = WK.Wakes(self)               # ... and those between the sectors
        self.tempers = TE.Tempers(self)           # what hostiles are out for with each pilot
        self.intel = IN.Intel(self)               # ships scanned
        self.starfield = VW.Starfield(VW.STARFIELD_SEED)
        self._where: dict[tuple[int, int, int], tuple[int, list[V.Vec]]] = {}
        self._dragged = 0                # the tick everything was last carried along
        self._pulls: dict[tuple[int, int, int], tuple[int, V.Vec]] = {}
        self._next_id = 1
        self.activate_around(*HOME)
        # player stations (stations.py): each a STARBASE ship, always in the sim
        self.book = stations if stations is not None else SN.StationBook()
        self.shared = shared if shared is not None else SharedBook()    # for every pilot
        self.news = news if news is not None else News()                # what happened (news.py)
        self.station_ships: dict[int, SN.Station] = {}
        self.endgame = endgame if endgame is not None else EG.Endgame()
        self.endgame.attach(self)
        for st in list(self.book.stations.values()):
            if self.galaxy.valid(st.sx, st.sy):
                SN.spawn(self, st)
        self.novae = novae if novae is not None else SNV.Supernovae()
        self.novae.attach(self)

    # ------------------------------------------------------------------ ids
    @property
    def tick(self) -> int:
        return self.ticks & 0xFFFF

    @property
    def anim(self) -> int:
        """The drawing's clock, in tenths of a second (blinks, spins: the
        same speed whatever the tick rate)."""
        return self.ticks * 10 // CK.TICK_RATE

    def set_rate(self, rate: int) -> None:
        """Steps a second from now on (the server's tick rate under load)."""
        self.rate = max(1, min(CK.TICK_RATE, int(rate)))

    def every(self, period: int, offset: int = 0) -> bool:
        """True on the step that passes a multiple of `period` base ticks
        (every period at the full rate; a step that skips one still counts)."""
        t = self.ticks + offset
        return t // period != (t - self.n) // period

    def per_step(self, p: float) -> float:
        """A per-base-tick chance, for this step's n base ticks."""
        return p if self.n == 1 or p >= 1.0 else 1.0 - (1.0 - p) ** self.n

    def _alloc_id(self) -> int:
        used = set(self.ships) | set(self.rockets) | set(self.players)
        for _ in range(0xFFFF):
            i = self._next_id
            self._next_id = 1 if self._next_id >= 0xFFFF else self._next_id + 1
            if i not in used:
                return i
        raise RuntimeError("entity id space exhausted")

    # ------------------------------------------------------------ geometry
    @staticmethod
    def rel_to(a, sx: int, sy: int, pos: V.Vec) -> V.Vec:
        """Vector from entity a to the point (sx, sy, pos)."""
        return ((pos[0] - a.pos[0]) + (sx - a.sx) * SECTOR_M,
                (pos[1] - a.pos[1]) + (sy - a.sy) * SECTOR_M,
                pos[2] - a.pos[2])

    def rel(self, a, b) -> V.Vec:
        """Vector from entity a to entity b (anything with sx, sy, pos)."""
        return self.rel_to(a, b.sx, b.sy, b.pos)

    @staticmethod
    def near(a, sx: int, sy: int) -> bool:
        """True if (sx, sy) is a's sector or a neighbour of it."""
        return abs(sx - a.sx) <= 1 and abs(sy - a.sy) <= 1

    def dist(self, a, b) -> float:
        if not self.near(a, b.sx, b.sy):
            return math.inf
        return V.length(self.rel(a, b))

    # ------------------------------------------------------ the moving bodies
    def where(self, sx: int, sy: int, back: int = 0) -> list[V.Vec]:
        """Where every body of sector (sx, sy) is this tick (`back` ticks ago)."""
        t = self.ticks - back
        key = (sx, sy, back)
        c = self._where.get(key)
        if c is None or c[0] != t:
            # Keep the previous sample for orbital drag, including slower ticks.
            if back == 0 and c is not None and t - c[0] == self.n:
                self._where[sx, sy, self.n] = c
            c = self._where[key] = (t, self.galaxy.sector(sx, sy).positions(t * TICK))
        return c[1]

    def body_pos(self, info: SectorInfo, i: int) -> V.Vec:
        return self.where(info.sx, info.sy)[i]

    def body_arrival(self, info: SectorInfo, i: int) -> V.Vec:
        """Body i's arrival point (high orbit for planets) this tick."""
        return info.arrival(i, self.where(info.sx, info.sy))

    def garrison_pos(self, info: SectorInfo, g) -> V.Vec:
        return info.arrival(g.body, self.where(info.sx, info.sy))

    def body_vel(self, info: SectorInfo, i: int) -> V.Vec:
        """Body i's velocity in the sector (m/s), over the last tick."""
        return V.mul(V.sub(self.where(info.sx, info.sy)[i], self.where(info.sx, info.sy, 1)[i]),
                     1.0 / TICK)

    def moved(self, sx: int, sy: int, back: int = 1) -> list[V.Vec]:
        """How far each body of (sx, sy) moved over the last `back` ticks."""
        now, was = self.where(sx, sy), self.where(sx, sy, back)
        return [V.sub(a, b) for a, b in zip(now, was)]

    def ref_of(self, e) -> int:
        """The body e moves with (placing it first if it is new)."""
        if e.ref == -2:
            e.ref = self.frame_at(e.sx, e.sy, e.pos)
        return e.ref

    def frame_at(self, sx: int, sy: int, pos: V.Vec) -> int:
        """The body something at `pos` rides with: the innermost moving body
        whose reach (SBody.frame) it is within, -1 for none (the sector)."""
        info = self.galaxy.sector(sx, sy)
        if not info.frames:
            return -1
        where = self.where(sx, sy)
        for i in info.frames:
            if V.dist(pos, where[i]) <= info.bodies[i].frame:
                return i
        return -1

    def _drag(self) -> None:
        """Carry everything along with the body it rides (`ref`): ships,
        bolts, rockets and effects keep their velocities relative to it,
        so a fight near Earth never notices Earth's 30 km/s. Ships take the
        body they are nearest inside of (frame_at) after the move; the
        rest keep the one they started with."""
        gap = max(1, self.ticks - self._dragged)     # (a test may jump the clock)
        self._dragged = self.ticks
        cache: dict[tuple[int, int], list[V.Vec]] = {}

        def carry(e) -> V.Vec | None:
            if e.ref < 0:
                return None
            key = (e.sx, e.sy)
            d = cache.get(key)
            if d is None:
                d = cache[key] = self.moved(*key, gap)
            if e.ref >= len(d):
                return None
            e.pos = V.add(e.pos, d[e.ref])
            return d[e.ref]
        for s in self.ships.values():
            self.ref_of(s)
            d = carry(s)
            if d is not None:            # a Vex's post and roaming point move with it
                if s.post is not None and (s.post[0], s.post[1]) == (s.sx, s.sy):
                    s.post = (s.post[0], s.post[1], V.add(s.post[2], d))
                if s.waypoint is not None:
                    s.waypoint = V.add(s.waypoint, d)
            if s.orbit is not None:
                s.orbit.centre = self.where(s.sx, s.sy)[s.orbit.body]
            s.ref = self.frame_at(s.sx, s.sy, s.pos)
        for group in (self.bolts.values(), self.effects):
            for e in group:
                carry(e)
        for r in self.rockets.values():
            if r.ref >= 0:
                was = r.pos
                carry(r)
                d = V.sub(r.pos, was)
                r.trail = [(x, y, V.add(q, d)) for x, y, q in r.trail]

    def _wrap(self, e) -> tuple[bool, bool]:
        """Move e into the neighbouring sector if it crossed an edge.
        Returns (changed sector, hit the galactic rim)."""
        x, y, z = e.pos
        changed = rim = False
        vx, vy, vz = e.vel
        if x > SECTOR_HALF or x < -SECTOR_HALF:
            step = 1 if x > 0 else -1
            if self.galaxy.valid(e.sx + step, e.sy):
                e.sx += step
                x -= step * SECTOR_M
                changed = True
            else:
                x, vx, rim = step * SECTOR_HALF, 0.0, True
        if y > SECTOR_HALF or y < -SECTOR_HALF:
            step = 1 if y > 0 else -1
            if self.galaxy.valid(e.sx, e.sy + step):
                e.sy += step
                y -= step * SECTOR_M
                changed = True
            else:
                y, vy, rim = step * SECTOR_HALF, 0.0, True
        if z > SECTOR_HALF or z < -SECTOR_HALF:
            z, vz, rim = math.copysign(SECTOR_HALF, z), 0.0, True
        e.pos = (x, y, z)
        if rim:
            e.vel = (vx, vy, vz)
        return changed, rim

    # -------------------------------------------------------------- gravity
    def gravity(self, s) -> tuple[V.Vec, int | None]:
        """(the pull on s, m/s^2, as felt in the frame it moves with: every
        massive body's less what its frame's body feels, since that carries
        it along; the body s is inside of, if any)."""
        info = self.galaxy.sector(s.sx, s.sy)
        if not info.massive:
            return V.ZERO, None
        where = self.where(s.sx, s.sy)
        ax = ay = az = 0.0
        inside = None
        px, py, pz = s.pos
        for i in info.massive:
            w = where[i]
            dx, dy, dz = w[0] - px, w[1] - py, w[2] - pz
            r2 = dx * dx + dy * dy + dz * dz
            b = info.bodies[i]
            if r2 <= b.radius * b.radius:
                if b.kind == BodyKind.BLACK_HOLE:
                    core_r = min(b.radius, max(getattr(s, "radius", 20.0), 1000.0))
                    if r2 <= core_r * core_r:
                        inside = i
                        continue
                    r_eff = max(math.sqrt(r2), core_r)
                    k = PH.G * b.mass / (r_eff ** 3)
                    ax, ay, az = ax + dx * k, ay + dy * k, az + dz * k
                    continue
                inside = i
                continue
            k = PH.G * b.mass / (r2 * math.sqrt(r2))
            ax, ay, az = ax + dx * k, ay + dy * k, az + dz * k
        ref = self.ref_of(s)
        if ref >= 0:
            f = self._frame_pull(s.sx, s.sy, ref)
            ax, ay, az = ax - f[0], ay - f[1], az - f[2]
        return (ax, ay, az), inside

    def _frame_pull(self, sx: int, sy: int, ref: int) -> V.Vec:
        """The pull on body `ref` from the rest of its sector (this tick)."""
        key = (sx, sy, ref)
        c = self._pulls.get(key)
        if c is not None and c[0] == self.ticks:
            return c[1]
        info = self.galaxy.sector(sx, sy)
        where = self.where(sx, sy)
        at = where[ref]
        a = V.ZERO
        for i in info.massive:
            if i == ref:
                continue
            d = V.sub(where[i], at)
            r = V.length(d)
            if r > 0:
                a = V.add(a, V.mul(d, PH.G * info.bodies[i].mass / r ** 3))
        self._pulls[key] = (self.ticks, a)
        return a

    def _gravity_well(self, s: Ship) -> tuple[float, float]:
        """Dominant massive body's (escape speed m/s, time-dilation lapse) at s."""
        info = self.galaxy.sector(s.sx, s.sy)
        if not info.massive:
            return 0.0, 1.0
        where = self.where(s.sx, s.sy)
        best_pull, best_i, best_r = -1.0, -1, 1.0
        for i in info.massive:
            r = max(1.0, V.dist(s.pos, where[i]))
            pull = PH.pull(info.bodies[i].mass, r)
            if pull > best_pull:
                best_pull, best_i, best_r = pull, i, r
        b = info.bodies[best_i]
        v_esc = math.sqrt(2.0 * PH.G * b.mass / best_r)
        alpha = math.sqrt(max(0.0, 1.0 - PH.schwarzschild(b.mass) / best_r))
        return v_esc, alpha

    def _gravity_escape_draw(self, s: Ship, vt: float, drive: float, rating: float) -> float:
        """Extra engine power required when pulling outward past drive tolerance,
        scaled by requested speed, gravity strength, and time dilation."""
        if s.warp or s.kind == STARBASE or s.docked is not None or s.orbit is not None \
                or s.blackout or vt <= 0.0 or drive <= 0.0 or rating <= 0.0:
            return 0.0
        drives = sum(s.design.count(e) for e in ENGINES)
        eng = sum(s.hull.capability(e) for e in ENGINES) / drives if drives else 0.0
        full = self._accel(s) * eng
        if full <= 0.0:
            return 0.0
        g, _ = self.gravity(s)
        gn = V.length(g)
        if gn <= full:
            return 0.0
        outward = max(0.0, -V.dot(s.frame.fwd, g) / gn)
        if outward <= 0.0:
            return 0.0
        _, alpha = self._gravity_well(s)
        speed_frac = min(1.0, vt / rating)
        return drive * speed_frac * ((gn / full) ** 1.5 - 1.0) * outward / max(alpha, 0.05)

    def warp_edges(self, s: Ship) -> tuple[float, ...]:
        """How close to each body s's drive can hold a warp bubble: the
        stronger its working warp engines, the deeper in the well."""
        return self.galaxy.sector(s.sx, s.sy).warp_edges(PH.warp_pull(self.warp_rating(s)))

    def _pass_radius(self, s: Ship, info: SectorInfo, i: int, edge: float) -> float:
        """How far out the autopilot passes body i: at the edge s can warp to,
        or round a star's heat if crossing it there would burn the hull."""
        b = info.bodies[i]
        edge = max(edge, min(info.wells[i], b.radius * AP_GOAL_CLEAR))    # (never skimming a small one)
        if info.safe[i] <= edge or b.lum <= 0:
            return edge
        n = self.warp_rating(s)
        v = 2.0 ** n * C if n >= WARP_MIN else max(1.0, self.sublight_cap(s))
        rate = HEAT_FLUX_K * PH.exposure(PH.flux(b.lum, edge)) ** 2 - HEAT_BASE_DISSIPATION
        return info.safe[i] if rate * 2.0 * info.safe[i] / v > AP_HEAT_DOSE else edge

    def well_at(self, sx: int, sy: int, pos: V.Vec,
                edges: tuple[float, ...] | None = None) -> int | None:
        """The body whose gravity well `pos` is in (the strongest pull), if
        any; within `edges` (warp_edges) instead of the wells if given."""
        info = self.galaxy.sector(sx, sy)
        edges = info.wells if edges is None else edges
        where = self.where(sx, sy)
        best, pull = None, 0.0
        for i in info.massive:
            r = V.dist(pos, where[i])
            if r < edges[i]:
                g = PH.pull(info.bodies[i].mass, r)
                if g > pull:
                    best, pull = i, g
        return best

    def _first_sphere(self, sx: int, sy: int, a: V.Vec, b: V.Vec,
                      radii: tuple[float, ...]) -> tuple[float, int] | None:
        """(fraction along a->b, body) where the move first enters a body's
        sphere of radius radii[i] (only spheres a is outside of)."""
        info = self.galaxy.sector(sx, sy)
        where = self.where(sx, sy)
        ab = V.sub(b, a)
        L2 = V.dot(ab, ab)
        if L2 <= 0:
            return None
        best = None
        for i in info.massive:
            r = radii[i]
            if r <= 0:
                continue
            ca = V.sub(a, where[i])
            c = V.dot(ca, ca) - r * r
            if c <= 0:
                continue                      # already inside
            bq = V.dot(ca, ab)
            if bq >= 0:
                continue                      # moving away
            disc = bq * bq - L2 * c
            if disc < 0:
                continue
            t = (-bq - math.sqrt(disc)) / L2
            if 0.0 <= t <= 1.0 and (best is None or t < best[0]):
                best = (t, i)
        return best

    def _route(self, s: Ship, goal: V.Vec, target_body: int | None, sublight: bool = False) -> V.Vec:
        """Where the autopilot steers for `goal` (relative to s): straight
        at it, or past the edge of the gravity well (outside one: warp
        cannot cross it) or the body (inside its well) in the way.
        `sublight`: not going to warp, so wells are no obstacle, only what is
        in them (and the heat and tides of stars and black holes)."""
        info = self.galaxy.sector(s.sx, s.sy)
        if not info.massive and not info.fields:
            return goal
        where = self.where(s.sx, s.sy)
        G2 = V.dot(goal, goal)
        if G2 <= 0:
            return goal
        best, rounding = None, 0.0
        edges = info.safe if sublight else self.warp_edges(s)
        for i in info.massive:
            b = info.bodies[i]
            out = edges[i] if sublight else self._pass_radius(s, info, i, edges[i])
            c = V.sub(where[i], s.pos)                   # the body, from the ship
            to_goal = V.dist(goal, c)
            passing = V.length(c) > out and to_goal > out and (
                not sublight or i in info.hot or i in info.holes)
            if passing:
                keep = out                               # passing by: as close as it can warp
            else:
                # in it, or going there: its surface. The body it is going to is
                # in the way too when the arrival point is on its far side
                keep = b.radius * (AP_GOAL_CLEAR if i == target_body else AP_BODY_CLEAR)
                low = AP_LOW_CLEAR
                if to_goal <= b.radius * low:
                    if s.course is None or not s.course.ship or to_goal <= b.radius:
                        continue                         # (a star: straight at it)
                    low = 0.5 + 0.5 * to_goal / b.radius      # a ship skimming the ground
                # something low over it (a station, a ship): as low as that takes
                keep = max(b.radius * low, min(keep, to_goal * 0.8))
            t = V.dot(c, goal) / G2
            if not 0.0 < t < 1.0:
                continue
            near = V.mul(goal, t)
            miss = V.dist(near, c)
            if miss >= keep or (best is not None and t >= best[0]):
                continue
            side = V.sub(near, c)
            if V.length(side) < 1e-6 * keep:
                side = V.cross(c, s.frame.up)
            best = (t, self._past(c, V.norm(side, s.frame.right), keep, passing))
            # (passing at `keep`, its bearing turns at v keep / r^2: far out it need not slow)
            r = V.length(c)
            rounding = 0.0 if passing else max(r, r * r / (2.0 * keep))
        for i in info.fields:                   # and around the rocky cores of fields
            core = self.field_core(info, i)
            c = V.sub(where[i], s.pos)
            if V.length(c) <= core or V.dist(goal, c) <= core:
                continue
            t = V.dot(c, goal) / G2
            if not 0.0 < t < 1.0 or (best is not None and t >= best[0]):
                continue
            near = V.mul(goal, t)
            if V.dist(near, c) >= core:
                continue
            side = V.sub(near, c)
            if V.length(side) < 1e-6 * core:
                side = V.cross(c, s.frame.up)
            best = (t, V.add(c, V.mul(V.norm(side, s.frame.right), core * AP_DETOUR)))
            rounding = 0.0
        if s.course is not None:
            s.course.rounding = rounding
        return goal if best is None else best[1]

    @staticmethod
    def _past(c: V.Vec, side: V.Vec, keep: float, passing: bool) -> V.Vec:
        """Where to steer to pass a body at `c` (from the ship) on its `side`
        (a unit vector), `keep` from its centre: well past the edge of a
        gravity well; close to a body, along the tangent of the sphere to
        stay out of, and up out of it from inside."""
        if passing:
            return V.add(c, V.mul(side, keep * AP_DETOUR))
        r = V.length(c)
        down = V.norm(c)
        along = V.norm(V.sub(side, V.mul(down, V.dot(side, down))), side)
        sin = keep * AP_TANGENT / r if r > 0 else 2.0
        if sin < 1.0:
            return V.add(V.mul(down, math.sqrt(1.0 - sin * sin)), V.mul(along, sin))
        return V.sub(along, V.mul(down, min(1.0, 3.0 * (sin - 1.0))))

    def _field_speed(self, s: Ship, c: Course, a: float) -> float:
        """The autopilot's limit for asteroid fields: the field's safe speed
        in a core, and slowing to it on the way into the core the course ends in."""
        info = self.galaxy.sector(s.sx, s.sy)
        if not info.fields:
            return math.inf
        where = self.where(s.sx, s.sy)
        goal = c.pos if (c.sx, c.sy) == (s.sx, s.sy) else None
        lim = math.inf
        for i in info.fields:
            core = self.field_core(info, i)
            d = V.dist(s.pos, where[i])
            safe = self.field_speed(info, i)
            if d < core:
                lim = min(lim, safe)
            elif goal is not None and V.dist(goal, where[i]) < core:
                lim = min(lim, brake_speed((d - core) * AP_MARGIN, a) + safe)
        return lim

    def surface_speed(self, s: Ship) -> float:
        """The fastest the autopilot goes near planets and stars: what it can
        stop from in AP_SURFACE of the way down to the nearest surface."""
        info = self.galaxy.sector(s.sx, s.sy)
        if not info.massive:
            return math.inf
        where = self.where(s.sx, s.sy)
        down = min(V.dist(s.pos, where[i]) - info.bodies[i].radius for i in info.massive)
        return SPEED_K * max(0.0, down) * AP_SURFACE

    # -------------------------------------------------------------- hazards
    def _hazards(self, s: Ship) -> None:
        info = self.galaxy.sector(s.sx, s.sy)
        if info.holes and self.singulars.immune(s):
            return
        if info.hot and not (s.boss is not None and s.boss.heatproof):
            self._starlight(s, info)
        if info.holes:
            self._tides(s, info)
        if info.fields and not s.warp and s.orbit is None and not s.destroyed:
            self._rocks(s, info)

    def _hole_near(self, s: Ship, info: SectorInfo) -> int | None:
        """The black hole s is so near that one step a tick is too coarse."""
        where = self.where(s.sx, s.sy)
        i = min(info.holes, key=lambda i: V.dist(s.pos, where[i]))
        d = V.dist(s.pos, where[i])
        near = d < HOLE_NEAR * info.bodies[i].radius or V.length(s.vel) * self.dt > HOLE_STEP * d
        return i if near else None

    def _plunge(self, s: Ship, i: int, base: V.Vec, fell: V.Vec, hold: float) -> bool:
        """Move s for one tick close to black hole i, in steps that shorten
        with its distance. `base` is what the drive has it doing, `fell` how
        it fell before this tick, `hold` the pull the drive holds (m/s^2).
        A free fall as general relativity has it (in the pilot's own time):
        Newton's pull times 1 + 3 (h / cr)^2, h the sideways speed times r,
        so what comes too near is caught rather than flung out again; and
        past the horizon only inward, at c sqrt(rs/r - 1) or faster.
        True once it has reached the centre."""
        b, w = self.galaxy.sector(s.sx, s.sy).bodies[i], self.where(s.sx, s.sy)[i]
        rs = b.radius
        core = min(rs, max(s.radius, 1000.0, HOLE_CORE * rs))
        g, _ = self.gravity(s)
        d = V.dist(s.pos, w)
        # (the other bodies' pull hardly changes within a tick)
        rest = V.sub(g, V.mul(V.sub(w, s.pos), PH.G * b.mass / max(d, core) ** 3))
        fall, pos, left = fell, s.pos, self.dt
        while left > 0.0:
            r = V.sub(pos, w)
            d = V.length(r)
            if d < rs:
                self._cross_horizon(s)
            if d <= core:
                break
            vel = V.add(base, fall)
            out = V.mul(r, 1.0 / d)
            k = PH.G * b.mass / (d * d)
            if d < HOLE_NEAR * rs:
                side = V.sub(vel, V.mul(out, V.dot(vel, out)))
                k *= 1.0 + 3.0 * V.dot(side, side) / PH.C ** 2
            step = min(left, HOLE_STEP * min(d / max(1.0, V.length(vel)), math.sqrt(d / k)))
            pull = V.add(rest, V.mul(out, -k))
            n = V.length(pull)
            if n > hold:
                fall = V.add(fall, V.mul(pull, (n - hold) / n * step))
            if d < rs:
                least = PH.C * math.sqrt(rs / d - 1.0)
                slow = V.dot(V.add(base, fall), out) + least
                if slow > 0.0:
                    fall = V.sub(fall, V.mul(out, slow))
            pos = V.add(pos, V.mul(V.add(base, fall), step))
            left -= step
        s.fall, s.pos = fall, pos
        s.vel = V.add(base, fall)
        return V.dist(pos, w) <= core

    def _cross_horizon(self, s: Ship) -> None:
        if s.is_player and not s.inside:
            s.inside = max(1, self.ticks)
            self.send(s.id, P.Msg(Channel.ALERT, "Event horizon crossed. No way out."))

    def _tides(self, s: Ship, info: SectorInfo) -> None:
        """Near a black hole the pull changes so fast along the hull that it
        stretches it apart: past physics.TIDAL_SAFE every section takes
        TIDAL_K structure a second per multiple of it over."""
        where = self.where(s.sx, s.sy)
        if s.inside and all(V.dist(s.pos, where[i]) >= info.bodies[i].radius for i in info.holes):
            s.inside = 0                                  # (only by being put elsewhere)
        for i in info.holes:
            d = V.dist(s.pos, where[i])
            if s.is_player and d < info.bodies[i].radius:
                self._cross_horizon(s)
                if self.ticks - s.inside >= INSIDE_MAX:
                    self._crash(s, i)
                    return
            stretch = PH.tidal(info.bodies[i].mass, d, 2.0 * s.radius)
            if stretch <= PH.TIDAL_SAFE:
                continue
            rep = s.hull.strain(TIDAL_K * (stretch / PH.TIDAL_SAFE - 1.0) * self.dt)
            name = body_name(info, i)
            if s.is_player and not s.inside and self.ticks - s.tide_warned >= TIDE_WARN_GAP:
                s.tide_warned = self.ticks
                self.send(s.id, P.Msg(Channel.ALERT, f"Tidal stress: {name} is tearing "
                                                     f"at the hull. Pull away."))
            if rep is not None:
                if s.hull.dead:
                    s.hull.cause = f"torn apart by {name}'s tides"
                self._after_damage(s, rep, None)
                if s.destroyed:
                    return

    def field_core(self, info: SectorInfo, i: int) -> float:
        """The radius of an asteroid field's rocky core (the rest is thin)."""
        return min(info.bodies[i].radius, FIELD_CORE)

    def field_speed(self, info: SectorInfo, i: int) -> float:
        """A field's safe speed (m/s): across its core in FIELD_CROSS_S."""
        return self.field_core(info, i) / FIELD_CROSS_S

    def _rocks(self, s: Ship, info: SectorInfo) -> None:
        """In a field's core a ship meets a rock every IMPACT_PATH core radii
        flown (dust clouds: a fifth as often, and pebbles); a rock hits with
        its kinetic energy, mass x speed squared: IMPACT_REF for 10 kg at the
        field's safe speed, nothing at a dogfight's, a wreck (IMPACT_MAX) at
        several times it."""
        where = self.where(s.sx, s.sy)
        v = s.speed
        inside = None
        for i in info.fields:
            core = self.field_core(info, i)
            if V.dist(s.pos, where[i]) < core:
                inside = i
                dust = "cloud" in info.bodies[i].name.lower()
                lam = (IMPACT_DUST if dust else 1.0) / (IMPACT_PATH * core)
                if v > 0 and self.rng.random() < lam * v * self.dt:
                    lo, hi = IMPACT_DUST_KG if dust else IMPACT_KG
                    kg = self.rng.uniform(lo, hi)
                    safe = self.field_speed(info, i)
                    amount = min(IMPACT_MAX, IMPACT_REF * kg / 10.0 * (v / safe) ** 2)
                    if s.is_player and amount >= 1.0:
                        self.send(s.id, P.Msg(Channel.ALERT, f"Rock strike: {kg:.0f} kg "
                                                             f"at {_km(v)} km/s."))
                    self.damage(s, V.norm(s.vel, s.frame.fwd), Damage(kinetic=amount), 0,
                                weapon="rock")
                    if s.destroyed or s.id not in self.ships:
                        return
                break
        if (inside is not None and inside != s.in_field and s.is_player
                and v > self.field_speed(info, inside)):
            self.send(s.id, P.Msg(Channel.ALERT, f"Asteroid field: slow below "
                                                 f"{_km(self.field_speed(info, inside))} km/s."))
        s.in_field = inside if inside is not None else -1

    def _starlight(self, s: Ship, info: SectorInfo) -> None:
        """A star's light past HEAT_SAFE_FLUX heats the side facing it: the
        shield facet there soaks it first (it drains faster than it
        recharges close in), then the hull section takes the heat (and
        burns past HEAT_LIMIT: combat.Hull.step_heat). HEAT_FLUX_K heat a
        second per squared decade over the safe flux."""
        where = self.where(s.sx, s.sy)
        for i in info.hot:
            d = V.sub(where[i], s.pos)
            r = V.length(d)
            x = PH.exposure(PH.flux(info.bodies[i].lum, r))
            if x <= 0:
                continue
            s.lit_at = self.ticks
            heat = HEAT_FLUX_K * x * x * self.dt
            body = s.frame.to_body(V.mul(d, 1.0 / r))
            facet = s.facet_for(body) if s.shield > 0 else None
            charge = s.facets.get(facet, 0.0) if facet is not None else 0.0
            soak = min(charge, heat)
            if soak > 0:
                s.facets[facet] = charge - soak
                heat -= soak
            if heat > 0:
                s.hull.add_heat(section_hit(body), heat)
                s.heat_src, s.heat_at = body_name(info, i), self.ticks
            self.warn_heat(s, "star", f"Heat: {body_name(info, i)} is overloading the shields." if soak > 0
                           else f"Heat: {body_name(info, i)} is heating the hull. Pull back.")

    def warn_heat(self, s: Ship, cause: str, text: str) -> None:
        """Called as long as `cause` heats the ship: one ALERT, when it starts."""
        new = self.ticks - s.heat_felt.get(cause, -HEAT_QUIET) >= HEAT_QUIET
        s.heat_felt[cause] = self.ticks
        if new and s.is_player:
            self.send(s.id, P.Msg(Channel.ALERT, text))

    def grav_share(self, s: Ship) -> float:
        """The pull on s as a share of what its drive holds against (0: no
        meaningful gravity, or none that matters: warp, docked, in orbit;
        inf: a pull and no drive to hold it)."""
        if s.warp or s.docked is not None or s.orbit is not None:
            return 0.0
        gn = V.length(s.g)
        if gn < GRAV_MIN_G:
            return 0.0
        share = gn / s.g_hold if s.g_hold > 0 else math.inf
        return share if share >= GRAV_SHOW else 0.0

    def _gravity_warning(self, s: Ship, gn: float) -> None:
        """At GRAV_WARN of its tolerance a pilot is told (ALERT), and again
        every GRAV_WARN_S while it lasts; once under GRAV_REARM it resets."""
        share = self.grav_share(s)
        if share < GRAV_REARM or s.inside:
            s.g_alarm = False
            return
        if share < GRAV_WARN or (s.g_alarm and
                                 self.ticks - s.g_warned < ticks(GRAV_WARN_S)):
            return
        s.g_alarm, s.g_warned = True, self.ticks
        info = self.galaxy.sector(s.sx, s.sy)
        where = self.where(s.sx, s.sy)
        body = max(info.massive, key=lambda i: PH.pull(info.bodies[i].mass,
                                                       max(1.0, V.dist(s.pos, where[i]))),
                   default=None)
        name = body_name(info, body) if body is not None else "Gravity"
        text = (f"Gravity: {name} pulls you in! [graph]" if share >= 1.0
                else f"Gravity: {name} at {share * 100:.0f}%. [graph]")
        self.send(s.id, P.Msg(Channel.ALERT, text))

    def collision_ahead(self, s: Ship, info: SectorInfo, way: V.Vec | None = None) -> tuple[float, int] | None:
        """(distance, body) where s's current velocity (or `way`) runs into
        the surface of a planet, moon or star in its sector, or None."""
        way = s.vel if way is None else way
        v = V.length(way)
        if v <= 0 or not info.massive:
            return None
        u = V.mul(way, 1.0 / v)
        where = self.where(s.sx, s.sy)
        best = None
        for i in info.massive:
            r = info.bodies[i].radius
            c = V.sub(where[i], s.pos)
            along = V.dot(c, u)
            if along <= 0:
                continue                                  # behind (or moving away)
            miss2 = V.dot(c, c) - along * along
            if miss2 >= r * r:
                continue                                  # passes it by
            d = along - math.sqrt(r * r - miss2)
            if d >= 0 and (best is None or d < best[0]):
                best = (d, i)
        return best

    def _collision_warning(self, s: Ship, info: SectorInfo, a: float | None) -> None:
        """A pilot on course into a body is told (ALERT, and STATUS COLLIDE)
        COLLIDE_LEAD_S before full braking could no longer stop short of it
        (with no drive to brake, `a` None: COLLIDE_HORIZON_S before impact),
        again every COLLIDE_WARN_S while it lasts. Not on an autopilot course
        to a place or an intercept: that slows down near surfaces itself."""
        c = s.course
        hit = None if (s.warp or s.docked is not None or s.orbit is not None or s.destroyed or s.inside
                       or (c is not None and not c.follow and not c.manual)) \
            else self.collision_ahead(s, info)
        v = s.speed
        if hit is not None:
            spare = (hit[0] - stop_distance(v, a)) if a is not None \
                else hit[0] - v * (COLLIDE_HORIZON_S - COLLIDE_LEAD_S)
        if hit is None or spare > v * COLLIDE_REARM_S:
            s.collide = False
            return
        if spare > v * COLLIDE_LEAD_S:
            return                                        # between: it stays as it was
        if s.collide and self.ticks - s.c_warned < ticks(COLLIDE_WARN_S):
            return
        s.collide, s.c_warned = True, self.ticks
        self.send(s.id, P.Msg(Channel.ALERT,
                              f"Collision: {body_name(info, hit[1])} ahead! Slow down."))

    def star_stop(self, b: SBody) -> float:
        """How close the autopilot takes a ship to a star (or a black hole),
        where it is safe to idle: AP_STAR_STOP radii, or further out where
        the pull is STAR_STOP_G, past the reach of its heat and of
        its tides (SectorInfo.safe)."""
        hot = PH.hot_radius(b.lum) * HEAT_CLEAR if b.lum > 0 else 0.0
        tide = (2.0 * PH.G * b.mass * TIDAL_LENGTH / PH.TIDAL_SAFE) ** (1 / 3) * AP_TIDE_CLEAR \
            if b.kind == BodyKind.BLACK_HOLE else 0.0
        # (a well can be thousands of ls deep: no further into it than a ship gets out of again)
        deep = PH.well_radius(b.mass) - AP_WELL_LS * LS if b.kind == BodyKind.BLACK_HOLE \
            and b.mass >= AP_WELL_SUNS * PH.M_SUN else 0.0
        return max(b.radius * AP_STAR_STOP, PH.hold_radius(b.mass, STAR_STOP_G), hot, tide, deep)

    def _crash(self, s: Ship, i: int) -> None:
        """s has flown (or fallen) into body i."""
        info = self.galaxy.sector(s.sx, s.sy)
        b = info.bodies[i]
        name = body_name(info, i)
        if b.kind == BodyKind.STAR and name[-2:-1] == " ":       # (one of two: "Orange B")
            name = STAR_NAMES[b.look]
        s.hull.cause = f"burned up in the {name if name == 'Sun' else name.lower()}" \
            if b.kind == BodyKind.STAR else (f"fell into {name}" if b.kind == BodyKind.BLACK_HOLE
                                             else f"crashed into {name}")
        s.hull.dead = True
        s.claimed = s.is_player and b.kind == BodyKind.BLACK_HOLE
        self._destroy(s, 0)
        if s.claimed and s.destroyed_ticks:
            s.destroyed_ticks = CLAIM_TICKS

    # ------------------------------------------------------------ spawning
    def _make_ship(self, sid: int, kind: int, name: str, sx: int, sy: int, pos: V.Vec,
                   design: Design) -> Ship:
        hull = Hull(design, random.Random(sid * 7919 + 1))
        s = Ship(sid, kind, name, sx, sy, pos, design, hull)
        st = hull.stats
        s.capacitor = st.capacitor
        s.shield = st.shields
        self._arm(s)
        return s

    def _arm(self, s: Ship, loadout: dict[tuple[int, int], int] | None = None) -> None:
        """The ship's weapons from its hull's modules: launchers loaded with
        `loadout`'s rounds where they are of its family, else the default."""
        s.weapons = []
        for i, m in enumerate(s.hull.modules):
            if not PARTS[m.part].is_weapon:
                continue
            w = Weapon(m.part, i, m.tech, m.section, m.slot)
            if isinstance(w.tech, Launcher):
                want = (loadout or {}).get((m.section, m.slot))
                if want in MUNITIONS and MUNITIONS[want].family == w.tech.family:
                    w.munition = want
                w.mag = w.tech.mag
            s.weapons.append(w)
        s.loadout = {(w.section, w.slot): w.munition for w in s.weapons if w.munition}

    def rearm(self, s: Ship) -> None:
        """Weapons take their modules' techs again (after an upgrade)."""
        for w in s.weapons:
            w.tech = s.hull.modules[w.module_index].tech
            if isinstance(w.tech, Launcher):
                w.mag = min(w.mag, w.tech.mag)

    def part_name(self, part: int) -> str:
        p = PARTS.get(part)
        return p.name if p is not None else "weapon"

    def spawn_vex(self, sx: int, sy: int, pos: V.Vec, training: bool = False,
                  garrison: tuple[int, int, int] | None = None, level: float = 1.0,
                  name: str = "Vex", design: Design = VEX_DESIGN, might: float = 1.0) -> Ship:
        """A Vex. `level` scales its hull (1.0: the standard raider); a weak
        one (below 1) also carries fewer rockets, and the bounty and salvage
        for it scale with it. `might` scales the damage it does."""
        v = self._make_ship(self._alloc_id(), HOSTILE, "Vex drone" if training else name,
                            sx, sy, pos, design)
        v.clan = name
        level = max(VEX_LEVEL_MIN, min(VEX_LEVEL_MAX, level))
        if level != 1.0:
            v.level = level
            v.hull.scale(level)
            for w in v.weapons:
                if w.ammo is not None and level < 1.0:
                    w.mag = max(1, round(w.mag * level))
        v.might = might
        v.training = training
        v.garrison = garrison
        v.post = (sx, sy, pos)
        v.frame = V.Frame((self.rng.uniform(-1, 1), self.rng.uniform(-1, 1), 0.0))
        self.ships[v.id] = v
        return v

    def spawn_shade(self, sx: int, sy: int, pos: V.Vec, level: float = 1.0,
                    might: float = 1.0) -> Ship:
        return self.spawn_vex(sx, sy, pos, level=level, name=VD.SHADE, design=SHADE_DESIGN,
                              might=might)

    def spawn_ghost(self, sx: int, sy: int, pos: V.Vec, level: float = 1.0,
                    might: float = 1.0) -> Ship:
        return self.spawn_vex(sx, sy, pos, level=level, name=WK.GHOST, design=GHOST_DESIGN,
                              might=might)

    def discard(self, sid: int) -> None:
        """A ship of the server's leaves the world, unseen."""
        self.ships.pop(sid, None)
        CL.forget(self, sid)
        for o in self.ships.values():
            if o.target == sid:
                o.target = 0

    def spawn_boss(self, boss: Boss, sx: int, sy: int, pos: V.Vec) -> Ship:
        """A Vex boss at pos: its own design, spare rockets aboard, and no
        second thoughts (it attacks whatever pilot it finds)."""
        v = self._boss_ship(boss, sx, sy, pos)
        self.ships[v.id] = v
        self.bosses[boss.key] = v.id
        log.info("boss %s spawned in %d,%d", boss.name, sx, sy)
        return v

    def _boss_ship(self, boss: Boss, sx: int, sy: int, pos: V.Vec) -> Ship:
        """The ship, not in space yet."""
        v = self._make_ship(self._alloc_id(), HOSTILE, boss.name, sx, sy, pos, boss.design)
        v.boss, v.might = boss, boss.might
        v.level = boss.toughness
        v.hull.scale(boss.toughness)
        for m in v.hull.modules:              # its guns' upgrades add no range: a pilot can back off
            if m.part in EMITTERS:
                e = EMITTERS[m.part]
                m.tech = dataclasses.replace(m.tech, full=e.full, range=e.range)
        self.rearm(v)
        v.hull.heat_soak = boss.toughness     # as much more heat to cook it as hits to break it
        v.cargo = {boss.round: boss.rockets} if boss.rockets else {}
        if boss.round == ItemId.GRAV_TORPEDO:
            SG.load(v)
        v.post = (sx, sy, pos)
        v.frame = V.Frame((self.rng.uniform(-1, 1), self.rng.uniform(-1, 1), 0.0))
        return v

    def _boss_body(self, boss: Boss) -> tuple[int, int, SBody] | None:
        for sx, sy in self.active:
            info = self.galaxy.sector(sx, sy)
            for i, b in enumerate(info.bodies):
                if b.name == boss.body:     # where it is this tick
                    return sx, sy, dataclasses.replace(b, pos=self.body_pos(info, i),
                                                       orbit=self.body_arrival(info, i))
        return None

    def _step_bosses(self, pilots: list[tuple[Ship, float]]) -> None:
        """Each boss comes when a pilot does: Pluto's at Pluto's high orbit
        once a pilot is within wake range of it; the Sun's out of sight of
        the first pilot within BOSS_SUN_ZONE star radii of the Sun (moved,
        unseen, to another pilot there while it is idle). A destroyed boss
        is back BOSS_RESPAWN_TICKS later."""
        for boss in BOSSES:
            found = self._boss_body(boss)
            if found is None:
                continue
            sx, sy, b = found
            here = TY.land_key(sx, sy)
            sun = b.kind == BodyKind.STAR
            v = self.ships.get(self.bosses.get(boss.key, 0))
            if v is not None and (v.destroyed or v.boss is not boss):
                v = None
            if sun:
                near = [p for p, w in pilots if self.near(p, sx, sy)
                        and V.length(self.rel_to(p, sx, sy, b.pos)) <= self.star_stop(b) * BOSS_SUN_ZONE]
            else:
                near = [p for p, w in pilots if self.near(p, sx, sy)
                        and V.length(self.rel_to(p, sx, sy, b.arrival)) <= w]
            near = [p for p in near if not self.treaties.calm(p, here)]
            if not near:
                continue
            if v is None:
                if self.ticks < self.boss_back.get(boss.key, 0):
                    continue
                self.spawn_boss(boss, sx, sy, self._boss_place(boss, sx, sy, b, near[0]))
            elif sun and not v.awake and not v.hostile:
                p = near[0]
                pos = self._boss_place(boss, sx, sy, b, p)
                v.sx, v.sy, v.pos, v.vel = sx, sy, pos, V.ZERO
                v.ref, v.fall = -2, V.ZERO
                v.post, v.waypoint = (sx, sy, pos), None

    def _boss_wakes(self) -> None:
        """The Sun's boss leads a fight toward the Sun, where its solar pulse
        is strongest. At dogfight speeds that would take days, so it is its
        wake that does it: while a pilot it fights is within WAKE_START, all
        within WAKE_R (ships not in warp, orbit or dock, shots, blasts) is
        carried sunward together at Boss.wake. Nothing changes between
        them: courses, speeds and aim stand. It stops WAKE_STOP wells out, so
        warp is always a way out; so is opening the range past WAKE_START
        (which ends it for all, so it never parts a wing)."""
        self.towed = {}
        for boss in BOSSES:
            v = self.ships.get(self.bosses.get(boss.key, 0)) if boss.wake else None
            if v is None or v.boss is not boss or v.destroyed:
                continue

            def held(s: Ship, reach: float = WAKE_R) -> bool:
                return s.in_space and not s.warp and s.orbit is None and s.kind != STARBASE \
                    and self.dist(v, s) <= reach
            prey = any(held(p, WAKE_START) for pid in v.hostile
                       if (p := self.ships.get(pid)) is not None)
            info = self.galaxy.sector(v.sx, v.sy)
            i = next((i for i, b in enumerate(info.bodies) if b.name == boss.body), None)
            if not prey or i is None:
                if not v.hostile:
                    v.led = set()
                continue
            to = V.sub(self.body_pos(info, i), v.pos)
            r = V.length(to)
            go = min(boss.wake * self.dt, r - info.wells[i] * WAKE_STOP)
            if go <= 0:
                continue
            d = V.mul(to, go / r)
            for s in self.ships.values():
                if held(s):
                    self.towed[s.id] = d
                    if s.is_player and s.id not in v.led:
                        self.send(s.id, P.Msg(Channel.ALERT, f"{boss.name} is drawing you into the "
                                              f"{boss.body}! Warp out or open the range."))
            v.led = {i for i in self.towed if i in self.players}
            for group in (self.bolts.values(), self.effects, self.rockets.values()):
                for e in group:
                    if self.dist(v, e) <= WAKE_R:
                        e.pos = V.add(e.pos, d)
                        if isinstance(e, Rocket):
                            e.trail = [(x, y, V.add(q, d)) for x, y, q in e.trail]
            for sid in self.towed:               # (last: held() measures from v)
                s = self.ships[sid]
                s.pos = V.add(s.pos, d)
                if s.post is not None and s is v:
                    s.post = (s.post[0], s.post[1], V.add(s.post[2], d))
                if s.waypoint is not None:
                    s.waypoint = V.add(s.waypoint, d)

    def _boss_place(self, boss: Boss, sx: int, sy: int, b: SBody, p: Ship) -> V.Vec:
        """Where a boss appears (sector (sx, sy) coordinates): at the
        planet's high orbit, or (the Sun) in orbit on the pilot's side of
        it, at the pilot's height (at least the autopilot's stopping
        distance), BOSS_SPAWN_OFF along the orbit from them."""
        if b.kind != BodyKind.STAR:
            return b.arrival
        here = V.sub(b.pos, self.rel_to(p, sx, sy, b.pos))      # the pilot, in (sx, sy)
        out = V.sub(here, b.pos)
        r = max(V.length(out), self.star_stop(b))
        out = V.norm(out, (1.0, 0.0, 0.0))
        along = V.norm(V.cross(out, (0.0, 0.0, 1.0)), (0.0, 1.0, 0.0))
        return V.add(V.add(b.pos, V.mul(out, r)), V.mul(along, BOSS_SPAWN_OFF))

    def _garrison_spawn(self, info: SectorInfo, gi: int, k: int) -> Ship:
        g = info.garrisons[gi]
        r = random.Random(info.seed16 * 977 + gi * 31 + k)
        off = (r.uniform(-1, 1), r.uniform(-1, 1), r.uniform(-0.3, 0.3))
        pos = V.add(self.garrison_pos(info, g), V.mul(V.norm(off), r.uniform(2000.0, 6000.0)))
        return self.spawn_vex(info.sx, info.sy, pos, garrison=(info.sx, info.sy, g.body),
                              level=g.level, might=g.might)

    def activate(self, sx: int, sy: int) -> None:
        """Mark a sector as near a pilot. Its garrisons spawn post by post as
        pilots come within wake range of them (_wake_vex)."""
        if (sx, sy) in self.active or not self.galaxy.valid(sx, sy):
            return
        self.active.add((sx, sy))
        self._spawn_posts()

    def wake_range(self, p: Ship) -> float:
        """How near a Vex (or a Vex post) must be to this pilot to be awake."""
        return max(VEX_FORGET, self.detect_range(p)) * VEX_WAKE_MARGIN

    def _pilots_in_space(self) -> list[tuple[Ship, float]]:
        return [(p, self.wake_range(p)) for pid in self.players
                if (p := self.ships.get(pid)) is not None and not p.destroyed]

    def _spawn_posts(self, pilots: list[tuple[Ship, float]] | None = None) -> None:
        """Wake every post a pilot has come within wake range of: one Vex,
        then reinforcements by chance (_step_reinforce)."""
        if pilots is None:
            pilots = self._pilots_in_space()
        for sx, sy in self.active:
            info = self.galaxy.sector(sx, sy)
            for gi, g in enumerate(info.garrisons):
                key = (sx, sy, g.body)
                if key in self.posts:
                    continue
                at = self.garrison_pos(info, g)
                if any(self.near(p, sx, sy) and V.length(self.rel_to(p, sx, sy, at)) <= w
                       for p, w in pilots):
                    self.posts.add(key)
                    if g.count > 0:
                        self._garrison_spawn(info, gi, 0)
                        self.reinforce[key] = self.ticks + VEX_REINFORCE_TICKS

    def _garrison_alive(self, key: tuple[int, int, int]) -> int:
        return sum(1 for v in self.ships.values() if v.garrison == key and not v.destroyed)

    def _reinforce_roll(self, alive: int) -> bool:
        """Does a post with `alive` Vex get one more?"""
        return self.rng.random() < VEX_REINFORCE_CHANCE[alive - 1]

    def _step_reinforce(self, pilots: list[tuple[Ship, float]]) -> None:
        """Due reinforcement rolls, at posts a pilot is near (VEX_REINFORCE_*)."""
        for key, due in list(self.reinforce.items()):
            if self.ticks < due:
                continue
            sx, sy, body = key
            info = self.galaxy.sector(sx, sy)
            gi, g = next(((i, x) for i, x in enumerate(info.garrisons) if x.body == body),
                         (None, None))
            if g is None:
                del self.reinforce[key]
                continue
            at = self.garrison_pos(info, g)
            if not any(self.near(p, sx, sy) and V.length(self.rel_to(p, sx, sy, at)) <= w
                       for p, w in pilots):
                continue                  # nobody near: the roll waits for one
            alive = self._garrison_alive(key)
            if alive == 0 or alive >= g.count or alive > len(VEX_REINFORCE_CHANCE):
                del self.reinforce[key]   # (none left: the respawn timer brings one)
                continue
            if self._reinforce_roll(alive):
                self._garrison_spawn(info, gi, alive + self.ticks)
                self.reinforce[key] = self.ticks + VEX_REINFORCE_TICKS
            else:
                del self.reinforce[key]

    def _wake_vex(self) -> None:
        """Every VEX_WAKE_TICKS: spawn posts pilots have come near, and wake
        or idle each Vex by whether a pilot is within wake range of it. An
        idle Vex stops where it is and drops what it was doing."""
        pilots = self._pilots_in_space()
        self._spawn_posts(pilots)
        self._step_reinforce(pilots)
        self._step_bosses(pilots)
        for v in self.ships.values():
            if v.is_player or v.training or v.destroyed or v.raid or v.ally or v.parley or v.errand:
                continue
            awake = any(self.near(v, p.sx, p.sy) and V.length(self.rel(v, p)) <= w
                        for p, w in pilots)
            if v.awake and not awake:
                v.vel, v.set_speed = V.ZERO, 0.0
                v.target, v.focus = 0, 0
                v.hostile.clear()
                v.ai, v.waypoint = AI_PATROL, None
            v.awake = awake
            if not awake and v.garrison is not None:
                self._send_home(v)

    def _send_home(self, v: Ship) -> None:
        """An idle Vex far from its post (a chase, or the Sun's boss drew the
        fight away: _boss_wakes) is back there, unseen: left where it stopped,
        it would hold its post's place (and be a patrol's quarry) for good."""
        sx, sy, body = v.garrison
        info = self.galaxy.sector(sx, sy)
        g = next((x for x in info.garrisons if x.body == body), None)
        if g is None:
            return
        at = self.garrison_pos(info, g)
        if (self.near(v, sx, sy) and V.length(self.rel_to(v, sx, sy, at)) <= VEX_LEASH
                or self._player_within(sx, sy, at, VEX_RESPAWN_CLEAR)):
            return
        off = (self.rng.uniform(-1, 1), self.rng.uniform(-1, 1), self.rng.uniform(-0.3, 0.3))
        v.sx, v.sy = sx, sy
        v.pos = V.add(at, V.mul(V.norm(off), self.rng.uniform(2000.0, 6000.0)))
        v.post = (sx, sy, v.pos)
        v.ref, v.fall = -2, V.ZERO

    def unspawned_vex(self, sx: int, sy: int) -> int:
        """Vex at this sector's posts that haven't spawned yet (one each:
        a post wakes with one)."""
        return sum(min(1, g.count) for g in self.galaxy.sector(sx, sy).garrisons
                   if (sx, sy, g.body) not in self.posts)

    def activate_around(self, sx: int, sy: int, ring: int = 1) -> None:
        for y in range(sy - ring, sy + ring + 1):
            for x in range(sx - ring, sx + ring + 1):
                self.activate(x, y)

    def add_player(self, name: str, credits: int = START_CREDITS,
                   cargo: dict[int, int] | None = None, missions: int = 0,
                   vault: dict[int, int] | None = None, unlocked=(),
                   blueprints=(), points: dict[str, int] | None = None, feats=(),
                   kept=(), advanced: dict[str, int] | None = None, charted=(),
                   treaties: dict[str, dict] | None = None, daily: str = "",
                   errands: dict | None = None, reach: int = 0, known=(), clues=(), wins=None,
                   prey: dict[str, dict] | None = None, peak: tuple[float, float] = (0.0, 0.0),
                   last_pacify_date: str = "",
                   cloak_backtrace_stacks: dict[str, int] | None = None,
                   offline_slots: dict[tuple[int, int], int] | None = None) -> int:
        """Register a player (in the shipyard, no ship in space yet)."""
        pid = self._alloc_id()
        self.players[pid] = PlayerState(name, credits)
        self.players[pid].cargo = {i: n for i, n in (cargo or {}).items()
                                   if i in ITEMS and n > 0}
        self.players[pid].missions_done = max(0, missions)
        self.players[pid].vault = dict(vault or {})
        self.players[pid].unlocked = set(unlocked)
        self.players[pid].shared = self.shared
        self.players[pid].blueprints = set(blueprints) - set(self.shared.parts)
        self.players[pid].points.update(points or {})
        self.players[pid].feats = set(feats)
        self.players[pid].daily = daily
        self.players[pid].reach, self.players[pid].known = reach, set(known)
        self.players[pid].clues, self.players[pid].wins = list(clues), dict(wins or {})
        self.players[pid].prey, self.players[pid].peak = dict(prey or {}), peak
        if errands:
            st, had = self.players[pid], errands.get("had")
            st.errand = ER.Errand.from_json(errands.get("now"), self)
            st.errands_day = str(errands.get("day", ""))
            st.clue_day = str(errands.get("intel", ""))
            st.errands_had = {x for x in had if isinstance(x, str)} if isinstance(had, list) else set()
        self.players[pid].kept = tuple(kept)
        self.players[pid].advanced = dict(advanced or {})
        self.players[pid].charted = set(charted)
        self.players[pid].treaties = {k: dict(v) for k, v in (treaties or {}).items()}
        self.players[pid].last_pacify_date = last_pacify_date
        self.players[pid].cloak_backtrace_stacks = dict(cloak_backtrace_stacks or {})
        self.players[pid].offline_slots = dict(offline_slots or {})
        return pid

    def errands_saved(self, pid: int) -> dict:
        """What to save of a pilot's planet missions."""
        st = self.players[pid]
        return {"now": st.errand.to_json() if st.errand is not None else None,
                "day": st.errands_day, "intel": st.clue_day, "had": sorted(st.errands_had)}

    def _spawn_point(self, info: SectorInfo, station: SBody) -> tuple[V.Vec, V.Vec]:
        """(position, facing) for a ship leaving a station: on the far side
        from the station's planet, so the planet hangs behind the station."""
        where = self.where(info.sx, info.sy)
        at = where[info.bodies.index(station)]
        planets = [where[i] for i, b in enumerate(info.bodies) if b.kind == BodyKind.PLANET]
        away = (1.0, 0.0, 0.0)
        if planets:
            host = min(planets, key=lambda h: V.dist(h, at))
            away = V.norm(V.sub(at, host))
        pos = V.add(at, V.mul(away, station.radius + SPAWN_OFFSET))
        return pos, V.sub(at, pos)

    def launch(self, pid: int, design: Design, saved: dict | None = None) -> Ship:
        """Commission a validated design and put the ship in space: at the
        home station, or where and as the pilot left it (`saved`, from
        ship_state()) if that was this same design."""
        st = self.players[pid]
        validate(design)
        info, _, station = self.galaxy.nearest_station(*HOME)
        pos, facing = self._spawn_point(info, station)
        n = sum(1 for s in self.ships.values() if s.is_player)
        side = V.norm(V.cross(facing, (0.0, 0.0, 1.0))) if (facing[0] or facing[1]) else (0.0, 1.0, 0.0)
        pos = V.add(pos, V.mul(side, (n % 6) * 120.0))
        ship = self._make_ship(pid, PLAYER, st.name, info.sx, info.sy, pos, design)
        ship.frame = V.Frame(facing)
        GA.fill(ship)
        resumed = saved is not None and self._restore_ship(ship, saved)
        if resumed:
            info = self.galaxy.sector(ship.sx, ship.sy)
        elif isinstance(saved, dict):
            self._restore_prefs(ship, saved, same_ship=False)
        ship.cargo = st.cargo
        self.ships[pid] = ship
        self.treaties.launched(ship, st)
        ended = self._take_up_work(ship, st, saved, resumed)
        if ship.docked is not None:
            AD.reached(self, pid, ship.sx, ship.sy)
        for own in self.book.owned(st.name):
            if own.complete(self.book.now()):
                AD.reached(self, pid, own.sx, own.sy)
        FB.learn(st, list(st.vault))
        back = self._trim_magazines(ship, st)
        self._fit_cargo(ship, sell=True)
        self._cargo_changed(ship)
        self.activate_around(info.sx, info.sy)
        self.send(pid, P.Event(EventKind.LAUNCHED, 0, 0))
        SE.enter(self, ship)
        if resumed:
            self.send(pid, P.Msg(Channel.SYSTEM, "Back where you left off, as you left it."))
        if back:
            self.send(pid, P.Msg(Channel.SYSTEM, f"Torpedo tubes hold fewer rounds now: {back:,} cr back for the upgrades."))
        if ended:
            self.send(pid, P.Msg(Channel.SYSTEM, "Workshop: jobs ended, what they took is back."))
        if st.away_work:
            self.send(pid, P.Msg(Channel.SYSTEM, "Workshop: finished while you were away:"))
            for text in st.away_work:
                self.send(pid, P.Msg(Channel.SYSTEM, text[:60]))
            st.away_work = []
        for text in self.book.take_notices(st.name):     # their station, while they were away
            self.send(pid, P.Msg(Channel.ALERT, text))
        if st.blueprints:
            self.send(pid, P.Msg(Channel.SYSTEM, f"Blueprints aboard: {self._part_names(st.blueprints)}. "
                                                 f"Dock at a Waypoint or your own station."))
        if (text := self.endgame.greeting()) is not None:
            self.send(pid, P.Msg(Channel.ALERT, text))
        for feat in self.shared.take_owed(st.name):      # a fight that ended without them
            if feat == VD.VOID_SCANS_FEAT:
                VD.unlock_scans(self, pid)
            else:
                self._feat(pid, feat)
        self.novae.deliver_pending(pid, st.name)
        self.assign_mission(pid)
        if self.training_drones and not resumed:
            self._spawn_training(ship)
        return ship

    # ---- the workshop between sessions
    def _take_up_work(self, s: Ship, st: PlayerState, saved, resumed: bool) -> bool:
        """The workshop queue saved with the ship. Aboard that same ship
        (`resumed`) it goes on, with the time since if it is docked; else
        what the jobs took comes back. True if they ended that way."""
        work = saved.get("work") if isinstance(saved, dict) else None
        if not isinstance(work, dict):
            return False
        jobs = WS.load_jobs(s, work.get("jobs"))
        if not resumed:
            st.jobs = jobs
            WS.stop_all(self, s, st)
            return bool(jobs)
        at = work.get("at")
        away = 0.0
        if isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at):
            away = max(0.0, self.book.now() - at)       # (the clock may have been set back)
        st.away_work += WS.take_up(self, s, st, jobs, away)
        return False

    def _trim_magazines(self, ship: Ship, st: PlayerState) -> int:
        """Torpedo tubes upgraded past what they may hold now (advanced.trim):
        the credits back, their rounds into the hold."""
        design, kept, back = AD.trim(st, ship.design, st.kept)
        if not back:
            return 0
        had = [(w, w.mag) for w in ship.weapons if w.ammo is not None]
        ship.design = design
        ship.hull.refresh(design)
        self.rearm(ship)
        for w, n in had:
            if n > w.mag:
                ship.cargo[w.ammo] = ship.cargo.get(w.ammo, 0) + n - w.mag
        st.kept = kept
        st.credits += back
        st.credits_dirty = st.design_dirty = st.record_dirty = True
        return back

    def work_away(self, pid: int, design: Design, saved: dict | None) -> tuple[Design, dict] | None:
        """At sign-in, before the shipyard shows the design: what a docked
        ship's workshop did while its pilot was away. Returns the design and
        the ship_state() to save in place of `saved`, or None if there was
        no work or the ship is not at a dock."""
        if not isinstance(saved, dict) or not saved.get("work"):
            return None
        st = self.players[pid]
        s = self._make_ship(pid, PLAYER, st.name, *HOME, V.ZERO, design)     # (never flies)
        if not self._restore_ship(s, saved) or s.docked is None:
            return None
        s.cargo = st.cargo
        self._take_up_work(s, st, saved, True)
        state = self._state_of(s, s.hull, s.shield, s.capacitor, s.weapons, st)
        st.jobs, st.design_dirty = [], False             # (launch() takes them up)
        return s.design, state

    # ---- the ship between sessions
    SHIP_STATE_VERSION = 3   # 2: the solar-system alpha map; 3: munitions (older saves start fresh)

    def ship_state(self, pid: int, leaving: bool = True) -> dict | None:
        """What to save of a pilot's ship (JSON-ready): where it is and its
        damage, magazines and energy. None if there is no ship or it is
        destroyed (they start at the home station).

        The workshop's queue goes with it (_take_up_work). Leaving, a
        practice is ended first (the ship as it was before it). A periodic save (leaving=False) changes nothing; during a practice
        it returns the ship as it was before the practice."""
        s = self.ships.get(pid)
        st = self.players.get(pid)
        if s is None or st is None:
            return None
        if leaving:                              # (a spar: both ships as before it)
            if pid in self.spars.back:
                s.destroyed_ticks = 0
                self._respawn(s)
            self.spars.left(pid)
            self.drills.stop(pid)
        if s.destroyed and pid not in self.spars.back:
            return None
        if leaving:
            if st.practice is not None:
                self._end_practice(pid, "cancelled")
        elif (snap := self.spars.saved(pid)) is not None:
            return self._state_of(s, snap.hull, sum(snap.facets.values()), snap.capacitor, snap.weapons, st)
        elif st.practice is not None and st.practice.snapshot is not None:
            hull, shield, cap, weapons, _cargo = st.practice.snapshot
            return self._state_of(s, hull, shield, cap, weapons, st)
        return self._state_of(s, s.hull, s.shield, s.capacitor, s.weapons, st)

    def _state_of(self, s: Ship, h, shield: float, cap: float, weapons,
                  st: PlayerState) -> dict:
        ref = self.ref_of(s)
        rel = V.sub(s.pos, self.where(s.sx, s.sy)[ref]) if ref >= 0 else s.pos
        if s.docked is not None:
            vel, fall, set_speed = V.ZERO, V.ZERO, 0.0
        elif s.warp:
            cap_v = self.sublight_rating(s)
            v_len = V.length(s.vel)
            vel = V.mul(s.vel, cap_v / v_len) if cap_v > 0 and v_len > cap_v else s.vel
            fall, set_speed = V.ZERO, min(s.set_speed, self.sublight_cap(s))
        else:
            vel, fall, set_speed = s.vel, s.fall, s.set_speed
        state = {
            "v": self.SHIP_STATE_VERSION,
            "design": s.design.to_json(),
            "sector": [s.sx, s.sy],
            "pos": list(s.pos),
            "ref": ref,                  # the body it moves with: back where that is now
            "rel": list(rel),
            "fwd": list(s.frame.fwd),
            "up": list(s.frame.up),
            "vel": list(vel),
            "fall": list(fall),
            "set_speed": set_speed,
            "docked": s.docked,
            "berth": s.berth,
            "sections": [[x.structure, x.armor] for x in h.sections],
            "keel": h.keel,
            "modules": [[m.section, m.slot, m.hp] for m in h.modules],
            "mags": [w.mag for w in weapons],
            "munitions": [w.munition for w in weapons],
            "shield": min(shield, h.stats.shields),
            "capacitor": cap,
            "gas": GA.saved(s),
            "pd": s.point_defense,
            "combat_mode": s.combat_mode,
            "multi": s.multi,
            "shield_face": s.shield_face,
            "third_person": s.third_person,
            "weapon_sel": s.weapon_sel,
            "warp_set": s.warp_set,
            "levels": list(s.levels),
            "cloak_on": s.cloak_on,
        }
        if st.jobs:
            state["work"] = {"at": self.book.now(), "jobs": WS.save_jobs(st)}
        return state

    def _restore_ship(self, s: Ship, saved: dict) -> bool:
        """Put a just-built ship back as ship_state() saved it, if that was
        the same design and the record makes sense. True if it did."""
        def num(v, lo, hi):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError(v)
            return min(hi, max(lo, float(v)))

        def vec(v, lim):
            if not isinstance(v, list) or len(v) != 3:
                raise ValueError(v)
            return (num(v[0], -lim, lim), num(v[1], -lim, lim), num(v[2], -lim, lim))
        try:
            if not isinstance(saved, dict) or saved.get("v") != self.SHIP_STATE_VERSION:
                return False
            if saved.get("design") != json.loads(json.dumps(s.design.to_json())):
                return False                     # a different ship: a fresh one at home
            sx, sy = saved["sector"]
            if not (isinstance(sx, int) and isinstance(sy, int) and self.galaxy.valid(sx, sy)):
                return False
            pos = vec(saved["pos"], SECTOR_HALF)
            fwd, up = vec(saved["fwd"], 2.0), vec(saved["up"], 2.0)
            if V.length(fwd) < 0.5:
                return False
            h = s.hull
            secs = saved["sections"]
            if not isinstance(secs, list) or len(secs) != len(h.sections):
                return False
            vals = [(num(a, 0.0, x.max_structure), num(b, 0.0, x.max_armor))
                    for x, (a, b) in zip(h.sections, secs)]
            keel = num(saved["keel"], 0.0, h.max_keel)
            hps: dict[int, float] = {}               # index in hull.modules -> hp
            where = {(m.section, m.slot): i for i, m in enumerate(h.modules)}
            for row in saved["modules"]:
                sec, slot, hp = row
                i = where.get((sec, slot)) if isinstance(sec, int) and isinstance(slot, int) else None
                if i is not None:
                    hps[i] = num(hp, 0.0, h.modules[i].max_hp)
            mags = saved["mags"]
            shield = num(saved["shield"], 0.0, h.stats.shields)
            cap = num(saved["capacitor"], 0.0, h.stats.capacitor)
            docked = saved.get("docked")
            ref = saved.get("ref", -1)
            rel = vec(saved["rel"], SECTOR_HALF) if "rel" in saved else None
            vel = vec(saved["vel"], PH.C) if "vel" in saved else V.ZERO
            fall = vec(saved["fall"], PH.C) if "fall" in saved else V.ZERO
            set_speed = num(saved["set_speed"], 0.0, self.sublight_cap(s)) if "set_speed" in saved else 0.0
        except (KeyError, TypeError, ValueError) as e:
            log.info("%s: saved ship not restored (%s: %s)", s.name, type(e).__name__, e)
            return False
        if keel <= 0:
            return False                         # it was a wreck: a fresh one
        info = self.galaxy.sector(sx, sy)
        if not (isinstance(docked, int) and not isinstance(docked, bool) and (
                0 <= docked < len(info.bodies) and info.bodies[docked].kind == BodyKind.STATION
                or len(info.bodies) <= docked < P.MAX_BODIES)):
            docked = None
        if (rel is not None and isinstance(ref, int) and not isinstance(ref, bool)
                and 0 <= ref < len(info.bodies)):
            # the planet has moved on since (a restart puts it where it is
            # today): the ship comes back beside it, not where it was
            pos = V.add(self.where(sx, sy)[ref], rel)
            pos = tuple(min(SECTOR_HALF, max(-SECTOR_HALF, x)) for x in pos)
        s.sx, s.sy, s.pos = sx, sy, pos
        s.frame = V.Frame(fwd, up)
        s.docked, s.berth = docked, 0
        s.point_defense = saved.get("pd") is True
        if docked is not None and docked >= len(self.galaxy.sector(sx, sy).bodies):
            # a player station's berth: still there, finished and theirs?
            berth = saved.get("berth")
            stn = self.book.stations.get(berth) if isinstance(berth, int) else None
            idx = self._chart_index(stn) if stn is not None else None
            p = self.players.get(s.id)
            if idx is not None and p is not None and stn.friend(p.name) \
                    and (stn.sx, stn.sy) == (sx, sy):
                s.docked, s.berth = idx, stn.id
            else:
                s.docked = None
        if s.docked is not None:
            s.vel, s.fall, s.set_speed = V.ZERO, V.ZERO, 0.0
        else:
            s.vel, s.fall, s.set_speed = vel, fall, set_speed
        for x, (a, b) in zip(h.sections, vals):
            x.structure, x.armor, x.heat = a, b, 0.0
        h.keel = keel
        for i, hp in hps.items():
            h.modules[i].hp = hp
        muns = saved.get("munitions")
        if isinstance(muns, list) and len(muns) == len(s.weapons):
            self._arm(s, {(w.section, w.slot): m for w, m in zip(s.weapons, muns)
                          if isinstance(m, int) and not isinstance(m, bool)})
        if isinstance(mags, list) and len(mags) == len(s.weapons):
            for w, n in zip(s.weapons, mags):
                if isinstance(n, int) and not isinstance(n, bool):
                    w.mag = max(0, min(w.mag, n))     # never more than a fresh magazine
        s.shield, s.capacitor = shield, cap
        GA.restore(s, saved.get("gas"))
        self._restore_prefs(s, saved, same_ship=True)
        return True

    def _restore_prefs(self, s: Ship, saved: dict, same_ship: bool) -> None:
        """Restore pilot flight/HUD control settings from a saved record."""
        cm = saved.get("combat_mode")
        if isinstance(cm, int) and not isinstance(cm, bool) and 0 <= cm < len(COMBAT_MODES):
            s.combat_mode = cm
        if isinstance(saved.get("third_person"), bool):
            s.third_person = saved["third_person"]
        if saved.get("multi") is True and (same_ship or self.lock_max(s) >= 2):
            s.multi = True
        if saved.get("pd") is True and (same_ship or PD.able(s)):
            s.point_defense = True
        if saved.get("shield_face") is True and s.docked is None and len(s.facet_max()) >= 2:
            s.shield_face = True
        ws = saved.get("weapon_sel")
        if same_ship and s.weapons and isinstance(ws, int) and not isinstance(ws, bool):
            s.weapon_sel = max(0, min(len(s.weapons) - 1, ws))
        wset = saved.get("warp_set")
        if isinstance(wset, (int, float)) and not isinstance(wset, bool) and math.isfinite(wset):
            s.warp_set = max(WARP_MIN, min(max(WARP_MIN, self.warp_cap(s)), float(wset)))
        lv = saved.get("levels")
        if isinstance(lv, list) and len(lv) == NSYS \
                and all(isinstance(x, int) and not isinstance(x, bool) for x in lv):
            s.levels = [max(0, min(LEVEL_MAX, x)) for x in lv]
        if same_ship and saved.get("cloak_on") is True and not CL.problem(s):
            s.cloak_on = True
            CL._hide(self, s)

    def refit(self, pid: int, design: Design) -> Ship:
        """Rebuild a docked ship to a new design where it sits. Position,
        dock, cargo, target and mission carry over; launchers start empty and
        load from the hold."""
        old = self.ships[pid]
        st = self.players.get(pid)
        # what stays keeps its alloy and upgrades, what comes off leaves them
        # with the yard for the next one; the frame keeps its hardpoints
        had = st.kept if st is not None else ()
        design, kept = refit_design(old.design, design, had)
        validate(design)
        if st is not None and kept != had:
            st.kept, st.record_dirty = kept, True
            self._tell_kept(pid, had, kept)
        for w in old.weapons:                  # unload the old magazines into the hold
            if w.ammo is not None and w.mag > 0:
                old.cargo[w.ammo] = old.cargo.get(w.ammo, 0) + w.mag
        if st is not None and st.jobs:         # (a slot being added to this frame goes on)
            slots = [j for j in st.jobs if j.kind == WS.HARDPOINT and design.frame == old.design.frame]
            st.jobs = [j for j in st.jobs if j not in slots]
            if st.jobs:
                WS.stop_all(self, old, st, "Workshop: jobs ended by the refit.")
            st.jobs = slots
            st.repair_credit.clear()
        ship = self._make_ship(pid, PLAYER, old.name, old.sx, old.sy, old.pos, design)
        ship.frame, ship.docked, ship.cargo = old.frame, old.docked, old.cargo
        ship.target, ship.third_person = old.target, old.third_person
        ship.multi = old.multi and self.lock_max(ship) >= 2
        ship.combat_mode = old.combat_mode
        ship.point_defense = old.point_defense and PD.able(ship)
        ship.shield_face = old.shield_face and ship.docked is None and len(ship.facet_max()) >= 2
        ship.levels = list(old.levels)
        ship.warp_set = max(WARP_MIN, min(max(WARP_MIN, self.warp_cap(ship)), old.warp_set))
        if ship.weapons:
            ship.weapon_sel = min(old.weapon_sel, len(ship.weapons) - 1)
        self._arm(ship, old.loadout)           # launchers that stay keep their rounds' kind
        for w in ship.weapons:
            w.mag = 0
        GA.move(old, ship)
        self.ships[pid] = ship
        self._fit_cargo(ship, sell=True)
        self._cargo_changed(ship)
        return ship

    def _tell_kept(self, pid: int, had: tuple, kept: tuple) -> None:
        """After a refit: whose upgrades (or alloy) the yard now keeps, and
        whose went back in."""
        def names(a, b) -> str:
            """The parts `a` has more of than `b`."""
            more = Counter(k for k in a) - Counter(k for k in b)
            return ", ".join(sorted({PARTS[k.part].name for k in more}))
        for what, parts in (("Upgrades kept for later", names(kept, had)),
                            ("Upgrades back in", names(had, kept))):
            if parts:
                self.send(pid, P.Msg(Channel.SYSTEM, f"{what}: {parts}."[:60]))

    def _spawn_training(self, s: Ship) -> None:
        # a little off the nose, so a new pilot finds it without a search
        ahead = V.add(s.pos, V.mul(s.frame.right, TRAINING_DISTANCE * 0.15))
        ahead = V.add(ahead, V.mul(s.frame.fwd, TRAINING_DISTANCE * 0.95))
        d = self.spawn_vex(s.sx, s.sy, V.add(ahead, V.mul(s.frame.up, 150.0)), training=True)
        d.owner = s.id
        d.hostile.add(s.id)                      # a drone is there to be fought
        d.frame = V.Frame(V.sub(s.pos, d.pos))
        self.send(s.id, P.Msg(Channel.HAIL, "Waypoint control: training drone launched. "
                              "Weapons free."))

    def remove_player(self, pid: int) -> None:
        st = self.players.get(pid)
        self.drills.stop(pid)
        self.spars.left(pid)
        self.duels.left(pid)
        self.fair.left(pid)
        self.treaties.left(pid)
        self.errands.left(pid)
        self.guide.left(pid)
        self.tempers.forget(pid)
        self.intel.left(pid)
        if st is not None and st.fight is not None:
            self.end_fight(pid, "left", tell=False)
        for d in [o for o in self.ships.values() if o.training and o.owner == pid]:
            del self.ships[d.id]                 # a pilot's drone leaves with them
        self.ships.pop(pid, None)
        self.players.pop(pid, None)
        CL.forget(self, pid)
        self.training_timers.pop(pid, None)
        self.safe_warned.pop(pid, None)

    # ------------------------------------------------------------- assets
    def set_manifest(self, pid: int, entries: list[tuple[int, int]]) -> bool:
        """The client's asset list. True if it brings any custom assets."""
        st = self.players.get(pid)
        if st is None:
            return False
        st.assets_rev += 1
        if self.policy is not None and self.policy.suspended(st.name):
            st.formats = {}              # repeat infringer: no custom assets at all
            return False
        st.formats = {tag: fmt for tag, fmt in entries if fmt in CUSTOM_ASSETS.get(tag, ())}
        return bool(st.formats)

    def set_model(self, pid: int, tag: int, wm: P.WireModel) -> str | None:
        """Store a client model. Returns a problem text, or None if accepted."""
        st = self.players.get(pid)
        if st is None:
            return "not joined"
        why = wm.problem()
        if why is not None:
            return why
        st.models[tag] = VW.model_from_wire(wm)
        st.assets_rev += 1
        return None

    def set_texture(self, pid: int, tag: int, value: bytes) -> str | None:
        """Store a client texture (format byte, w, h, w*h palette indices,
        255 transparent). Returns a problem text, or None if accepted."""
        st = self.players.get(pid)
        if st is None:
            return "not joined"
        if len(value) < 3 or value[0] != AssetFormat.TEXTURE:
            return "not a texture"
        w, h = value[1], value[2]
        if not (1 <= w <= P.MAX_TEXTURE and 1 <= h <= P.MAX_TEXTURE) or len(value) != 3 + w * h:
            return "bad texture size"
        st.textures[tag] = np.frombuffer(value[3:], np.uint8).reshape(h, w).copy()
        st.looks.pop(tag, None)
        st.assets_rev += 1
        return None

    def set_palette(self, pid: int, value: bytes) -> str | None:
        st = self.players.get(pid)
        if st is None:
            return "not joined"
        pal, why = D.palette_from_asset(value)
        if pal is None:
            return why
        st.set_palette(pal)
        return None

    def palette_msg(self, pid: int) -> P.Palette:
        st = self.players.get(pid)
        pal = st.palette if st is not None else D.PALETTE
        return P.Palette(P.ART_BASE, pal.art.astype(np.uint8).tobytes())

    def asset_chunk(self, pid: int, msg: P.Asset) -> str | None | bool:
        """Collect an ASSET chunk. Returns False while incomplete, else the
        problem text (or None) for the finished asset."""
        st = self.players.get(pid)
        if st is None:
            return "not joined"
        if self.policy is not None and self.policy.suspended(st.name):
            st.uploads.clear()           # answered once, on the last chunk
            if msg.at + len(msg.data) < msg.total:
                return False
            return "custom assets are disabled for this callsign"
        if msg.tag not in CUSTOM_ASSETS:          # never buffered
            if msg.at + len(msg.data) < msg.total:
                return False
            return "only your ship and palette can be customised"
        buf = st.uploads.get(msg.tag)
        if msg.at == 0:
            buf = st.uploads[msg.tag] = bytearray()
        if buf is None or msg.at != len(buf) or msg.at + len(msg.data) > msg.total:
            st.uploads.pop(msg.tag, None)
            return "chunks out of order"
        buf += msg.data
        if len(buf) < msg.total:
            return False
        value = bytes(st.uploads.pop(msg.tag))
        if value[0] not in CUSTOM_ASSETS[msg.tag]:
            return "wrong format for this tag"
        if value[0] == AssetFormat.TEXTURE:
            return self.set_texture(pid, msg.tag, value)
        if value[0] == AssetFormat.PALETTE:
            return self.set_palette(pid, value)
        try:
            wm = P.WireModel.read(P.Reader(value))
        except P.ProtocolError as e:
            return str(e).removeprefix("ASSET: ")
        return self.set_model(pid, msg.tag, wm)

    # ------------------------------------------------------------- outbox
    def send(self, pid: int, msg: P.Message) -> None:
        st = self.players.get(pid)
        if st is not None:
            st.outbox.append(msg)

    def announce(self, text: str, kind: str, exclude: int | None = None) -> None:
        """What every pilot should know: an ALERT to those who are on, and the
        news (news.py) for the rest. exclude: skip that pid's in-game alert."""
        for pid in self.players:
            if pid == exclude:
                continue
            for line in lines(text):
                self.send(pid, P.Msg(Channel.ALERT, line))
        self.news.post(text, kind)

    def drain(self, pid: int) -> list[P.Message]:
        st = self.players.get(pid)
        if st is None:
            return []
        out, st.outbox = st.outbox, []
        return out

    def broadcast_near(self, e, msg: P.Message) -> None:
        """To every player whose sector is next to e's."""
        for pid, st in self.players.items():
            s = self.ships.get(pid)
            if s is not None and self.near(s, e.sx, e.sy):
                st.outbox.append(msg)

    def pay(self, pid: int, amount: int, reason: int, text: str) -> None:
        st = self.players.get(pid)
        if st is None or amount <= 0:
            return
        st.credits += amount
        st.credits_dirty = True
        self.send(pid, P.Event(EventKind.CREDITS, min(0xFFFF, amount), reason))
        self.send(pid, P.Msg(Channel.MISSION if reason == CreditReason.MISSION
                             else Channel.SYSTEM, text))

    def daily_pay(self, pid: int) -> None:
        """Once a day (the server's calendar day, as the nightly restart's
        clock has it) a pilot is paid DAILY_CREDITS, and DAILY_PER_STATION for
        each finished starbase they own. Days they were not on are not made
        up. `daily` is saved in the same write as the credits."""
        st = self.players[pid]
        today = datetime.date.fromtimestamp(self.book.now()).isoformat()
        if today <= st.daily:                    # (or the clock was set back)
            return
        st.daily = today
        st.record_dirty = True
        n = self.book.finished_of(st.name)
        amount = DAILY_CREDITS + n * DAILY_PER_STATION
        self.pay(pid, amount, CreditReason.DAILY, f"Daily pay: {amount} cr" + (
            f" ({n} starbase{'' if n == 1 else 's'})." if n else "."))

    # ------------------------------------------------------------- inputs
    def set_input(self, pid: int, seq: int, controls: int, sent_ms: int | None = None,
                  at: float = 0.0) -> None:
        """A pilot's INPUT, arriving `at` seconds after the last tick, sent
        at `sent_ms` on the client's clock (u16 ms).

        Steering replays the pilot's own timeline: the old controls turned
        the ship from their INPUT's arrival until now, and this INPUT says
        how long the pilot actually held them (sent_ms minus the last
        INPUT's). The difference, which is network jitter, is turned now
        (backwards if the server ran them longer), so the ship ends up
        exactly where the pilot's keys put it, only later by the latency.
        `lead` bounds how far the client's clock may run ahead of the
        server's, so a client cannot claim extra turning."""
        s = self.ships.get(pid)
        if s is None:
            return
        at = max(0.0, min(self.dt, at))
        if at > s.turned:
            self._turn_manual(s, at - s.turned)
            s.held += at - s.turned
            s.turned = at
        if sent_ms is not None and s.sent_ms is not None and s.held < INPUT_GAP_MAX:
            need = ((sent_ms - s.sent_ms) & 0xFFFF) / 1000.0
            # forgive a little lead with time: clock drift, never a cheat
            lead = s.lead - math.copysign(min(abs(s.lead), LEAD_FORGIVE * s.held), s.lead)
            new = max(-LEAD_BEHIND, min(LEAD_AHEAD, lead + need - s.held))
            self._turn_manual(s, new - lead)
            s.lead = new
        elif sent_ms is not None:
            s.lead = 0.0                     # first INPUT, or after a long silence
        s.sent_ms = sent_ms
        s.held = 0.0
        s.seq = seq
        s.controls = controls & Controls.ALL
        if s.controls & 0x3F and s.course is not None and not s.course.follow:
            self._cancel_course(s, "Autopilot off: manual control.")

    def _cancel_course(self, s: Ship, text: str | None = None) -> None:
        if s.course is None:
            return
        if text is None and s.course.follow:
            text = "Disengaged."             # (warp, a course, ...)
        if s.course.follow:
            s.weapon_none = False
        s.course = None
        if s.ap_warp is not None and s.warp:
            self._drop_warp(s, WarpDrop.AUTOPILOT)
        s.ap_warp = None
        s.set_speed = min(s.speed, self.sublight_cap(s))    # keep cruising
        if text:
            self.send(s.id, P.Msg(Channel.SYSTEM, text))

    def action(self, pid: int, action: int) -> None:
        s = self.ships.get(pid)
        if s is None or s.destroyed:
            return
        if s.watch:                              # their station's defenses are being tested
            if action == Action.DOCK_ORBIT:
                self.drills.stop(pid)
            elif action not in (Action.TOGGLE_CAMERA, Action.NEXT_WEAPON):
                self.send(pid, P.Msg(Channel.SYSTEM, DR.BUSY))
            return
        if action == Action.NEXT_WEAPON and s.weapons:
            # weapon *groups*: jump to the next weapon of a different type
            # (those switched off aren't on the HUD: past them)
            s.weapon_none = False
            cur = s.weapons[s.weapon_sel % len(s.weapons)].part
            n = len(s.weapons)
            for k in range(1, n + 1):
                j = (s.weapon_sel + k) % n
                if s.weapons[j].part != cur and not s.hull.modules[s.weapons[j].module_index].off:
                    s.weapon_sel = j
                    break
        elif action == Action.ENGAGE:
            # X,T,θ,n: engaged, it lets go (the lock stays); else it locks
            # the next contact and engages it in the current combat mode
            if s.course is not None and s.course.follow:
                self._cancel_course(s, "Disengaged.")
            else:
                self._cycle_target(s)
                if s.target:
                    self.set_target(s.id, s.target, follow=True)
                else:
                    self.send(s.id, P.Msg(Channel.SYSTEM, "No contacts to engage."))
        elif action in (Action.MODE_ATK_Z80, Action.MODE_ATK_EZ80, Action.MODE_DEFENSE):
            if action == Action.MODE_ATK_Z80 and s.extra:     # (it turns to one target)
                self.send(s.id, P.Msg(Channel.SYSTEM, "ATK Z80 takes one target. [apps]: single."))
                return
            s.combat_mode = action - Action.MODE_ATK_Z80
            s.weapon_none = False
            if s.course is not None and s.course.follow:
                s.course.guard = -1
            self.send(s.id, P.Msg(Channel.SYSTEM, f"Mode {COMBAT_MODES[s.combat_mode]}."))
        elif action == Action.MULTI_TARGET:
            self._toggle_multi(s)
        elif action == Action.POINT_DEFENSE:
            PD.toggle(self, s)
        elif action in (Action.SHIELDS_EQUAL, Action.SHIELDS_FACE):
            SD.order(self, s, action == Action.SHIELDS_FACE)
        elif action == Action.TOGGLE_CAMERA:
            s.third_person = not s.third_person
        elif action == Action.ALL_STOP and s.course is not None and s.course.follow:
            s.course.manual, s.set_speed = True, 0.0     # engaged: hold station, still on it
        elif action == Action.ALL_STOP:
            self._leave_orbit(s)
            s.course = None
            s.ap_warp = None
            s.set_speed = 0.0
            self._drop_warp(s, WarpDrop.PILOT)
        elif action in (Action.SPEED_UP, Action.SPEED_DOWN) and not s.warp \
                and s.course is not None and s.course.follow:
            # engaged: the speed keys take the throttle, the lock and the
            # turning stay
            c = s.course
            if not c.manual:
                c.manual, s.set_speed = True, min(s.speed, self.sublight_cap(s))
            s.set_speed = ladder_step(s.set_speed, action == Action.SPEED_UP, self.sublight_cap(s))
        elif action in (Action.SPEED_UP, Action.SPEED_DOWN):
            self._cancel_course(s)
            self._leave_orbit(s)
            up = action == Action.SPEED_UP
            if up:
                s.docked, s.berth = None, 0
            if s.warp:
                cap = self.warp_cap(s)
                s.warp_set = round(s.warp_set + (WARP_STEP if up else -WARP_STEP), 1)
                s.warp_set = max(WARP_MIN, min(max(WARP_MIN, cap), s.warp_set))
            else:
                s.set_speed = ladder_step(s.set_speed, up, self.sublight_cap(s))
        elif action == Action.WARP:
            if s.warp:
                self._cancel_course(s)
                self._drop_warp(s, WarpDrop.PILOT)
            else:
                self._engage_warp(s)
        elif action == Action.CANCEL_COURSE:
            self._cancel_course(s, "Autopilot off.")
        elif action == Action.DOCK_ORBIT and self.drills.break_off(pid):
            pass                                 # (they were testing their station's defenses)
        elif action == Action.DOCK_ORBIT:
            self._dock_or_orbit(s)
        elif action == Action.FIRE_AT_WILL:
            self._fire_at_will(s)
        elif action == Action.CLOAK:
            CL.toggle(self, s)
        elif action == Action.INTERPOSE:
            QI.jump(self, s)

    # ------------------------------------------------------ dock / orbit
    def _dock_or_orbit(self, s: Ship) -> None:
        """[y=]: dock at a station in range, else orbit a planet in range;
        in orbit, leave it."""
        def say(text: str) -> None:
            self.send(s.id, P.Msg(Channel.SYSTEM, text))

        if s.docked is not None or s.destroyed:
            return
        if self.treaties.hailed(s.id) is not None:     # (before all else: somebody waits)
            self.send(s.id, PN.space_panel(self, s))
            return
        if s.orbit is not None:
            own = self.book.owned(s.name)
            self._leave_orbit(s, "Leaving orbit." if len(own) >= SN.MAX_OWNED and all(x.done_at for x in own) else
                              "Leaving orbit. [y=] now: your station.")
            s.left_orbit = self.ticks
            return
        if s.warp:
            return say("Drop out of warp first.")
        info = self.galaxy.sector(s.sx, s.sy)
        for idx, b in info.stations():
            if V.length(self.rel_to(s, info.sx, info.sy, self.body_pos(info, idx))) \
                    <= b.radius + DOCK_EXTRA:
                self._cancel_course(s)
                s.set_speed = 0.0
                if s.speed > DOCK_MAX_SPEED:
                    s.dock_req = idx
                    return say("Docking: slowing down.")
                return self._dock(s, idx)
        sites = [o for x in self.book.unfinished(s.name) if (o := self.ships.get(x.ship)) is not None]
        if any(self.near(s, o.sx, o.sy) and self.dist(s, o) <= SN.STATION_NEAR for o in sites) \
                or self.ticks - s.left_orbit <= SITE_TICKS:
            # their building site wants steel; or by a planet, where [y=] is for
            # orbit, just out of it: this is how a station is founded there
            self.send(s.id, PN.space_panel(self, s))
            return
        st = self._station_in_range(s)
        if st is not None:
            ok, why = self._may_dock(s, st)
            if not ok:
                return say(why)
            idx = self._chart_index(st)
            self._cancel_course(s)
            s.set_speed = 0.0
            if s.speed > DOCK_MAX_SPEED:
                s.dock_req = idx
                return say("Docking: slowing down.")
            return self._dock(s, idx)
        best = None
        for idx, b in enumerate(info.bodies):
            if b.kind != BodyKind.PLANET:
                continue
            d = V.length(self.rel_to(s, info.sx, info.sy, self.body_pos(info, idx)))
            if d <= b.radius * ORBIT_RANGE and (best is None or d < best[0]):
                best = (d, idx, b)
        if best is None:
            self.send(s.id, PN.space_panel(self, s))   # [y=] in space: found or supply a station
            return
        d, idx, b = best
        self._cancel_course(s)
        centre = V.add(s.pos, self.rel_to(s, info.sx, info.sy, self.body_pos(info, idx)))
        out = V.sub(s.pos, centre)
        r = max(d, b.radius * ORBIT_FLOOR)
        out = V.mul(V.norm(out), r)
        # the orbital plane holds the way the ship is going (or facing)
        along = s.vel if s.speed > 1.0 else s.frame.fwd
        axis = V.cross(out, along)
        if V.length(axis) < 1e-6 * r:                      # heading straight in/out
            axis = V.cross(out, (0.0, 0.0, 1.0))
            if V.length(axis) < 1e-6 * r:
                axis = V.cross(out, (1.0, 0.0, 0.0))
        speed = math.sqrt(G * b.mass / r) if b.mass > 0 else orbital_speed(b.radius, r)
        o = Orbit(idx, centre, V.norm(axis), r, speed)
        s.orbit = o
        s.pos = V.add(centre, out)
        s.set_speed = 0.0
        s.vel = V.mul(V.norm(V.cross(o.axis, out)), o.speed)
        say(f"Orbit: {body_name(info, idx)}, {(r - b.radius) / 1000:,.0f} km up, "
            f"{o.speed / 1000:.1f} km/s.")

    def _station_in_range(self, s: Ship) -> SN.Station | None:
        """The player station s is close enough to dock at, if any."""
        for st in self.book.in_sector(s.sx, s.sy):
            o = self.ships.get(st.ship)
            if o is not None and self.dist(s, o) <= SN.STATION_RADIUS + SN.STATION_DOCK:
                return st
        return None

    def _may_dock(self, s: Ship, st: SN.Station) -> tuple[bool, str]:
        p = self.players.get(s.id)
        if not st.complete(self.book.now()):
            return False, f"{st.name}: {'moving in' if st.moving else 'under construction'}."
        if p is None or not st.friend(p.name):
            return False, f"{st.name}: docking refused (members only)."
        if self._chart_index(st) is None:
            return False, f"{st.name}: no berth free."
        return True, ""

    def _chart_index(self, st: SN.Station) -> int | None:
        info = self.galaxy.sector(st.sx, st.sy)
        for k, x in enumerate(self.charted(st.sx, st.sy)):
            if x.id == st.id:
                return len(info.bodies) + k
        return None

    def _dock(self, s: Ship, idx: int) -> None:
        if self.drills.break_off(s.id):
            return
        info = self.galaxy.sector(s.sx, s.sy)
        st = self.station_at(info, idx)
        s.berth = st.id if st is not None else 0
        s.dock_req = None
        self.spars.docked(s.id)                  # (before anything can be sold here)
        s.docked = idx
        s.vel = s.fall = V.ZERO
        s.set_speed = 0.0
        self.send(s.id, P.Event(EventKind.DOCKED, idx, 0))
        if s.id in self.players:
            AD.reached(self, s.id, s.sx, s.sy)
        self._tell_blueprints(s)

    @staticmethod
    def _part_names(parts) -> str:
        return " and ".join(print_name(p) for p in sorted(parts))

    def builds(self, pid: int) -> set[int]:
        """The blueprint parts this pilot's shipyard has: their own, and what
        anyone has shared at a Waypoint."""
        return self.players[pid].unlocked | set(self.shared.parts)

    def _blueprint_place(self, s: Ship) -> str:
        """What this berth does with a blueprint: "share" (a Waypoint),
        "own" (the pilot's own station), "" (nothing: another's station)."""
        st = self.station_at(self.galaxy.sector(s.sx, s.sy), s.docked)
        return "share" if st is None else "own" if st.owned_by(s.name) else ""

    def _tell_blueprints(self, s: Ship) -> None:
        """Docked with blueprints aboard: what the pilot can do with them
        here (the station's Refit tab; redeem_blueprint)."""
        p = self.players.get(s.id)
        if p is None or not p.blueprints or s.docked is None:
            return
        where = self._blueprint_place(s)
        if where == "share" and p.blueprints - PERSONAL:
            self.send(s.id, P.Msg(Channel.SYSTEM, "Blueprints aboard: share them with every pilot in the "
                                                  f"Refit tab, {BLUEPRINT_PAY:,} cr each."))
            if not p.blueprints & PERSONAL:
                return
        self.send(s.id, P.Msg(Channel.SYSTEM, "Blueprints aboard: unlock them for yourself in the Refit tab."
                              if where else "Blueprints aboard: take them to a Waypoint or your own station."))

    def frame_bought(self, pid: int, frame: int) -> None:
        """The pilot bought this frame (not one they had): its blueprint, if it has one
        and it is not theirs yet, is aboard."""
        p, part = self.players[pid], FRAMES[frame].blueprint
        if not part or part in p.unlocked or part in p.blueprints:
            return
        p.blueprints.add(part)
        p.record_dirty = True
        self.send(pid, P.Msg(Channel.SYSTEM, f"Aboard: the {PARTS[part].name} blueprint, yours alone. "
                                             "Unlock it in the Refit tab."))

    def redeem_blueprint(self, pid: int, part: int) -> str:
        """Hand in a blueprint where the pilot is docked. At their own
        station: the part is in their shipyard (to buy), nobody else's. At a
        Waypoint: in everyone's, for good, for BLUEPRINT_PAY and a
        diplomacy point. One that came with a ship (PERSONAL) is the pilot's
        alone at either. Returns the panel's note."""
        p, s = self.players[pid], self.ships.get(pid)
        if s is None or s.docked is None or part not in p.blueprints:
            return "!That blueprint is not aboard."
        name, where = print_name(part), self._blueprint_place(s)
        if not where:
            return "!Only at a Waypoint or your own station."
        if where == "own" or part in PERSONAL:
            if part in p.unlocked:
                return "!Yours already." + ("" if part in PERSONAL else " A Waypoint pays for it.")
            p.unlocked.add(part)
            p.blueprints.discard(part)
            p.record_dirty = p.catalog_dirty = True
            return f"{name}: your starbase can fit it now." if part in BASE_PARTS else \
                f"{name}: every station sells it to you now." if part in ITEM_PRINTS.values() else \
                f"{name}: in your shipyard now."
        self.shared.share(part, p.name)
        for q in self.players.values():
            q.catalog_dirty = True
            if part in q.blueprints:             # (another copy is worth nothing now)
                q.blueprints.discard(part)
                q.record_dirty = True
        self.pay(pid, BLUEPRINT_PAY, CreditReason.MISSION,
                 f"{name} blueprint shared: {BLUEPRINT_PAY:,} cr.")
        self.award(pid, "diplomacy")
        text = f"{p.name} shared the {name} blueprint: every " + (
            "starbase can fit it now." if part in BASE_PARTS else
            "station sells it now." if part in ITEM_PRINTS.values() else "shipyard sells it now.")
        for q in self.players:
            if q != pid:
                self.send(q, P.Msg(Channel.SYSTEM, text))
        self.news.post(text, "tech")
        log.info("%s shared the %s blueprint", p.name, name)
        return f"Shared. +{BLUEPRINT_PAY:,} cr, +1 diplomacy."

    def award(self, pid: int, kind: str, n: int = 1) -> None:
        """n points of a kind (store.POINTS) to a pilot, or (n < 0) from them:
        never below none."""
        p = self.players[pid]
        p.points[kind] = max(0, p.points[kind] + n)
        p.record_dirty = True
        self.send(pid, P.Msg(Channel.SYSTEM, f"{n:+d} {kind} point{'s' if abs(n) != 1 else ''} "
                                             f"(you have {p.points[kind]})."))

    def _feat(self, pid: int, feat: str) -> None:
        """A feat gives its points (feat_points) once in a pilot's life."""
        p = self.players[pid]
        got: dict[str, int] = {}
        for noted, kind, n in feat_points(feat):
            if noted not in p.feats:
                p.feats.add(noted)
                got[kind] = got.get(kind, 0) + n
        for kind, n in got.items():
            self.award(pid, kind, n)

    def _boss_feat(self, v: Ship, killer: int) -> None:
        """Whoever damaged this boss shares its feat, however it died: also
        those shot down on the way, and (when they next launch) those who
        have signed off."""
        unlock_void = v.boss.key.startswith("void:") and ring_of(v.sx, v.sy) >= VD.VOID_SCAN_RING
        has_feat = bool(feat_points(v.boss.key))
        if not has_feat and not unlock_void:
            return
        names = set(v.fought)
        if killer in self.players:
            names.add(self.players[killer].name.lower())
        for pid, p in self.players.items():
            if p.name.lower() in names:
                names.discard(p.name.lower())
                if has_feat:
                    self._feat(pid, v.boss.key)
                if unlock_void:
                    VD.unlock_scans(self, pid)
        for name in sorted(names):
            if has_feat:
                self.shared.owe(name, v.boss.key)
            if unlock_void:
                self.shared.owe(name, VD.VOID_SCANS_FEAT)

    def _step_dock_request(self, s: Ship) -> None:
        """Dock once slow enough; any move away (throttle, course, warp,
        leaving range) drops the request."""
        idx = s.dock_req
        info = self.galaxy.sector(s.sx, s.sy)
        b = info.bodies[idx] if idx < len(info.bodies) else None
        st = self.station_at(info, idx)
        if st is not None:
            if (s.set_speed > 0.0 or s.warp or s.course is not None
                    or self._station_in_range(s) is not st):
                s.dock_req = None
                self.send(s.id, P.Msg(Channel.SYSTEM, "Docking cancelled."))
            elif s.speed <= DOCK_MAX_SPEED:
                self._dock(s, idx)
            return
        if (b is None or b.kind != BodyKind.STATION or s.set_speed > 0.0 or s.warp
                or s.course is not None or s.orbit is not None
                or V.length(self.rel_to(s, info.sx, info.sy, self.body_pos(info, idx)))
                > b.radius + DOCK_EXTRA):
            s.dock_req = None
            self.send(s.id, P.Msg(Channel.SYSTEM, "Docking cancelled."))
        elif s.speed <= DOCK_MAX_SPEED:
            self._dock(s, idx)

    def _leave_orbit(self, s: Ship, text: str | None = None) -> None:
        """Out of orbit: the drive takes over again, cruising at the orbital
        speed (or the engine's limit) along the nose."""
        if s.orbit is None:
            return
        s.set_speed = min(s.orbit.speed, self.sublight_cap(s))
        s.orbit = None
        if text:
            self.send(s.id, P.Msg(Channel.SYSTEM, text))

    def _step_orbit(self, s: Ship, pitch: float, yaw: float, roll: float) -> None:
        """Coast around the planet (no thrust: an orbit is free); the pilot
        can still turn the ship to look and aim."""
        o = s.orbit
        s.fall = V.ZERO
        rate = math.radians(self._turn_rate(s)) * self.dt
        if pitch:
            s.frame.pitch(pitch * rate)
        if yaw:
            s.frame.yaw(yaw * rate)
        if roll:
            s.frame.roll(roll * rate * ROLL_FACTOR)
        out = V.sub(s.pos, o.centre)
        a = o.speed / o.radius * self.dt                    # radians this tick
        out = V.add(V.mul(out, math.cos(a)), V.mul(V.cross(o.axis, out), math.sin(a)))
        out = V.mul(V.norm(out), o.radius)               # no drift
        s.pos = V.add(o.centre, out)
        s.vel = V.mul(V.norm(V.cross(o.axis, out)), o.speed)

    def _engage_warp(self, s: Ship, quiet: bool = False) -> bool:
        def refuse(text: str) -> bool:
            if not quiet:
                self.send(s.id, P.Msg(Channel.SYSTEM, text))
            return False

        if s.docked is not None:
            return refuse("Warp unavailable: docked.")
        if s.hull.stats.warp <= 0:
            return refuse("No warp-capable engine.")
        if self.errands.holds(s):
            return refuse("A gravity trap holds you: destroy the raiders.")
        cap = self.warp_cap(s)
        if cap < WARP_MIN:
            return refuse("Warp drive offline or unpowered.")
        if self.ticks - s.last_fire < WARP_FIRE_LOCK:
            return refuse("Weapons hot: cannot warp yet.")
        edges = self.warp_edges(s)
        well = self.well_at(s.sx, s.sy, s.pos, edges)
        if well is not None:
            info = self.galaxy.sector(s.sx, s.sy)
            out = edges[well] - V.dist(s.pos, self.body_pos(info, well))
            return refuse(f"Gravity well: {body_name(info, well)} holds the warp field. "
                          f"Clear it first ({_km(out)} km out).")
        self._leave_orbit(s)
        s.fall = V.ZERO
        s.warp = True
        if not quiet:
            s.warp_set = WARP_MIN      # by hand: from the lowest, and [+] winds it up
        self.send(s.id, P.Event(EventKind.WARP_ENGAGED, int(round(self._warp_now(s) * 10)), 0))
        return True

    def _well_drop(self, s: Ship, was: V.Vec, cut: tuple[float, int], edge_r: float) -> None:
        """Out of warp at `edge_r` from body cut[1], as deep in its gravity
        well as the drive holds the bubble (warp_edges), slowed so it can stop well before the body (the pilot's throttle
        to zero; an autopilot carries on at sublight)."""
        t, i = cut
        info = self.galaxy.sector(s.sx, s.sy)
        # at the edge: just inside a well (so it stays out of warp there)
        edge = V.add(was, V.mul(V.sub(s.pos, was), t))
        c = self.body_pos(info, i)
        r = edge_r - 1.0
        s.pos = V.add(c, V.mul(V.norm(V.sub(edge, c)), r))
        down = r - info.bodies[i].radius
        safe = min(self.sublight_cap(s), SPEED_K * max(0.0, down) * WELL_EXIT)
        v = V.length(s.vel)
        if v > safe:
            s.vel = V.mul(s.vel, safe / v)
        self._drop_warp(s, WarpDrop.GRAVITY)
        if s.course is None:
            s.set_speed = 0.0
        if s.is_player:
            self.send(s.id, P.Msg(Channel.SYSTEM,
                                  f"Gravity well: out of warp near {body_name(info, i)}."))

    def _drop_warp(self, s: Ship, reason: int) -> None:
        """Out of warp: the bubble's speed goes with it. The ship keeps its
        heading at no more than its sublight rating (else, dropping out at
        11c, it would coast millions of km, through whatever lay ahead)."""
        if not s.warp:
            return
        s.warp, s.dropped = False, int(reason)
        s.set_speed = min(s.set_speed, self.sublight_cap(s))
        cap = self.sublight_rating(s)
        v = V.length(s.vel)
        if v > cap:
            s.vel = V.mul(s.vel, cap / v)
            s.fall = V.ZERO
        self.send(s.id, P.Event(EventKind.WARP_DROPPED, int(reason), 0))

    def _cycle_target(self, s: Ship) -> None:
        cands = sorted((d, o.id) for o in self.ships.values()
                       if o is not s and o.in_space and CL.sees(s, o)
                       and (d := self.dist(s, o)) <= TARGET_RANGE)
        no = {i for _, i in cands if self.fair.blocked(s.id, i)}
        if no and len(no) == len(cands):
            self.fair.rejects(s, self.ships[cands[0][1]])
        cands = [c for c in cands if c[1] not in no]
        if not cands:
            s.target = 0
            return
        ids = [i for _, i in cands]
        s.target = ids[(ids.index(s.target) + 1) % len(ids)] if s.target in ids else ids[0]

    # ---- several targets at once (ACTION 17; a sensor array's Targeting)
    @staticmethod
    def lock_max(s: Ship) -> int:
        """Ships s can keep locked at once: its best working sensor array's."""
        return max((m.tech.locks for m in s.hull.working(PartId.SENSOR)), default=1)

    def locks(self, s: Ship) -> list[Ship]:
        """The ships s has locked, its target first."""
        return [t for i in (s.target, *s.extra) if (t := self.ships.get(i)) is not None]

    def _toggle_multi(self, s: Ship) -> None:
        n = self.lock_max(s)
        if not s.multi and n < 2:
            self.send(s.id, P.Msg(Channel.SYSTEM, "One target at a time: upgrade a sensor array's Targeting."))
            return
        s.multi = not s.multi
        s.extra = []
        self.send(s.id, P.Msg(Channel.SYSTEM, f"Multi-target: up to {n} ships." if s.multi
                              else "Single target."))
        self._step_locks(s)

    def _in_sight(self, s: Ship, t: Ship | None) -> bool:
        return t is not None and t.in_space and self.near(s, t.sx, t.sy) and CL.sees(s, t)

    def _step_locks(self, s: Ship) -> None:
        """Multi-target: beside the target the pilot locked, the nearest
        enemies (ships hostile to them already, never a neutral one) are
        locked too. With the target gone the next one takes its place, and an
        engaged ship goes on to it. ATK Z80 turns to one ship only, so with
        more than one locked the mode is ATK eZ80 or DEFENSE."""
        if not s.multi:
            return
        had, s.extra = s.extra, []
        n = self.lock_max(s) - 1
        if n < 1 or s.docked is not None or s.warp or s.spar:
            return

        def fits(o: Ship | None) -> bool:
            return (o is not None and o is not s and o.id != s.target and self._in_sight(s, o)
                    and self.dist(s, o) <= TARGET_RANGE and self.disposition(s, o) == HOSTILE
                    and self._hostile_to(s, o) and not WK.linked(s, o))
        keep = [i for i in had if fits(self.ships.get(i))]
        if keep and not self._in_sight(s, self.ships.get(s.target)):
            was, s.target = s.target, keep.pop(0)
            t = self.ships[s.target]
            c = s.course
            if c is not None and c.follow and (c.ship == was or c.ship not in self.ships):
                c.ship, c.guard = t.id, -1
            self.send(s.id, P.Msg(Channel.SYSTEM, f"Next target: {t.name}."))
        if self._in_sight(s, self.ships.get(s.target)) and len(keep) < n:
            keep += [o.id for o in heapq.nsmallest(
                n - len(keep), (o for o in self.ships.values() if o.id not in keep and fits(o)),
                key=lambda o: (self.dist(s, o), o.id))]
        s.extra = keep[:n]
        if s.extra and s.combat_mode == ATK_Z80:
            s.combat_mode = ATK_EZ80
            self.send(s.id, P.Msg(Channel.SYSTEM, f"{1 + len(s.extra)} targets: mode ATK eZ80, you steer."))

    def _share(self, s: Ship, w: Weapon) -> int:
        """Several ships locked: the one w's next shot is for. It takes those it
        bears on in turn (each weapon starting with another); 0: none."""
        ids = [t.id for t in self.locks(s) if A.can_engage(self, s, w, t)]
        if not ids:
            return 0
        return ids[(ids.index(w.last) + 1 if w.last in ids else w.module_index) % len(ids)]

    def set_power(self, pid: int, system: int, level: int) -> None:
        s = self.ships.get(pid)
        if s is None or not 0 <= system < NSYS or system == System.LIFE \
                or not 0 <= level <= LEVEL_MAX:
            return
        s.levels[system] = level
        if system == System.ENGINES and not s.warp:
            s.set_speed = min(s.set_speed, self.sublight_cap(s))

    def set_course(self, pid: int, sx: int, sy: int, body: int) -> bool:
        s = self.ships.get(pid)
        if s is None or s.destroyed:
            return False
        if s.watch:
            self.send(pid, P.Msg(Channel.SYSTEM, DR.BUSY))
            return False
        if not self.galaxy.valid(sx, sy):
            self.send(pid, P.Msg(Channel.SYSTEM, "Course refused: no such sector."))
            return False
        info = self.galaxy.sector(sx, sy)
        if body != 0xFF and (sx, sy) != (s.sx, s.sy) and (sx, sy) not in self.players[pid].charted:
            self.send(pid, P.Msg(Channel.SYSTEM, "Course refused: that sector is not charted yet."))
            return False
        if body == 0xFF:
            star = next((b for b in info.bodies if b.kind in (BodyKind.STAR, BodyKind.BLACK_HOLE)
                         and b.pos == (0.0, 0.0, 0.0)), None)     # (not one adrift at its edge)
            pos = (0.0, 0.0, 0.0)
            stop = self.star_stop(star) if star else AP_STOP_POINT
            label = f"sector {sx},{sy}"
        elif body < len(info.bodies):
            b = info.bodies[body]
            pos = self.body_arrival(info, body)
            if b.kind == BodyKind.STATION:
                stop = b.radius + AP_STATION_STOP
            elif b.kind in (BodyKind.STAR, BodyKind.BLACK_HOLE):
                stop = self.star_stop(b)
            elif b.kind == BodyKind.NEBULA:
                stop = b.radius
            else:
                stop = AP_STOP_POINT
            label = body_name(info, body)
        elif (stn := self.station_at(info, body)) is not None and stn.ship in self.ships:
            o = self.ships[stn.ship]
            self._leave_orbit(s)
            s.course = Course(o.sx, o.sy, body, o.pos, SN.STATION_RADIUS + AP_STATION_STOP,
                              ship=o.id)
            s.docked, s.berth = None, 0
            self.send(pid, P.Msg(Channel.SYSTEM, f"Course set: {stn.name}."))
            return True
        else:
            self.send(pid, P.Msg(Channel.SYSTEM, "Course refused: no such body."))
            return False
        self._leave_orbit(s)
        s.course = Course(sx, sy, body, pos, stop)
        s.docked, s.berth = None, 0
        self.send(pid, P.Msg(Channel.SYSTEM, f"Course set: {label}."))
        if GA.short_for(self, s, sx, sy, pos):
            self.send(pid, P.Msg(Channel.ALERT, "Not enough gas for the whole trip."))
        return True

    def seek(self, s: Ship, t: Ship, stop: float) -> None:
        """The autopilot to a ship, wherever it is and whether s has it on its
        sensors or not (a pilot who agreed to be found: spar.py)."""
        self._leave_orbit(s)
        s.docked, s.berth = None, 0
        s.course = Course(t.sx, t.sy, 0xFF, t.pos, stop, ship=t.id, seek=True)

    def set_target(self, pid: int, target: int, intercept: bool = False,
                   follow: bool = False) -> bool:
        """Lock a ship on sensors (0 clears the lock); with intercept, also
        set the autopilot to close with it; with follow (sensors above half
        strength), the autopilot keeps after it until told otherwise."""
        s = self.ships.get(pid)
        if s is None or s.destroyed:
            return False
        if not follow and s.course is not None and s.course.follow:
            self._cancel_course(s)               # any other TARGET ends follow mode
        if target == 0:
            s.target, s.extra = 0, []
            return True
        t = self.ships.get(target)
        reach = max(self.detect_range(s), SNV.FRAG_DETECT_RANGE) if (t is not None and t.fragment) else self.detect_range(s)
        if (t is None or t is s or not t.in_space or not self.near(s, t.sx, t.sy)
                or not CL.sees(s, t) or self.dist(s, t) > reach):
            self.send(pid, P.Msg(Channel.SYSTEM, "Lock failed: no such contact."))
            return False
        if self.fair.rejects(s, t):
            return False
        s.target = t.id
        if not (intercept or follow):
            return True
        if WK.linked(s, t):                      # no turning on what rides one's own wake
            self.send(pid, P.Msg(Channel.SYSTEM, f"{t.name} locked. It is right behind you."))
            return True
        what = "Engage" if follow else "Intercept"
        if s.docked is not None:
            self.send(pid, P.Msg(Channel.SYSTEM, f"{what} refused: docked. Undock first."))
            return False
        if follow and s.eff(System.SENSORS) <= FOLLOW_SENSORS:
            self.send(pid, P.Msg(Channel.SYSTEM, "Engage refused: sensors below 50 %."))
            return False
        self._leave_orbit(s)
        if follow:
            if s.warp:
                self._drop_warp(s, WarpDrop.AUTOPILOT)
            s.course = Course(t.sx, t.sy, 0xFF, t.pos, self.follow_dist(s), ship=t.id, follow=True)
            s.ap_warp = None
            s.weapon_none = False
            self.send(pid, P.Msg(Channel.SYSTEM,
                                 f"Engaged {t.name}: {COMBAT_MODES[s.combat_mode]}."))
            return True
        s.course = Course(t.sx, t.sy, 0xFF, t.pos, INTERCEPT_STOP, ship=t.id)
        self.send(pid, P.Msg(Channel.SYSTEM, f"Intercept course: {t.name}."))
        return True

    def request_scan(self, pid: int) -> bool:
        s = self.ships.get(pid)
        if s is None or s.scan_cd > 0:
            return False
        s.scan_cd = SCAN_COOLDOWN
        r = 1 + (1 if s.eff(System.SENSORS) >= 0.5 else 0) \
            + (1 if s.hull.working(PartId.SENSOR) else 0)
        entries = []
        counts = self.vex_counts()
        for sx, sy in SE.on_scan(self, self.players[pid], s, r):
            info = self.galaxy.sector(sx, sy)
            vex = counts.get((sx, sy), 0) + self.unspawned_vex(sx, sy) \
                if (sx, sy) in self.active else sum(min(1, g.count) for g in info.garrisons)
            if info.env == VOID:
                vex = P.SCAN_ERR
            entries.append(P.ScanEntry(sx, sy, min(255, vex), info.count(BodyKind.STATION),
                                       info.count(BodyKind.STAR)))
        self.send(pid, P.LongScan(entries))
        return True

    # ------------------------------------------------------------ queries
    def vex_counts(self) -> dict[tuple[int, int], int]:
        out: dict[tuple[int, int], int] = {}
        for s in self.ships.values():
            if s.kind == HOSTILE and not s.training and not s.cloaked and not s.ally:
                out[(s.sx, s.sy)] = out.get((s.sx, s.sy), 0) + 1
        return out

    def occupied_sectors(self) -> set[tuple[int, int]]:
        return {(s.sx, s.sy) for pid in self.players
                if (s := self.ships.get(pid)) is not None}

    def near_occupied(self) -> set[tuple[int, int]]:
        out = set()
        for sx, sy in self.occupied_sectors():
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    out.add((sx + dx, sy + dy))
        return out

    # ---- engine / power helpers
    def sublight_rating(self, s: Ship) -> float:
        """Best working engine's sublight speed (halved if damaged), m/s."""
        best = 0.0
        for pid in _SUBLIGHT_DRIVES:
            for m in s.hull.working(pid):
                best = max(best, m.tech.sublight * C * m.efficiency)
        return best * s.hull.frame.swift

    def sublight_cap(self, s: Ship) -> float:
        return self.sublight_rating(s) * s.levels[System.ENGINES] / LEVEL_MAX

    def warp_rating(self, s: Ship) -> float:
        """Max warp from the working warp engines (each x its health),
        stacked like the design's (tech.ship_warp)."""
        return min(WARP_TOP, ship_warp((m.tech.warp * m.efficiency, m.tech) for pid in _WARP_DRIVES
                                       for m in s.hull.working(pid)) * s.hull.frame.swift)

    def warp_cap(self, s: Ship) -> float:
        """Highest warp factor allowed now (engine health x engine level)."""
        w = self.warp_rating(s) * s.levels[System.ENGINES] / LEVEL_MAX
        return math.floor(w * 10 + 1e-9) / 10

    def sustainable_warp(self, s: Ship) -> float:
        """Highest warp factor the generators carry alongside the rest of
        the load (last tick's), so the autopilot never runs the ship into a
        power failure. 0 if not even warp 1."""
        drive = self._drive_draw(s)          # (as _step_power asks for it)
        if drive <= 0:
            return 0.0
        other = sum(s.req) - s.req[System.ENGINES] if s.req else 0.0
        spare = s.gen - other
        if spare <= 0:
            return 0.0
        top = max(WARP_MIN, self.warp_rating(s))
        k = spare * 2.0 ** top / (drive * WARP_DRAW_FACTOR)
        n = math.log2(k) if k > 0 else 0.0
        return math.floor(n * 10 + 1e-9) / 10 if n >= WARP_MIN else 0.0

    def sustainable_sublight(self, s: Ship) -> float:
        """Fastest sublight cruise (m/s) the generators carry alongside the
        rest of the load: the autopilot holds to it, so a long run inside a
        gravity well never ends in a power failure."""
        rating = self.sublight_rating(s)
        drive = self._drive_draw(s)
        if drive <= 0 or rating <= 0:
            return rating
        other = sum(s.req) - s.req[System.ENGINES] if s.req else 0.0
        frac = ((s.gen - other) / drive - ENGINE_IDLE) / (1.0 - ENGINE_IDLE)
        return rating * max(0.05, min(1.0, frac))

    def _warp_now(self, s: Ship) -> float:
        n = s.ap_warp if (s.course is not None and s.ap_warp is not None) else s.warp_set
        return max(WARP_MIN, min(n, self.warp_cap(s)))

    def _warp_effective(self, s: Ship) -> float:
        """Warp factor actually flown (brownout lowers it)."""
        return self._warp_now(s) * min(1.0, s.ratio)

    def _drive_draw(self, s: Ship) -> float:
        return s.hull.frame.thrift * sum(-PARTS[e].power * m.efficiency for e in ENGINES
                                         for m in s.hull.working(e))

    def _target_speed(self, s: Ship) -> float:
        """Speed the flight assist is steering for this tick (before brownout)."""
        if s.warp:
            return 2.0 ** self._warp_now(s) * C
        want = s.ap_speed if s.course is not None else s.set_speed
        return min(want, self.sublight_cap(s))

    def _step_power(self, s: Ship) -> None:
        h = s.hull
        if h.amplify():                           # an amplifier lost, or back
            self.rearm(s)
        st = h.stats
        gen = fusion = economy = full = 0.0
        dry = GA.dry(s)
        for pid in GENERATORS:
            for m in h.by_part.get(pid, ()):
                works = GEN_FLOOR + (1.0 - GEN_FLOOR) * m.health
                if isinstance(m.tech, Collector):              # what there is here to draw on
                    best = HV.output(self, s, m.tech)
                    out = max(m.tech.trickle, best * works)
                else:
                    best = m.tech.output
                    out = (m.tech.dry_output if dry else best) * works
                full += best
                if m.online and h.sections[m.section].heat < GENERATOR_SCRAM_HEAT:
                    gen += out
                    if m.tech.radiation:
                        fusion += out
                        economy += out * m.tech.yields
        charge = s.capacitor
        lv = [lvl / LEVEL_MAX for lvl in s.levels]
        req = [0.0] * NSYS
        # engines: in proportion to speed, plus idle while moving at all
        drive = self._drive_draw(s)
        if s.kind == STARBASE:
            req[System.ENGINES] = SN.HOLD_DRAW * len(h.working(PartId.FUSION_DRIVE))  # (holding it against a pull)
        elif s.warp:
            frac = WARP_DRAW_FACTOR * 2.0 ** self._warp_now(s) / 2.0 ** max(
                WARP_MIN, self.warp_rating(s))
            req[System.ENGINES] = drive * frac
        else:
            rating = self.sublight_rating(s)
            vt = self._target_speed(s)
            frac = 0.0 if vt <= 0 and s.speed < 1.0 else \
                ENGINE_IDLE + (1 - ENGINE_IDLE) * min(1.0, max(vt, 0.0) / rating if rating else 0)
            req[System.ENGINES] = drive * frac + self._gravity_escape_draw(s, vt, drive, rating)
        fmax = s.facet_max()
        most = SD.limits(s, fmax)
        emitters = [m for pid in SHIELDS for m in h.by_part.get(pid, ()) if m.online]
        # an emitter draws in full while its facet charges, else just holds it
        req[System.SHIELDS] = sum(m.tech.draw * (1.0 if s.facets.get(m.section, 0.0)
                                                 < most.get(m.section, 0.0) else SHIELD_HOLD)
                                  for m in emitters) * lv[System.SHIELDS]
        if s.cloaked:                             # its field, off the shields' share
            req[System.SHIELDS] += CL.draw(s)
        req[System.SENSORS] = (SENSOR_BASE_DRAW + SENSOR_ARRAY_DRAW * len(h.working(PartId.SENSOR))) \
            * lv[System.SENSORS]
        req[System.WEAPONS] = WEAPON_DRAW * sum(1 for w in s.weapons
                                                if h.modules[w.module_index].online) \
            * lv[System.WEAPONS]
        req[System.COOLING] = RADIATOR_DRAW * len(h.working(PartId.RADIATOR)) * lv[System.COOLING]
        req[System.RCS] = RCS_DRAW * len(h.working(PartId.RCS)) * lv[System.RCS]
        for m in h.amps:                          # each off the share of what it feeds
            if m.online:
                k = System.SHIELDS if m.tech.feeds == SHIELD_PARTS else System.WEAPONS
                req[k] -= PARTS[m.part].power * lv[k]
        if h.frame.thrift != 1.0:                 # (the engines' has it: _drive_draw)
            req = [r if k == System.ENGINES else r * h.frame.thrift for k, r in enumerate(req)]
        req[System.LIFE] = LIFE_DRAW if any(m.hp > 0 for m in h.by_part.get(PartId.BRIDGE, ())) \
            else 0.0
        demand = sum(req)
        cap_max = st.capacitor + 0.0
        avail = gen + s.capacitor / self.dt
        if s.blackout:
            # dead in the water: only life support runs; the generators
            # recharge the capacitor until it can carry the systems again
            ratio = 0.0
            s.capacitor = min(cap_max, s.capacitor + max(0.0, gen - req[System.LIFE]) * self.dt)
            if s.capacitor >= cap_max * BLACKOUT_RESTART:
                s.blackout = False
                if not s.inside:                          # (past a horizon it would bury that news)
                    self.send(s.id, P.Msg(Channel.SYSTEM, "Power restored."))
        elif demand <= gen:
            ratio = 1.0
            s.capacitor = min(cap_max, s.capacitor + (gen - demand) * self.dt)
        elif demand <= avail:
            ratio = 1.0
            s.capacitor = max(0.0, s.capacitor - (demand - gen) * self.dt)
        else:
            # out of power: everything goes dead until the capacitor is back
            # at BLACKOUT_RESTART
            ratio = 0.0
            s.capacitor = 0.0
            s.blackout = True
            s.facets = {}
            for w in s.weapons:
                w.salvo = 0
            if not s.inside:                              # (one line: the HUD says when it is back)
                self.send(s.id, P.Msg(Channel.ALERT, "Power failure: all systems down."))
        s.gen, s.gen_full, s.req, s.ratio = gen, full, req, ratio
        if s.gas is not None:
            # what the reactors really made: the load and the capacitor's
            # share; those that need no gas carry what they can of it
            served = req[System.LIFE] if s.blackout else demand
            made = min(gen, max(0.0, served + (s.capacitor - charge) / self.dt))
            made = max(0.0, made - (gen - fusion)) if fusion and not dry and s.docked is None else 0.0
            s.gas_use = made * fusion / economy if made else 0.0
            GA.burn(self, s, s.gas_use * self.dt, 1.0)
        # shields recharge after a quiet spell, each facet from its own emitters
        if s.shield_cd > 0:
            s.shield_cd = max(0, s.shield_cd - self.n)
        elif not s.blackout:
            k = s.eff(System.SHIELDS) * self.dt
            for m in emitters:
                sec = m.section
                if sec in fmax:
                    have = s.facets.get(sec, 0.0)
                    s.facets[sec] = max(have, min(most[sec], have + m.tech.recharge * s.ward * k))
        s.facets = {} if s.blackout else {sec: v for sec, v in SD.held(s, fmax).items() if sec in s.facets}

        s.reach_gain = self._reach_gain(s)
        RP.step(self, s)

    @staticmethod
    def _reach_gain(s: Ship) -> float:
        """How much further s's weapons reach for its sensor arrays, as far as
        they are whole and have power (at most AIM_MAX; a boss's add nothing: a
        pilot can back off from its guns). To the whole percent."""
        arrays = s.hull.working(PartId.SENSOR)
        if not arrays or s.boss is not None:
            return 1.0
        gain = sum(m.tech.aim * m.efficiency for m in arrays) * s.eff(System.SENSORS)
        return 1.0 + round(min(AIM_MAX, gain), 2)

    def shield_max(self, s: Ship) -> float:
        """The emitters' pools, each scaled by its module's condition."""
        return sum(s.facet_max().values())

    def sensor_range(self, s: Ship) -> float:
        arrays = sum(m.tech.range * m.efficiency for m in s.hull.working(PartId.SENSOR))
        return (SENSOR_BASE + arrays) * s.eff(System.SENSORS)

    def detect_range(self, s: Ship) -> float:
        """How far out other ships show on sensors (tactical)."""
        return max(TARGET_RANGE, self.sensor_range(s) * SHIP_DETECT)

    def standing(self, viewer: Ship, o: Ship) -> int:
        """How `o` shows on `viewer`'s sensors (CONTACTS). A pilot is a PLAYER; a
        FRIEND once the viewer has made them a member of a starbase of theirs; a
        FOE for GRUDGE after they attacked (a spar is no attack). Who flies with a
        pilot by treaty shows as that pilot does, and to that pilot as a FRIEND."""
        who = o.ally or (o.id if o.is_player else 0)
        if not who:
            return self.disposition(viewer, o)
        if who == viewer.id:
            return P.ContactKind.FRIEND
        st, them = self.players.get(viewer.id), self.players.get(who)
        if st is not None and self.ticks - max(st.attacked_by.get(o.id, -GRUDGE - 1),
                                               st.attacked_by.get(who, -GRUDGE - 1)) <= GRUDGE \
                or self.pvp and self.intel.resents(viewer.id, who):
            return P.ContactKind.FOE
        if st is not None and them is not None and self.book.has_member(st.name, them.name):
            return P.ContactKind.FRIEND
        return PLAYER

    def disposition(self, viewer: Ship, o: Ship) -> int:
        """Whose side `o` is on for `viewer`, as far as a fight goes: HOSTILE,
        NEUTRAL or PLAYER (what the pilot is shown: standing)."""
        if o.ally:
            st = self.players.get(viewer.id)
            return HOSTILE if st is not None and o.ally != viewer.id and self.ticks - max(
                st.attacked_by.get(o.id, -10_000), st.attacked_by.get(o.ally, -10_000)) <= FOE_MEMORY else PLAYER
        if o.kind == HOSTILE:
            return HOSTILE if viewer.id in o.hostile else NEUTRAL
        if o.kind == STARBASE:
            stn = self.station_ships.get(o.id)
            return HOSTILE if stn is not None and (stn.faction or SN.is_foe(self, stn, viewer.id)) \
                else STARBASE
        st = self.players.get(viewer.id)
        if viewer.spar == o.id:
            return HOSTILE
        if st is not None and self.ticks - st.attacked_by.get(o.id, -10_000) <= FOE_MEMORY:
            return HOSTILE
        if self.pvp and self.intel.resents(viewer.id, o.id):
            return HOSTILE
        return o.kind

    # ---- messages
    def sector_msg(self, pid: int) -> P.Sector:
        s = self.ships[pid]
        info = self.galaxy.sector(s.sx, s.sy)
        bodies = info.wire_bodies(self.where(s.sx, s.sy))
        if info.env == VOID:                 # the chart fails too
            bodies = [dataclasses.replace(b, name="ERR") if VD.garbled(self, s, -1 - i) else b
                      for i, b in enumerate(bodies)]
        # the finished player stations after the bodies (their chart index)
        for st in self.charted(s.sx, s.sy):
            o = self.ships.get(st.ship)
            if o is None or len(bodies) >= P.MAX_BODIES:
                continue
            bodies.append(P.Body(BodyKind.STATION, P.to_fix(o.pos[0] / LS), P.to_fix(o.pos[1] / LS),
                                 P.to_fix(o.pos[2] / LS), max(1, round(SN.STATION_RADIUS / 1000)),
                                 st.name[:P.BODY_NAME_MAX]))
        return P.Sector(info.sx, info.sy, info.seed16, bodies)

    def charted(self, sx: int, sy: int) -> list[SN.Station]:
        """The finished player stations of a sector that are in space, in
        chart order: chart index len(bodies) + k (as far as SECTOR has room)."""
        info = self.galaxy.sector(sx, sy)
        room = max(0, P.MAX_BODIES - len(info.bodies))
        return [st for st in self.book.charted(sx, sy) if st.ship in self.ships][:room]

    def station_at(self, info: SectorInfo, idx: int) -> SN.Station | None:
        """The player station at chart index idx (past the bodies), if any."""
        k = idx - len(info.bodies)
        chart = self.charted(info.sx, info.sy) if k >= 0 else []
        return chart[k] if 0 <= k < len(chart) else None

    def chart_changed(self, sx: int, sy: int) -> None:
        """A station was finished or lost: berths renumbered, and every
        pilot in the sector gets the new SECTOR."""
        info = self.galaxy.sector(sx, sy)
        index = {st.id: len(info.bodies) + k for k, st in enumerate(self.charted(sx, sy))}
        for s in self.ships.values():
            if s.berth and (s.sx, s.sy) == (sx, sy):
                if s.berth in index:
                    s.docked = index[s.berth]
                else:
                    s.berth, s.docked = 0, None
            if s.course is not None and s.course.ship and s.course.body != 0xFF:
                st = self.station_ships.get(s.course.ship)
                s.course.body = index.get(st.id, 0xFF) if st is not None else 0xFF
        for pid in self.players:
            s = self.ships.get(pid)
            if s is not None and (s.sx, s.sy) == (sx, sy) and not s.destroyed:
                self.send(pid, self.sector_msg(pid))

    def status_msg(self, pid: int) -> P.Status:
        s = self.ships[pid]
        o = self.ships.get(s.watch, s)           # whose hull, shields, weapons and power (drill.py)
        h = o.hull
        flags = StatusFlags.NONE
        if s.warp:
            flags |= StatusFlags.WARPING
        if s.docked is not None and not self.drills.watching(pid):
            flags |= StatusFlags.DOCKED
        if s.orbit is not None:
            flags |= StatusFlags.ORBIT
        if s.course is not None:
            flags |= StatusFlags.COURSE
        if s.third_person or s.watch:
            flags |= StatusFlags.THIRD_PERSON
        if any(sec.overheated for sec in h.sections) or self.ticks - o.lit_at <= 1:
            flags |= StatusFlags.OVERHEAT
        if o.ratio < 0.999:
            flags |= StatusFlags.BROWNOUT
        if s.destroyed:
            flags |= StatusFlags.DESTROYED
        sections = [P.SectionStatus(pct(x.structure, x.max_structure),
                                    pct(x.armor, x.max_armor),
                                    int(min(250, round(x.heat))))
                    for x in h.sections]
        weapons = []
        for w in o.weapons[:P.MAX_WEAPONS]:
            m = h.modules[w.module_index]
            if not m.alive:
                state = WeaponState.OFFLINE
            elif m.off:
                state = WeaponState.OFF
            elif m.scrambled > 0:
                state = WeaponState.SCRAMBLED
            elif h.sections[m.section].overheated:
                state = WeaponState.OVERHEATED
            elif m.efficiency < 1.0:
                state = WeaponState.DAMAGED
            else:
                state = WeaponState.OK
            cd_max = w.tech.cooldown
            if w.ammo is None:
                ammo, reserve = 255, 0xFFFF
            else:
                ammo, reserve = min(254, w.mag), min(0xFFFE, o.cargo.get(w.ammo, 0))
            weapons.append(P.WeaponStatus(w.part, m.section, int(state), ammo,
                                          pct(cd_max - min(cd_max, max(0.0, w.cooldown)),
                                              cd_max),
                                          reserve))
        tid, trange, thull = 0, 0, 0
        t = self.ships.get(s.target)
        if t is not None and t.in_space and CL.sees(s, t) and (d := self.dist(s, t)) < math.inf:
            tid, trange = t.id, u32(d)
            thull = P.HULL_ERR if VD.garbled(self, s, t.id) else int(round(t.hull.integrity * 100))
        st = self.players.get(pid)
        smax = h.stats.shields
        warp_shown = self._warp_now(s) if (s.warp or s.course is not None) else s.warp_set
        return P.Status(
            s.id, s.sx, s.sy, P.to_fix(s.pos[0] / LS), P.to_fix(s.pos[1] / LS),
            P.to_fix(s.pos[2] / LS), u8_angle(s.frame.fwd[0], s.frame.fwd[1]), int(flags),
            u32(s.speed), u32(s.set_speed), u32(self.sublight_cap(s)),
            min(255, int(round(warp_shown * 10))), min(255, int(round(self.warp_cap(s) * 10))),
            min(255, int(round(self._warp_effective(s) * 10))) if s.warp else 0,
            pct(o.capacitor, h.stats.capacitor), pct(o.shield, smax) if smax else 255,
            0 if s.destroyed else max(1, int(math.ceil(h.integrity * 100))),
            sections, min(s.weapon_sel, 0xFF) if weapons and not s.weapon_none and o is s else 0xFF, weapons,
            tid, trange, thull, u32(st.credits if st else 0),
            int((StatusFlags2.BLACKOUT if o.blackout else 0)
                | (StatusFlags2.SALVO if any(w.salvo > 0 for w in o.weapons) else 0)
                | (StatusFlags2.ENGAGED if s.course is not None and s.course.follow else 0)
                | (StatusFlags2.COLLIDE if s.collide else 0)
                | (StatusFlags2.CLOAKED if s.cloaked else StatusFlags2.CLOAK_WAIT if s.cloak_on else 0)
                | (s.combat_mode << P.MODE_SHIFT)),
            *self._grav_status(s), *self._patrol_status(st), self._shield_sections(o),
            GA.status(s), self.lock_max(s) if s.multi else 0,
            tuple(t.id for t in self.locks(s) if t.id != s.target and self._in_sight(s, t))[:P.MAX_EXTRA],
            int((P.Orders.SHIELDS_FACE if s.shield_face else 0)
                | (P.Orders.POINT_DEFENSE if s.point_defense else 0)
                | (P.Orders.CLAIMED if s.destroyed and s.claimed else 0)))

    @staticmethod
    def _shield_sections(s: Ship) -> tuple[int, ...]:
        """STATUS shield_sections: for each section, the charge (0..100 % of
        its emitters' pool undamaged) of the facet that takes a hit square on
        it, so one emitter's shows all round; 255 with no emitter fitted."""
        pools: dict[int, float] = {}
        for part in SHIELDS:
            for m in s.hull.by_part.get(part, ()):
                pools[m.section] = pools.get(m.section, 0.0) + m.tech.pool * s.ward
        if not pools:
            return (255,) * len(A.SECTION_AXES)
        fmax = s.facet_max()
        out = []
        for ax in A.SECTION_AXES:
            f = s.facet_for(ax, fmax)
            k = s.facets.get(f, 0.0) / pools[f] if f in pools else 0.0
            out.append(max(0, min(200, math.ceil(100.0 * k - 1e-6))))
        return tuple(out)

    @staticmethod
    def _patrol_status(st: PlayerState | None) -> tuple[int, int, int, int, int]:
        """STATUS (patrol_sx, patrol_sy, patrol_body, patrol_done,
        patrol_need): the pilot's patrol mission; body 0xFF without one."""
        m = st.mission if st else None
        if m is None:
            return 0, 0, 0xFF, 0, 0
        return m.sector[0], m.sector[1], m.body, min(255, m.progress), min(255, m.required)

    def _grav_status(self, s: Ship) -> tuple[int, int, int]:
        """STATUS (grav, grav_dir, grav_flat): the pull as a percentage of
        the drive's tolerance (0: none to show; 255: 255 % or more), its
        chart angle, and how much of it lies in the chart's plane (0..100)."""
        share = self.grav_share(s)
        if share <= 0:
            return 0, 0, 0
        gx, gy, gz = s.g
        gn = math.sqrt(gx * gx + gy * gy + gz * gz)
        return (max(1, min(255, int(round(share * 100)))) if share < math.inf else 255,
                u8_angle(gx, gy), int(round(100 * math.hypot(gx, gy) / gn)))

    def power_msg(self, pid: int) -> P.Power:
        s = self.ships[pid]
        st = s.hull.stats
        tenths = lambda v: max(0, min(0xFFFF, int(round(v * 10))))   # noqa: E731
        systems = [P.SystemPower(i, s.levels[i], tenths(s.req[i]),
                                 pct(s.ratio, 1.0) if s.req[i] > 0 else 100)
                   for i in range(NSYS)]
        return P.Power(tenths(s.gen), tenths(s.gen_full or st.gen), tenths(sum(s.req)),
                       tenths(s.capacitor), tenths(st.capacitor), systems, *GA.report(s))

    # ---------------------------------------------------------- rendering
    def shares_assets(self, st: PlayerState) -> bool:
        """May st's custom ship be shown to other players? Not on a stock-only
        server (recordings, promotion), nor after a takedown strike."""
        return not self.stock_only and (self.policy is None or self.policy.shareable(st.name))

    def _model_for(self, o: Ship, viewer: PlayerState | None
                   ) -> tuple[int | dict, D.FlatLook | None]:
        """(model, picture) to draw ship o with, for this viewer. A player's
        custom ship is seen by everyone in space with them (unless
        shares_assets says no; the owner always sees it). Everything else,
        Vex included, is the default art."""
        if viewer is None:
            return o.model, None
        owner = self.players.get(o.id) if o.is_player else None
        if owner is not None and (owner is viewer or self.shares_assets(owner)):
            if (m := owner.model(AssetTag.SHIP)) is not None:
                return VW.scaled(m, o.radius), None
            if (t := owner.texture(AssetTag.SHIP)) is not None:
                return o.model, t
        if (m := D.ship_model(o.model)) is not None:
            return VW.scaled(m, o.radius), None
        return o.model, None

    def view_msgs(self, pid: int, number: int | None = None) -> list[P.Message]:
        """The SPRITE chunks this VIEW needs, then the VIEW."""
        view = self.view_msg(pid, number)
        st = self.players.get(pid)
        return (st.sprites.take_messages() if st is not None else []) + [view]

    def manual_turn(self, s: Ship) -> float:
        """The rate (deg/s) the pilot's own steering turns the ship at now,
        or 0 when it is not theirs to steer (docked, orbit, autopilot,
        destroyed). Engaged, the steering stays theirs: held, it overrides
        the turn the combat mode makes."""
        if s.watch:                              # round the station (drill.py)
            return DR.WATCH_TURN
        if s.docked is not None or s.orbit is not None or s.destroyed \
                or (s.course is not None and not s.course.follow):
            return 0.0
        return self._turn_rate(s)

    def view_msg(self, pid: int, number: int | None = None) -> P.View:
        """The VIEW alone: the world as it is after this tick. With a
        player's sprite cache, any SPRITE chunks it needs are queued there
        (view_msgs sends both). `number`: the view number (the server
        counts the VIEWs it sends); by default the tick."""
        return self._view_msg(pid, self.ticks if number is None else number)

    def _bolt_seen(self, s: Ship, b: Bolt) -> tuple[V.Vec, V.Vec, tuple | None]:
        """(tail, head, own): where s sees a bolt's streak, relative to s. It
        is drawn on the line from its gun, where that is NOW, to the point it
        was aimed at: its shooter flies and turns on after the shot, and drawn
        where it truly left, a bolt seems to come from beside the ship. The
        two lines meet at the target, so hits show where they land.
        Half a tick on, so the first view has it leaving the muzzle.
        `own` (s's own bolts): (aim point, share of the way there at the tail,
        at the head), for how a turn moves it on screen (View.slide)."""
        def share(d: float) -> float:
            return min(1.0, d / b.reach) if b.reach > 0 else 1.0
        here = self.rel(s, b)
        far = b.travelled + b.spec.speed * TICK * 0.5
        if b.target and b.reach > 0:
            far = max(b.travelled, min(far, b.reach))
        near = max(0.0, far - b.spec.streak)
        start = V.sub(here, V.mul(b.dir, b.travelled))
        off = V.ZERO
        o = self.ships.get(b.owner)
        gun = o is not None and o.in_space and (not o.warp or b.wake) and self.near(s, o.sx, o.sy)
        if gun:
            off = V.sub(self.rel_to(s, o.sx, o.sy, self._muzzle(o, b.section)), start)

        def at(d: float) -> V.Vec:
            return V.add(V.add(start, V.mul(b.dir, d)), V.mul(off, 1.0 - share(d)))
        own = (V.add(start, V.mul(b.dir, max(b.reach, 1.0))), share(near), share(far)) \
            if gun and o is s else None
        return at(near), at(far), own

    def _streams(self, s: Ship) -> list[list[Bolt]]:
        """The bolts near s as they are drawn: shots of one mount in quick
        succession at one target are one stream (the first shot first). Only
        the picture is one: each shot still hits by itself, when it gets there."""
        guns: dict[tuple, list[Bolt]] = {}
        for b in self.bolts.values():
            if self.near(s, b.sx, b.sy):
                guns.setdefault((b.owner, b.section, b.spec.style, b.target, b.wake), []).append(b)
        out = []
        for shots in guns.values():
            shots.sort(key=lambda b: -b.travelled)
            run = [shots[0]]
            for b in shots[1:]:
                if run[-1].travelled - b.travelled <= STREAM_S * b.spec.speed \
                        and V.dot(run[0].dir, b.dir) >= STREAM_COS:
                    run.append(b)
                else:
                    out.append(run)
                    run = [b]
            out.append(run)
        return out

    def _stream_seen(self, s: Ship, run: list[Bolt]) -> tuple[V.Vec, V.Vec, tuple | None]:
        """_bolt_seen of a stream: from the last shot's tail to the first one's head."""
        tail, head, own = self._bolt_seen(s, run[0])
        if len(run) > 1:
            tail, _, last = self._bolt_seen(s, run[-1])
            own = (own[0], last[1], own[2]) if own is not None and last is not None else None
        return tail, head, own

    def _view_msg(self, pid: int, number: int) -> P.View:
        s = self.ships[pid]
        viewer = self.players.get(pid)
        if viewer is not None:
            viewer.sprites.begin_view()
            dl = VW.DrawList(viewer.sprites, viewer.palette)
        else:
            dl = VW.DrawList()
        if s.claimed and s.destroyed_ticks and not s.watch:
            return self._claimed_view(s, number)
        third = s.third_person or s.watch != 0
        cam = VW.Camera.for_ship(V.ZERO, s.frame, third, s.radius) if not s.watch else \
            VW.Camera.behind(s.frame, DR.WATCH_BACK, DR.WATCH_UP, V.mul(s.frame.up, DR.WATCH_AIM))
        flags = VW.VIEW_THIRD if third else 0
        if s.warp:
            flags |= VW.VIEW_WARP
        hole = self._hole_view(s)
        light = GL.glow(self, s, cam, hole=hole)
        if light is not None:
            flags |= P.VIEW_GLOW
            dl.reserve(*HALO_ROOM)

        hull_lamp, dl.lamp = GL.lamps(self, s, cam, dl.sprites, self.manual_turn(s) > 0.0)

        # 1. aim point and target marker always make it in
        if not s.watch:
            VW.crosshair(dl, cam, V.ZERO, s.frame, s.third_person,
                         Color.RED if self.firing_solution(s) else Color.GREEN)
        t = self.ships.get(s.target)
        if t is not None and t.in_space and self.near(s, t.sx, t.sy) and CL.sees(s, t):
            rt = self.rel(s, t)
            with dl.sliding(cam.slide(rt)):
                if VW.bracket_or_arrow(dl, cam, rt, t.radius,
                                       Color.RED if t.kind == HOSTILE and not t.ally else Color.GREEN,
                                       SHIP_MIN_PX if V.length(rt) <= SHIP_GROW_RANGE else 0.0):
                    flags |= VW.VIEW_TARGET_ON_SCREEN
        for o in self.locks(s):                          # the others, with several locked
            if o.id != s.target and self._in_sight(s, o):
                ro = self.rel(s, o)
                with dl.sliding(cam.slide(ro)):
                    VW.bracket_or_arrow(dl, cam, ro, o.radius, Color.ORANGE,
                                        SHIP_MIN_PX if V.length(ro) <= SHIP_GROW_RANGE else 0.0)
        for color, r, size in self.guide.marks(s):       # where the missions lead
            with dl.sliding(cam.slide(r)):
                VW.mission_mark(dl, cam, r, size, color)
        # 2. weapons fire goes here, on top of everything: rendered last
        # (step 6) so ship and station meshes get the sprite budget first
        fire_at = len(dl.prims)
        # suns, planets and nebulae are one or two primitives each: hold room
        # for them so detailed ship/station models cannot crowd them out
        bodies = []
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                sx, sy = s.sx + dx, s.sy + dy
                if not self.galaxy.valid(sx, sy):
                    continue
                info = self.galaxy.sector(sx, sy)
                where = self.where(sx, sy)
                for i, b in enumerate(info.bodies):
                    if (dx or dy) and b.kind not in (BodyKind.STAR, BodyKind.NEBULA,
                                                     BodyKind.BLACK_HOLE):
                        continue             # only big things show across sectors
                    r, shift = self.rel_to(s, sx, sy, where[i]), 0.0
                    near = V.length(r) - b.radius
                    if hole is not None and hole.at != (sx, sy, i):
                        r, shift = hole.bend(r)
                    elif hole is not None and hole.fills:
                        near = -math.inf         # over all that is behind it
                    bodies.append((near, info, i, b, r, shift))
        bodies.sort(key=lambda x: x[0])
        nround = min(MAX_RESERVED_BODIES, sum(1 for x in bodies if x[3].kind in ROUND_BODIES))
        dl.reserve(BODY_RESERVE[0] * nround, BODY_RESERVE[1] * nround)
        gpu = R._gpu_ctx() if viewer is not None else None
        if gpu is not None and gpu.batching:
            dl.meshes = R.MeshBatch(gpu, dl.palette)
        # 3. own ship in third person
        h = s.hull
        if s.third_person and not s.destroyed and not s.watch:
            model, tex = self._model_for(s, viewer)
            others_lamp, dl.lamp = dl.lamp, hull_lamp
            with dl.sliding(0.0):                # it stays put as the ship turns
                VW.draw_model(dl, cam, model, V.ZERO, s.frame, Color.CYAN,
                              [sec.heat for sec in h.sections],
                              [sec.structure for sec in h.sections],
                              thrust=self._target_speed(s) > 1.0, tick=self.anim, min_px=0.0,
                              texture=tex, obj=("ship", s.id))
            dl.lamp = others_lamp
        dl.flush_meshes()
        # 4. other ships, nearest first
        others = []
        for o in self._visible_candidates(s, DRAW_SHIP_RANGE):
            if o is s or o.cloaked or not o.in_space or not self.near(s, o.sx, o.sy):
                continue
            r = self.rel(s, o)
            d = V.length(r)
            if d <= DRAW_SHIP_RANGE:
                others.append((d, o.id, o, r))
        others.sort(key=lambda x: (x[0], x[1]))
        for d, _, o, r in others:
            if o.fragment:
                c = cam.to_cam(r)
                p = VW.project(c)
                if p is not None:
                    px = max(3.0, VW.FOCAL * o.radius / max(1.0, c[2]))
                    with dl.sliding(cam.slide(r)):
                        if dl.sprites is not None:
                            dl.sphere(D.rock(o.fragment % D.ROCK_VARIANTS), p[0], p[1], px, cam, None,
                                      obj=("frag", o.id), fallback=Color.BROWN)
                        else:
                            dl.disc(p[0], p[1], px, Color.BROWN)
                            dl.disc(p[0], p[1], px, Color.ORANGE, ring=True)
                continue
            if o.kind == STARBASE:           # stock art, like the Waypoints
                with dl.sliding(cam.slide(r)):
                    VW.draw_station(dl, cam, r, o.radius, self.anim,
                                    model=D.station() if viewer is not None else None)
                continue
            oh = o.hull
            model, tex = self._model_for(o, viewer)
            with dl.sliding(cam.slide(r)):
                VW.draw_model(dl, cam, model, r, o.frame,
                              Color.RED if o.kind == HOSTILE and not o.ally else Color.GREEN,
                              [x.heat for x in oh.sections], [x.structure for x in oh.sections],
                              thrust=self._target_speed(o) > 1.0, tick=self.anim, texture=tex,
                              obj=("ship", o.id),
                              grow_to=SHIP_MIN_PX if d <= SHIP_GROW_RANGE else 0.0)
        dl.flush_meshes()
        dl.meshes = None
        # 5. static bodies of this sector and its neighbours, nearest first;
        # each sun/planet/nebula gets back the room held for it above
        for _, info, i, b, r, shift in bodies:
            if b.kind in ROUND_BODIES and nround > 0:
                nround -= 1                      # (no more than was held, or the halo loses its room)
                dl.release(*BODY_RESERVE)
            self._draw_body(dl, cam, s, viewer, info, i, b, r, light is not None, hole, shift)
        # 6. weapons fire: explosions, bolts, rockets, layered above the ships but
        # rendered last, so ships, stations and planets get the sprite budget first
        with dl.inserting_at(fire_at):
            for e in self.effects:
                if e.on == s.id and not s.third_person:
                    continue                  # hits on your own hull: the HUD reports them
                if self.near(s, e.sx, e.sy):
                    re = self.rel(s, e)
                    with dl.sliding(0.0 if e.on == s.id else cam.slide(re)):
                        VW.draw_explosion(dl, cam, re, e.kind, e.size,
                                          FX.frame_at(e.kind, e.age), e.shield,
                                          e.id, EFFECT_MAX_PX)
            for run in self._streams(s):
                b = run[0]
                tail, head, own = self._stream_seen(s, run)
                VW.draw_bolt(dl, cam, tail, head, b.team, obj=("bolt", b.id),
                             style=b.spec.style, own=own, stream=len(run) > 1)
            for rk in self.rockets.values():
                if not self.near(s, rk.sx, rk.sy):
                    continue
                rr = self.rel(s, rk)
                if V.length(rr) > DRAW_SHIP_RANGE:
                    continue
                trail = [self.rel_to(s, tx, ty, tp) for tx, ty, tp in rk.trail]
                VW.draw_rocket(dl, cam, rr, trail, rk.fuel > 0, rk.id, style=rk.spec.style)
        # 7. motion cue + background
        if s.speed < DUST_MAX_SPEED:
            VW.draw_dust(dl, cam, s.pos)
        self.starfield.draw(dl, cam, None if light is None else lambda x, y: GL.light_at(light, x, y),
                            hole=hole)
        if light is not None:                    # under all of it
            dl.release(*HALO_ROOM)
            GL.halo(dl, light)
        turn = min(255, int(round(self.manual_turn(s))))
        # the INPUT this view reflects, and how long its controls had turned
        # the ship by this tick: the client pans by what it turned beyond that
        age = int(round(s.held * 1000.0))
        return P.View(number & 0xFFFF, flags, dl.prims, turn, s.seq & 0xFF,
                      max(0, min(0xFFFF, age)), P.slide_runs(dl.slides) if turn else [], GL.wire(light))

    def _hole_view(self, s: Ship) -> VW.HoleView | None:
        """The black hole near by that bends most of the sky, if one does."""
        best = None
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                sx, sy = s.sx + dx, s.sy + dy
                if not self.galaxy.valid(sx, sy):
                    continue
                info = self.galaxy.sector(sx, sy)
                if not info.holes:
                    continue
                where = self.where(sx, sy)
                for i in info.holes:
                    b = info.bodies[i]
                    rel = self.rel_to(s, sx, sy, where[i])
                    d = V.length(rel)
                    r_disc = PH.disc_radius(b.radius)
                    r_vis = max(b.radius, r_disc * D.HOLE_SHADOW)
                    if d >= 3.5 * r_disc:
                        continue
                    score = r_vis / max(d, 1.0)
                    if best is None or score > best[0]:
                        best = (score, rel, d, b.radius, r_vis, (sx, sy, i))
        if best is None:
            return None
        _, rel, d, r_s, r_vis, at = best
        return VW.HoleView(V.norm(rel, (1.0, 0.0, 0.0)), BH.shown_half_angle(d, r_s, r_vis),
                           BH.river(d / r_s), d, at)

    def _claimed_view(self, s: Ship, number: int) -> P.View:
        """What a pilot sees whom the centre of a black hole has: red, then nothing."""
        t = (CLAIM_TICKS - s.destroyed_ticks) / CLAIM_TICKS
        k = max(0.0, min(1.0, t / 0.12) if t < 0.2 else 1.0 - (t - 0.2) / 0.4)
        rgb = tuple(int(dark + (red - dark) * k) for dark, red in zip(GL.DARK if k else (0, 0, 0), CLAIM_RGB))
        return P.View(number & 0xFFFF, P.VIEW_GLOW, [], 0, s.seq & 0xFF,
                      max(0, min(0xFFFF, int(round(s.held * 1000.0)))), [], P.Glow(0, 0, 0, 0, rgb, rgb))

    def _draw_body(self, dl: VW.DrawList, cam: VW.Camera, s: Ship, viewer: PlayerState | None,
                   info: SectorInfo, i: int, b: SBody, r: V.Vec, lit: bool = False,
                   hole: VW.HoleView | None = None, shift: float = 0.0) -> None:
        """`hole`: what bends the light here; `shift`: what it does to this body's (HoleView.bend)."""
        seed = GL.body_seed(info, i)
        obj = ("body", info.sx, info.sy, i)
        # scenery is always the stock art: players customise only their ship
        if b.kind == BodyKind.STATION:
            with dl.sliding(cam.slide(r)):
                VW.draw_station(dl, cam, r, b.radius, self.anim,
                                model=D.station() if viewer is not None else None)
            return
        if b.kind == BodyKind.ASTEROIDS:
            d = V.length(r)
            if d < b.radius + VW.ROCK_RANGE:
                VW.draw_rocks(dl, cam, s.pos, info.seed16 + i)
            for off in _field_scatter(info.seed16 * 31 + i, b.radius):
                pp = VW.project(cam.to_cam(V.add(r, off)))
                if pp:
                    dl.dot(pp[0], pp[1], Color.GREY, 1)
            return
        if b.kind == BodyKind.BLACK_HOLE and hole is not None and hole.fills and dl.sprites is not None \
                and hole.at == (info.sx, info.sy, i):
            dl.hole_sky(D.hole_kind(b.look), cam, hole, obj)
            return
        c = cam.to_cam(r)
        p = VW.project(c)
        if p is None:
            return
        rad = VW.FOCAL * b.radius / c[2]
        if b.kind == BodyKind.STAR:
            kind, here = D.star_kind(b.look), (info.sx, info.sy) == (s.sx, s.sy)
            if dl.sprites is not None and rad >= 1.5:
                dl.sphere(D.reddened((D.bare_star if lit and here else D.star)(seed, b.look), shift), p[0], p[1], max(3.0, rad), cam, None,
                          obj=obj, fallback=kind.core)
            elif here:
                red = Color.DKRED if shift < -0.6 else Color.RED if shift < -0.3 else None
                dl.disc(p[0], p[1], max(3.0, rad), red or kind.core)
                dl.disc(p[0], p[1], max(5.0, rad * 1.25), red or kind.ring, ring=True)
            else:                                # another sector's: a bright star, no sun
                dl.disc(p[0], p[1], 1, kind.core)
        elif b.kind == BodyKind.PLANET:
            col = (Color.BLUE, Color.DKGREEN, Color.BROWN)[i % 3]
            if dl.sprites is not None and rad >= 2.0:
                sun = info.suns[i] if info.suns[i] >= 0 else None
                where = self.where(info.sx, info.sy)
                light = V.norm(V.sub(where[sun], where[i])) if sun is not None else None
                dl.sphere(D.reddened(D.planet(seed, b.look, info.bodies[sun].look if sun is not None else ""), shift), p[0], p[1], rad, cam, light, obj=obj, fallback=col)
            else:
                dl.disc(p[0], p[1], max(2.0, rad), col)
                dl.disc(p[0], p[1], max(3.0, rad + 1), Color.LTBLUE, ring=True)
        elif b.kind == BodyKind.NEBULA:
            look = D.reddened(D.nebula(seed), shift) if dl.sprites is not None else None
            if look is not None:
                dl.texture(look, p[0], p[1], max(4.0, rad), obj=obj, fallback=Color.DKPURPLE)
            else:
                dl.disc(p[0], p[1], max(4.0, rad), Color.DKPURPLE, ring=True)
        elif b.kind == BodyKind.BLACK_HOLE:
            # its shadow and what falls into it, bent round it by its pull
            drawn = PH.disc_radius(b.radius) * D.HOLE_SHADOW
            kind = D.hole_kind(b.look)
            disc = VW.FOCAL * math.tan(BH.shown_half_angle(V.length(r), b.radius, max(b.radius, drawn))) / D.HOLE_SHADOW
            if disc < 3.0:
                if kind.gas:                     # (bare and this far off: nothing to see)
                    dl.disc(p[0], p[1], 1, kind.core)
            else:
                dl.blackhole(kind, p[0], p[1], disc, cam, V.norm(r), obj=obj)

    def begin_output(self) -> None:
        """Share a position snapshot across contacts or views of a settled tick."""
        self._output_batch = len(self.ships) >= MIN_ENTITIES
        self._output_index = None

    def end_output(self) -> None:
        self._output_batch = False
        self._output_index = None

    def _visible_candidates(self, s: Ship, reach: float):
        if not self._output_batch:
            return self.ships.values()
        if self._output_index is None:
            self._output_index = SpatialIndex(self.ships.values())
        return self._output_index.query(s, reach)

    def contacts_msg(self, pid: int) -> P.Contacts:
        s = self.ships[pid]
        cands = []
        rng = self.sensor_range(s)
        ships = self.detect_range(s)

        if not s.destroyed:
            for o in self._visible_candidates(s, max(ships, TARGET_RANGE, SNV.FRAG_DETECT_RANGE)):
                if o is s or not o.in_space or not self.near(s, o.sx, o.sy) or not CL.sees(s, o):
                    continue
                rel = self.rel(s, o)
                d = V.length(rel)
                lim = max(ships, SNV.FRAG_DETECT_RANGE) if o.fragment else ships
                if d <= lim or o.id == s.target and d <= TARGET_RANGE:
                    cands.append((d, o.id, None, rel, o))
            for r in self.rockets.values():
                if not self.near(s, r.sx, r.sy):
                    continue
                rel = self.rel(s, r)
                d = V.length(rel)
                if d <= min(rng, RADAR_RANGE):
                    cands.append((d, r.id, ContactKind.ROCKET, rel, None))
            info = self.galaxy.sector(s.sx, s.sy)
            for k, b in info.stations():
                rel = self.rel_to(s, s.sx, s.sy, self.body_pos(info, k))
                cands.append((-1.0, 0, ContactKind.STATION, rel, None))

        # Stable selection keeps stations first and equal ranges in encounter order.
        contacts = []
        for d, cid, kind, rel, ship in heapq.nsmallest(P.MAX_CONTACTS, cands, key=lambda c: c[0]):
            hull = 100 if kind == ContactKind.STATION else 0
            if ship is not None:
                kind = self.standing(s, ship)
                hull = P.HULL_ERR if VD.garbled(self, s, cid) else \
                    int(round(ship.hull.integrity * 100))
            elif kind == ContactKind.STATION:
                d = V.length(rel)
            rx, ry, rz = VW.radar(rel, s.frame, RADAR_RANGE)
            contacts.append(P.Contact(cid, kind, rx, ry, rz, u32(d), u8_angle(rel[0], rel[1]), hull))
        return P.Contacts(contacts)

    # --------------------------------------------------------------- step
    def step(self) -> None:
        self._acc += CK.TICK_RATE / self.rate
        self.n = max(1, int(self._acc + 1e-9))
        self._acc -= self.n
        self.dt = self.n * TICK
        self.ticks += self.n
        self._drag()                 # everything moves on with the planet it is near
        self._boss_wakes()
        self.singulars.pull()
        if self.every(SECTOR_REFRESH):
            for pid, st in self.players.items():
                s = self.ships.get(pid)
                if s is not None and not s.destroyed and (
                        (info := self.galaxy.sector(s.sx, s.sy)).frames or info.env):
                    self.send(pid, self.sector_msg(pid))
        for e in self.effects:
            e.age += self.n
            e.pos = V.add(e.pos, V.mul(e.vel, self.dt))
        self.effects = [e for e in self.effects if e.age < FX.life_ticks(e.kind)]
        self._step_bolts()           # before the ships: a new bolt shows at its muzzle first
        self.drills.step()
        near = self.near_occupied()
        if self.every(VEX_WAKE_TICKS):
            self._wake_vex()
        pilots = None
        for s in list(self.ships.values()):
            if s.id not in self.ships:
                continue
            if s.is_player:
                self._step_player(s)
                pilots = None  # player positions may have changed
            elif s.wake:
                pass                         # its pilot's step moved it (wake.py)
            elif s.kind == STARBASE:
                SN.step(self, s)
                if s.rewinds:
                    TM.step_base(self, s)
            elif s.errand:
                self.errands.fly(s)
            elif s.drill:
                self.drills.fly(s)
            elif s.fragment:
                self.novae.fly(s)
                continue
            elif s.raid or s.craft:
                self.endgame.fly(s)          # whether a pilot is there or not
            elif s.ally:
                self.treaties.fly(s)
            elif s.parley:
                self.treaties.hold(s)
            elif (s.awake or s.training) and (s.sx, s.sy) in near:
                if s.training or s.practice or len(self.players) < MIN_INDEXED_PILOTS:
                    self._step_vex(s)
                else:
                    # Ordinary Vex share the same safe-zone exclusions until
                    # the next pilot moves. Practice and training ignore them.
                    if pilots is None:
                        pilots = SpatialIndex(p for pid in self.players
                                              if (p := self.ships.get(pid)) is not None
                                              and p.in_space and not p.warp and not self.in_safe_zone(p))
                    self._step_vex(s, pilots)
            else:
                continue
            if s.id in self.ships and not s.destroyed and s.docked is None \
                    and s.kind != STARBASE and not s.ally and not s.drill:
                self._hazards(s)             # starlight, tides, rocks
            if s.id in self.ships and not s.destroyed:
                s.hull.step_charge(self.dt)
                rep = s.hull.step_heat(s.eff(System.COOLING), self.dt)
                if rep is not None:
                    if s.hull.dead and s.heat_src and self.ticks - s.heat_at <= ticks(5):
                        s.hull.cause = f"overheated near {s.heat_src}"
                    self._after_damage(s, rep, None)
        self._step_rockets()
        CL.step(self)
        if self.every(CK.TICK_RATE):
            self.treaties.step()             # (first: it keeps the others off those it talks with)
            self.voids.step()
            self.magnetars.step()
            self.pulsars.step()
            self.stellar.step()
            self.singulars.step()
            self.wakes.step()
            self.errands.step()
            self.spars.step()
            self.guide.step()
            self.intel.step()
            self.fair.step()
            self.endgame.step()
            self.novae.step()
            SN.tick(self)                    # stations finished, and where they are
        self._step_vex_respawn(near)
        self._step_training()
        self._step_incoming()
        for pid, st in list(self.players.items()):
            if st.practice is not None:
                self._step_practice(pid, st)
            if st.fight is not None and self.ticks - st.fight.last >= FIGHT_QUIET \
                    and not self.engaged(pid):
                self.end_fight(pid, "quiet")
            TR.tick_intrusion(self, pid)
        for pid, st in self.players.items():
            if pid in self.ships and st.mission is None:
                st.mission_retry -= self.n
                if st.mission_retry <= 0:
                    self.assign_mission(pid)

    # ---- flight model (shared by players and AI)
    def _mass_factor(self, s: Ship) -> float:
        """Design mass / loaded mass: cargo makes a ship slower to push and turn."""
        m = max(1, s.hull.stats.mass)
        kg = cargo_kg(s.cargo) + GA.in_tank(s)
        return m / (m + kg / 1000.0) if kg else 1.0

    def _accel(self, s: Ship) -> float:
        return s.hull.stats.accel * self._mass_factor(s)

    def _turn_rate(self, s: Ship) -> float:
        if s.blackout:
            return 0.0                       # dead in the water: no RCS, no gyros
        h = s.hull
        st = h.stats
        rcs_total = s.design.count(PartId.RCS)
        k = self._mass_factor(s)
        if rcs_total == 0:
            rate = 25.0 + (st.turn - 25.0) * k
        else:
            rate = 25.0 + (st.turn - 25.0) * k * h.capability(PartId.RCS) / rcs_total \
                * s.eff(System.RCS)
        return rate * TRAINING_TURN if s.training else rate

    def _turn_manual(self, s: Ship, dt: float) -> None:
        """Turn by the pilot's held controls for dt seconds (only while the
        steering is theirs: see manual_turn)."""
        rate = math.radians(self.manual_turn(s)) * dt     # dt < 0: turn back
        c = s.controls
        if rate == 0.0 or not c & (Controls.PITCH_UP | Controls.PITCH_DOWN | Controls.YAW_LEFT
                                   | Controls.YAW_RIGHT | Controls.ROLL_LEFT
                                   | Controls.ROLL_RIGHT):
            return
        pitch = (1 if c & Controls.PITCH_UP else 0) - (1 if c & Controls.PITCH_DOWN else 0)
        yaw = (1 if c & Controls.YAW_RIGHT else 0) - (1 if c & Controls.YAW_LEFT else 0)
        roll = (1 if c & Controls.ROLL_RIGHT else 0) - (1 if c & Controls.ROLL_LEFT else 0)
        if pitch:
            s.frame.pitch(pitch * rate)
        if yaw:
            s.frame.yaw(yaw * rate)
        if roll:
            s.frame.roll(roll * rate * ROLL_FACTOR)

    def _fly(self, s: Ship, pitch: float, yaw: float, roll: float,
             dt: float | None = None) -> None:
        """pitch/yaw/roll in -1..1 of the ship's current turn rate, for dt
        seconds of turning (default: the step; thrust is always a whole step)."""
        rate = math.radians(self._turn_rate(s)) * (self.dt if dt is None else dt)
        if pitch:
            s.frame.pitch(pitch * rate)
        if yaw:
            s.frame.yaw(yaw * rate)
        if roll:
            s.frame.roll(roll * rate * ROLL_FACTOR)
        self._thrust(s)

    def _thrust(self, s: Ship) -> None:
        h = s.hull
        st = h.stats
        drives = sum(s.design.count(e) for e in ENGINES)
        drive = sum(h.capability(e) for e in ENGINES) / drives if drives else 0.0
        if s.warp and self.warp_cap(s) < WARP_MIN:
            self._drop_warp(s, WarpDrop.ENGINE)
        elif s.warp and self._warp_effective(s) < WARP_MIN:
            self._drop_warp(s, WarpDrop.POWER)    # (down to sublight speed)
        if s.warp and s.course is not None and s.ap_brake:
            vt = 0.0    # the autopilot braking: toward a stop, as brake_speed assumes
                        # (toward the lowest factor's 2c it could never keep to its curve)
        elif s.warp:    # brownout lowers the factor, never below 1.0 (else dropped above)
            vt = 2.0 ** self._warp_effective(s) * C
        else:           # brownout lowers the sublight speed
            vt = self._target_speed(s) * min(1.0, s.ratio)
        target = V.mul(s.frame.fwd, vt)
        powered = drive > 0 and not s.blackout            # blacked out: it coasts
        full = self._accel(s) * drive if powered else 0.0
        spare = full
        fell = s.fall
        base = V.sub(s.vel, fell)                         # what the drive has it doing
        hit = None
        hold = 0.0
        g = V.ZERO
        gn = 0.0
        cos_in = 0.0
        if s.warp:
            s.fall = V.ZERO                               # the bubble: no pull inside
            s.g, s.g_hold = V.ZERO, spare
        else:
            # gravity: the drive holds the ship against it as far as it can
            # (unless actively thrusting inward into the pull), past that it
            # falls (s.fall) and wins that back once it can
            g, hit = self.gravity(s)
            gn = V.length(g)
            s.g, s.g_hold = g, spare
            if s.is_player:
                self._gravity_warning(s, gn)
            cos_in = V.dot(s.frame.fwd, g) / gn if gn > 0.0 else 0.0
            dive = cos_in ** 2 if powered and vt > 0.0 and gn > full and cos_in > 0.0 else 0.0
            hold = min(gn, spare) * (1.0 - dive)
            spare -= hold
            if gn > hold:
                s.fall = V.add(s.fall, V.mul(g, (gn - hold) / gn * self.dt))
            elif s.fall != V.ZERO:
                fl = V.length(s.fall)
                back = min(fl, spare * self.dt)
                s.fall = V.ZERO if back >= fl else V.mul(s.fall, 1.0 - back / fl)
                spare -= back / self.dt
        if powered and spare > 0.0:
            dv = V.sub(target, base)
            n = V.length(dv)
            assist = SPEED_K * n * (1.0 if gn < GRAV_MIN_G else spare / full)
            step = (spare + assist) * self.dt
            base = target if n <= step else V.add(base, V.mul(dv, step / n))
        elif powered and not s.warp and gn > full and cos_in <= 0.0:
            # Past drive tolerance pulling away: require target speed past the
            # time-dilated escape speed; climb slows with time dilation and pull
            v_esc, alpha = self._gravity_well(s)
            if alpha > 0.0:
                v_need = v_esc / alpha
                out_target = V.mul(s.frame.fwd, max(0.0, vt - v_need))
                dv = V.sub(out_target, base)
                n = V.length(dv)
                if n > 0.0:
                    w = alpha * (full / gn) ** 6
                    step = SPEED_K * n * w * self.dt
                    base = out_target if n <= step else V.add(base, V.mul(dv, step / n))
        s.vel = V.add(base, s.fall)
        was = s.pos
        info = self.galaxy.sector(s.sx, s.sy)
        hole = self._hole_near(s, info) if info.holes and not s.warp else None
        if hole is None:
            s.pos = V.add(s.pos, V.mul(s.vel, self.dt))
        elif self._plunge(s, hole, base, fell, hold):
            self._crash(s, hole)
            return
        if info.massive:
            if s.warp:                                    # a gravity well collapses the bubble
                edges = self.warp_edges(s)
                cut = self._first_sphere(s.sx, s.sy, was, s.pos, edges)
                if cut is not None:
                    self._well_drop(s, was, cut, edges[cut[1]])
                elif (i := self.well_at(s.sx, s.sy, s.pos, edges)) is not None:
                    # already too deep: the drive was hit, or the body came to the ship
                    self._well_drop(s, s.pos, (0.0, i), V.dist(s.pos, self.body_pos(info, i)) + 1.0)
            else:                                         # into a planet or a star?
                radii = (tuple(min(b.radius, max(s.radius, 1000.0)) if b.kind == BodyKind.BLACK_HOLE
                               else b.radius for b in info.bodies)
                         if info.holes else info.radii)
                cut = self._first_sphere(s.sx, s.sy, was, s.pos, radii)
                if cut is not None:
                    hit = cut[1]
        if hit is not None and not s.destroyed:
            self._crash(s, hit)
            return
        if s.is_player:
            self._collision_warning(s, info, self._accel(s) * drive if powered else None)
        changed, rim = self._wrap(s)
        if s.is_player:
            if changed:
                self.arrived(s)
            # a course always ends inside: turning onto it from the rim, the ship
            # slides along the edge (_wrap) rather than losing the course to it
            if rim and s.course is None:
                if s.warp:
                    self._drop_warp(s, WarpDrop.RIM)
                s.set_speed = 0.0
                self.send(s.id, P.Msg(Channel.SYSTEM, "Galactic rim: nothing beyond."))

    def arrived(self, s: Ship) -> None:
        """A pilot's ship has come into the sector it is in."""
        self.activate_around(s.sx, s.sy)
        self.send(s.id, P.Event(EventKind.SECTOR_ENTERED, (s.sx << 8) | s.sy, 0))
        SE.enter(self, s)
        self._mission_arrival(s)

    def _step_autopilot(self, s: Ship) -> None:
        c = s.course
        pace = 0.0                    # intercept: the speed of the ship followed
        if c.ship:
            t = self.ships.get(c.ship)
            if t is None or not t.in_space or not c.seek and (
                    not self.near(s, t.sx, t.sy) or not CL.sees(s, t)):
                self._cancel_course(s, "Disengaged: contact lost." if c.follow
                                    else "Intercept: contact lost.")
                return
            if c.follow:
                return self._step_follow(s, t)
            c.sx, c.sy, c.pos = t.sx, t.sy, t.pos
            pace = t.speed
            if V.length(self.rel(s, t)) - c.stop <= AP_DONE:
                s.course = None
                s.ap_warp = None
                s.set_speed = min(self.sublight_cap(s), t.speed)   # keep pace with it
                if s.warp:
                    self._drop_warp(s, WarpDrop.AUTOPILOT)
                self.send(s.id, P.Event(EventKind.COURSE_COMPLETE, c.body, 0))
                stn = self.station_ships.get(t.id)
                self.send(s.id, P.Msg(Channel.SYSTEM, "Autopilot: arrived. [y=] deliver steel."
                                      if stn is not None and not stn.done_at else "Autopilot: arrived. [y=] dock."
                                      if t.kind == STARBASE else f"Intercept: {t.name} in range."))
                return
        if not c.ship and c.body != 0xFF:          # the body has moved on: so does the goal
            c.pos = self.body_arrival(self.galaxy.sector(c.sx, c.sy), c.body)
        rel = self.rel_to(s, c.sx, c.sy, c.pos)
        d = V.length(rel)
        remaining = d - c.stop
        if remaining <= AP_DONE:
            s.course = None
            s.ap_warp = None
            s.set_speed = 0.0
            self._drop_warp(s, WarpDrop.AUTOPILOT)
            self.send(s.id, P.Event(EventKind.COURSE_COMPLETE, c.body, 0))
            kind = self._course_kind(s, c)
            hint = {BodyKind.STATION: " [y=] dock.", BodyKind.PLANET: " [y=] orbit."}
            self.send(s.id, P.Msg(Channel.SYSTEM, "Autopilot: arrived." + hint.get(kind, "")))
            return
        c.rounding = 0.0
        aim = self._route(s, rel, c.body if c.body != 0xFF else None) if d > 1.0 else s.frame.fwd
        s.frame.turn_toward(aim, math.radians(self._turn_rate(s)) * self.dt)
        ang = math.degrees(V.angle_between(s.frame.fwd, aim))
        align = 1.0 if ang <= AP_ALIGN_DEG else (
            max(0.0, math.cos(math.radians(ang))) ** 8 if ang < 60 else 0.0)
        drives = sum(s.design.count(e) for e in ENGINES)
        a = self._accel(s) * (sum(s.hull.capability(e) for e in ENGINES) / drives
                                  if drives else 0.0)
        reach = brake_speed(max(0.0, remaining) * AP_MARGIN, a)   # fastest we may go
        # (near a surface too: no way on until the nose is off the planet)
        want = min((reach + pace) * align, self.surface_speed(s) * align,
                   self._field_speed(s, c, a))
        if c.rounding:                   # no faster than it can steer round it
            want = min(want, c.rounding * min(AP_ROUND_RATE, AP_ROUND_TURN
                                              * math.radians(self._turn_rate(s))))
        sub = min(self.sublight_cap(s), self.sustainable_sublight(s))
        cap = min(self.warp_cap(s), self.sustainable_warp(s)) \
            if s.hull.stats.warp > 0 else 0.0
        if cap >= WARP_MIN and want >= 2.0 ** WARP_MIN * C * 1.2:
            n = max(WARP_MIN, min(cap, math.floor(math.log2(want / C) * 10) / 10))
            s.ap_warp = n
            if not s.warp:
                self._engage_warp(s, quiet=True)
        elif s.warp and reach < 2.0 ** WARP_MIN * C:
            # too close for warp: brake inside the bubble down to sublight
            # speed, then drop out (nothing lost to the drop's speed cap)
            s.ap_warp = WARP_MIN
            if s.speed <= self.sublight_rating(s) * 1.05:
                s.ap_warp = None
                self._drop_warp(s, WarpDrop.AUTOPILOT)
        elif s.warp:
            s.ap_warp = WARP_MIN          # coast down at the lowest factor
        # above the braking curve: command a full stop (decel = accel + k v,
        # which is what brake_speed assumes; in warp too, toward a stop rather
        # than the lowest factor's 2c); otherwise ride the curve
        s.ap_brake = s.speed > want * 1.02 or (s.warp and reach < 2.0 ** WARP_MIN * C)
        s.ap_speed = 0.0 if s.ap_brake else min(want, sub)

    def follow_mount(self, s: Ship) -> tuple[int, float]:
        """(section, bolt speed or 0) of the selected weapon group's mount:
        where follow mode keeps the target. The group's most common section;
        fore without weapons."""
        if not s.weapons:
            return SEC_FORE, 0.0
        part = s.weapons[s.weapon_sel % len(s.weapons)].part
        group = [w for w in s.weapons if w.part == part]
        sec = max(range(6), key=lambda k: (sum(1 for w in group if w.section == k), k == 0))
        w = group[0]
        return sec, (w.tech.speed if w.tech.energy_weapon else 0.0)

    def follow_dist(self, s: Ship) -> float:
        """How far back follow mode keeps the target: inside the selected
        weapon's full-damage range (close enough that bolts land before the
        target can jink), FOLLOW_DIST_MIN to FOLLOW_DIST."""
        if not s.weapons:
            return FOLLOW_DIST
        tech = s.weapons[s.weapon_sel % len(s.weapons)].tech
        if not tech.energy_weapon:
            return FOLLOW_DIST_LAUNCHER
        return max(FOLLOW_DIST_MIN, min(FOLLOW_DIST, tech.full * FOLLOW_FULL_SHARE))

    def _step_follow(self, s: Ship, t: Ship) -> None:
        """Engaged (follow mode): pace the locked ship follow_dist() off and,
        by the combat mode, turn to it -- ATK Z80 the selected weapon's
        mount (on its lead point for an energy weapon), DEFENSE the
        strongest shield facet; ATK eZ80 leaves the steering to the pilot
        and selects the strongest weapon that bears (none if none does).
        Held steering keys override the turn; the speed keys take the
        throttle (Course.manual). Needs the lock and sensors above half
        strength; warp ends it. With a planet between them it goes round it
        first (_follow_round), nose ahead."""
        if s.target != t.id:
            return self._cancel_course(s, "Disengaged: lock lost.")
        if s.eff(System.SENSORS) <= FOLLOW_SENSORS:
            return self._cancel_course(s, "Disengaged: sensors below 50 %.")
        if s.warp:
            return self._cancel_course(s, "Disengaged: warp.")
        c = s.course
        c.sx, c.sy, c.pos = t.sx, t.sy, t.pos
        rel = self.rel(s, t)
        d = V.length(rel)
        los = V.norm(rel, s.frame.fwd)
        mode = s.combat_mode
        if mode == ATK_EZ80:
            self._select_bearing(s)
        sec, speed = self.follow_mount(s)
        if mode == DEFENSE:
            sec, speed = self._guard_section(s, c), 0.0
        c.rounding = 0.0
        aim = self._route(s, rel, None, sublight=True) if d > 1.0 else rel
        steer = not s.controls & 0x3F                      # (held keys win)
        if aim is not rel:
            return self._follow_round(s, c, rel, aim, steer)
        if mode != ATK_EZ80 and steer:
            aim = self._lead_dir(rel, t.vel, speed) if speed and d <= LASER_RANGE * 1.5 \
                else los
            s.frame.turn_axis_toward(A.SECTION_AXES[sec], aim,
                                     math.radians(self._turn_rate(s)) * self.dt)
        s.ap_warp = None
        if c.manual:
            s.ap_speed = min(s.set_speed, self.sublight_cap(s))
            if mode != ATK_EZ80 and steer:                 # (the nose is not in the pilot's hands)
                self._follow_brake(s)
            return
        # its speed along our heading, plus closing the gap to where it sits
        # follow_dist() off the mount (it changes with the selected weapon);
        # ease off while the mount is still coming round so the turn stays tight
        fwd = s.frame.fwd
        c.stop = self.follow_dist(s)
        gap = V.sub(rel, V.mul(los, c.stop))
        want = V.dot(t.vel, fwd) + FOLLOW_K * V.dot(gap, fwd)
        facing = 1.0 if mode == ATK_EZ80 else max(0.0, V.dot(A.mount_axis(s.frame, sec), los))
        s.ap_speed = max(0.0, min(self.sublight_cap(s), want * (0.3 + 0.7 * facing)))
        self._follow_brake(s)

    def _follow_round(self, s: Ship, c: Course, rel: V.Vec, aim: V.Vec, steer: bool) -> None:
        """Engaged, with a body in the way of the target: fly `aim`, round
        it, no faster than the ship can steer and stop there."""
        if steer:
            s.frame.turn_toward(aim, math.radians(self._turn_rate(s)) * self.dt)
        ang = V.angle_between(s.frame.fwd, aim)
        align = max(0.0, math.cos(ang)) ** 8 if ang < math.pi / 3 else 0.0
        want = min(self.sublight_cap(s), self.sustainable_sublight(s), self.surface_speed(s),
                   s.set_speed if c.manual else FOLLOW_K * V.length(rel))
        if c.rounding:
            want = min(want, c.rounding * min(AP_ROUND_RATE, AP_ROUND_TURN
                                              * math.radians(self._turn_rate(s))))
        s.ap_warp = None
        s.ap_speed = want * (align if steer else 1.0)
        self._follow_brake(s)

    def _follow_brake(self, s: Ship) -> None:
        """Engaged: no faster than lets the ship stop short of a planet, moon
        or star that its nose or its way points at."""
        info = self.galaxy.sector(s.sx, s.sy)
        hits = [h[0] for w in (s.vel, s.frame.fwd) if (h := self.collision_ahead(s, info, w)) is not None]
        if not hits:
            return
        drives = sum(s.design.count(e) for e in ENGINES)
        a = self._accel(s) * sum(s.hull.capability(e) for e in ENGINES) / drives if drives else 0.0
        a = max(0.0, a - V.length(s.g))                    # (some of it holds the ship up)
        lim = min(brake_speed(min(hits) * AP_MARGIN, a), self.surface_speed(s))
        s.ap_speed = 0.0 if s.speed > lim * 1.02 else min(s.ap_speed, lim)

    @staticmethod
    def weapon_strength(w: Weapon) -> float:
        """What one shot of a weapon does: an emitter's bolt damage, a
        launcher's loaded round's warhead (0 with the magazine empty)."""
        if w.tech.energy_weapon:
            return w.tech.damage
        m = MUNITIONS.get(w.munition)
        return (m.kinetic + m.explosive) if m is not None and w.mag > 0 else 0.0

    def bearing(self, s: Ship, t: Ship | None) -> list[Weapon]:
        """The weapons that could put a shot or a round on t now (online,
        t in arc and reach)."""
        if t is None:
            return []
        return [w for w in s.weapons if s.hull.modules[w.module_index].online
                and A.can_engage(self, s, w, t)]

    def bearing_any(self, s: Ship) -> list[Weapon]:
        """The weapons that bear on a ship s has locked."""
        locks = self.locks(s)
        return [w for w in s.weapons if s.hull.modules[w.module_index].online
                and any(A.can_engage(self, s, w, t) for t in locks)]

    def _select_bearing(self, s: Ship) -> None:
        """ATK eZ80: select the strongest weapon with a locked ship in its arc, or none."""
        ws = self.bearing_any(s)
        if not ws:
            s.weapon_none = True
            return
        best = max(ws, key=self.weapon_strength)
        s.weapon_sel, s.weapon_none = s.weapons.index(best), False

    def _guard_section(self, s: Ship, c: Course) -> int:
        """DEFENSE: the section to keep toward the enemy -- the shield facet
        with the most charge; with no shield up, the section with the most
        armour and structure left. It holds its choice until another is
        clearly stronger (GUARD_KEEP), so it does not flip back and forth."""
        if s.shield > 0:
            score = dict(s.facets)
        else:
            score = {k: x.armor + x.structure for k, x in enumerate(s.hull.sections)}
        best = max(score, key=lambda k: (score[k], k == SEC_FORE))
        if c.guard in score and score[c.guard] >= score[best] * GUARD_KEEP:
            return c.guard
        c.guard = best
        return best

    def _course_kind(self, s: Ship, c: Course) -> int | None:
        if c.body == 0xFF or not self.galaxy.valid(c.sx, c.sy):
            return None
        bodies = self.galaxy.sector(c.sx, c.sy).bodies
        return bodies[c.body].kind if c.body < len(bodies) else None

    def _step_player(self, s: Ship) -> None:
        rest = self.dt - s.turned              # INPUTs since the last tick turned the rest
        s.turned = 0.0
        s.held += rest
        if s.scan_cd > 0:
            s.scan_cd = max(0, s.scan_cd - self.n)
        if s.destroyed_ticks > 0:
            s.destroyed_ticks = max(0, s.destroyed_ticks - self.n)
            if s.destroyed_ticks == 0:
                self._respawn(s)
            return
        if (st := self.players.get(s.id)) is not None:
            WS.switch(s, st)
        self._step_power(s)
        SD.step(self, s)
        if self.every(ticks(1)):
            GA.step(self, s)
            EL.step(self, s)
            VD.step_exotic(self, s)
        c = int(s.controls)                 # plain int: IntFlag & costs an enum call per test
        pitch = (1 if c & _PITCH_UP else 0) - (1 if c & _PITCH_DOWN else 0)
        yaw = (1 if c & _YAW_RIGHT else 0) - (1 if c & _YAW_LEFT else 0)
        roll = (1 if c & _ROLL_RIGHT else 0) - (1 if c & _ROLL_LEFT else 0)
        if s.watch:
            self._turn_manual(s, rest)
            c &= ~_FIRE
        self._step_locks(s)
        if s.docked is None and s.orbit is not None:
            self._step_orbit(s, pitch, yaw, roll)
        elif s.docked is None:
            if s.course is not None:
                self._step_autopilot(s)
            was = (s.sx, s.sy, s.pos)
            self._fly(s, pitch, yaw, roll, rest)
            self.wakes.carry(s, was)
            if s.dock_req is not None:
                self._step_dock_request(s)
        self._reload(s)
        if s.point_defense:
            PD.step(self, s)
        self._fit_cargo(s)
        st = self.players.get(s.id)
        if st is not None:
            WS.step(self, s, st)
        t = self.ships.get(s.target)
        if t is not None and not CL.sees(s, t):
            s.target = 0
            self.send(s.id, P.Msg(Channel.SYSTEM, "Lock lost: it is gone from the sensors."))
        elif t is not None and (not t.in_space or not self.near(s, t.sx, t.sy) or self.dist(s, t)
                              > max(TARGET_RANGE * 2, self.detect_range(s) * 1.2)):
            s.target = 0
        if s.docked is not None:
            s.hull.repair_step(DOCK_REPAIR * self.n, self.dt)
            s.capacitor = s.hull.stats.capacitor
            s.shield = self.shield_max(s)
        if c & _FIRE and s.weapons and not s.warp and (s.extra or (
                s.combat_mode == ATK_EZ80 and s.course is not None and s.course.follow)):
            # ATK eZ80, or several ships locked (in any mode, engaged or not):
            # every weapon that bears fires, each at the one it bears on (_share);
            # a launcher group one round a tick, as below
            done: set[int] = set()
            for w in self.bearing_any(s):
                if w.part not in done and self._fire(s, w) and w.part in LAUNCHERS:
                    done.add(w.part)
        elif c & _FIRE and s.weapons and not WK.silent(self, s):
            group = s.weapons[s.weapon_sel % len(s.weapons)].part
            aimed = False
            for w in s.weapons:
                if w.part != group or not A.has_target(self, s, w) or s.hull.modules[w.module_index].off:
                    continue    # a mount with nothing in its arc holds its fire
                aimed = True
                if self._fire(s, w) and group in LAUNCHERS:
                    break       # one round per trigger tick; launchers alternate
            if not aimed and st is not None and s.docked is None \
                    and self.ticks - st.no_target_at >= NO_TARGET_GAP:
                st.no_target_at = self.ticks
                self.send(s.id, P.Msg(Channel.SYSTEM, "Holding fire: no target in its arc."))
        self._step_salvos(s)

    # ---- fire at will (ACTION 10)
    def _fire_at_will(self, s: Ship) -> None:
        """Every weapon with a locked target in its arc empties at it: a
        launcher its magazine, an energy weapon a volley of its bank's shots
        (each paid from the capacitor). The order itself costs
        FIRE_AT_WILL_PU."""
        def say(text: str) -> None:
            self.send(s.id, P.Msg(Channel.SYSTEM, text))
        locks = [t for t in self.locks(s) if t.in_space and self._hostile_to(s, t)]
        if not locks:
            return say("Fire at will: lock a hostile first.")
        if WK.silent(self, s) or s.docked is not None or s.blackout:
            return say("Fire at will: not now.")
        if s.capacitor < FIRE_AT_WILL_PU:
            return say("Fire at will: not enough power.")
        n = 0
        for w in s.weapons:
            m = s.hull.modules[w.module_index]
            if not m.online or not any(A.can_engage(self, s, w, t) for t in locks):
                continue
            if w.tech.energy_weapon:
                w.salvo = w.tech.bank
            else:
                w.salvo = w.mag
            n += w.salvo > 0
        if not n:
            return say(f"Fire at will: no weapon bears on {'them' if len(locks) > 1 else 'it'}.")
        s.capacitor -= FIRE_AT_WILL_PU
        say(f"Fire at will: {n} weapon{'s' if n > 1 else ''} firing.")

    def _step_salvos(self, s: Ship) -> None:
        """Fire at will in progress: a shot or round from each weapon every
        SALVO_TICKS while the target stays in its arc and it has the charge
        or the rounds."""
        for w in s.weapons:
            if w.salvo <= 0 or w.cooldown > 0:
                continue
            capped = not w.tech.energy_weapon and w.tech.most > 0       # (a torpedo tube)
            quick = not capped or w.salvo > 1        # (its last round: the usual cooldown)
            if not any(A.can_engage(self, s, w, t) for t in self.locks(s)) or not self._fire(s, w, salvo=quick):
                w.salvo = 0
                if capped:                           # (cut short: no new one at once either)
                    w.cooldown = max(w.cooldown, w.tech.cooldown)
                continue
            w.salvo -= 1

    def _mission_arrival(self, s: Ship) -> None:
        st = self.players.get(s.id)
        m = st.mission if st else None
        if m is not None and m.sector == (s.sx, s.sy):
            n_vex = self.vex_counts().get(m.sector, 0)
            self.send(s.id, P.Msg(Channel.MISSION,
                                  f"Patrol sector reached. Sensors read {n_vex} Vex."))

    def _respawn(self, s: Ship) -> None:
        info, _, station = self.galaxy.nearest_station(s.sx, s.sy)
        npc_dist = math.hypot(info.sx - s.sx, info.sy - s.sy)
        # also consider the player's own completed starbases as respawn points
        st_check = self.players.get(s.id)
        own_stn = None
        if st_check is not None:
            now = self.book.now()
            for stn in self.book.stations.values():
                if stn.owned_by(st_check.name) and stn.complete(now):
                    d = math.hypot(stn.sx - s.sx, stn.sy - s.sy)
                    if own_stn is None or d < own_stn[0]:
                        own_stn = (d, stn)
        if own_stn is not None and own_stn[0] < npc_dist:
            stn = own_stn[1]
            changed = (stn.sx, stn.sy) != (s.sx, s.sy)
            s.sx, s.sy = stn.sx, stn.sy
            # spawn on the +x side of the base (arbitrary, avoids origin math)
            away: V.Vec = (1.0, 0.0, 0.0)
            facing = (-1.0, 0.0, 0.0)
            s.pos = V.add(stn.pos, V.mul(away, SN.STATION_RADIUS + SPAWN_OFFSET))
        else:
            changed = (info.sx, info.sy) != (s.sx, s.sy)
            s.sx, s.sy = info.sx, info.sy
            s.pos, facing = self._spawn_point(info, station)
        s.ref, s.fall = -2, V.ZERO
        s.frame = V.Frame(facing)
        s.vel = V.ZERO
        s.set_speed = 0.0
        s.warp = False
        s.course = None
        s.ap_warp = None
        st = self.players.get(s.id)
        if st is not None:
            st.jobs.clear()                      # (its plates went down with the hold)
            st.repair_credit.clear()
        s.hull.repair_all()
        s.capacitor = s.hull.stats.capacitor
        s.shield = s.hull.stats.shields
        GA.fill(s)
        for w in s.weapons:                      # a new ship: launchers come loaded
            if w.ammo is not None:
                w.mag, w.reload = LAUNCHERS[w.part].mag, 0
        s.docked, s.berth = None, 0
        s.orbit = None
        s.dock_req = None
        s.controls = 0
        s.target, s.extra = 0, []
        for w in s.weapons:
            w.cooldown = 0
        self.activate_around(s.sx, s.sy)
        s.inside, s.claimed = 0, False
        self._cargo_changed(s)
        self.spars.respawned(s)                  # (after a spar: the ship it was)
        self.send(s.id, P.Event(EventKind.RESPAWN, 0, 0))
        if changed:
            SE.enter(self, s)
        if self.training_drones:
            self.training_timers[s.id] = 1

    # ---- Vex AI
    # Out of combat a Vex roams around its post. A ship that comes within
    # VEX_DETECT (not in warp) draws it in to investigate: it closes to
    # VEX_INSPECT_R and shadows the ship for a few seconds, then either turns
    # hostile (VEX_HOSTILE_CHANCE; the pilot gets an alert) or withdraws and
    # leaves that ship alone for a while. Shooting at a Vex makes it, and its
    # mates nearby, hostile at once. A hostile Vex dogfights (below) until
    # the ship is out of VEX_FORGET range, docked, in warp or destroyed.
    def _step_vex(self, v: Ship, pilots: SpatialIndex | None = None) -> None:
        if v.destroyed:
            return
        self._step_power(v)
        self._reload(v)
        if v.boss is not None:
            PD.step(self, v)
        seen: list[tuple[float, Ship]] = []
        pids = (p.id for p in pilots.query(v, VEX_FORGET)) if pilots is not None else self.players
        for pid in pids:
            p = self.ships.get(pid)
            if p is not None and p.in_space and not p.warp and self.near(v, p.sx, p.sy) \
                    and CL.sees(v, p) \
                    and (pilots is not None or v.training or v.practice or not self.in_safe_zone(p)):
                d = self.dist(v, p)
                if d <= VEX_FORGET:
                    seen.append((d, p))
        seen.sort(key=lambda e: e[0])
        ids = {p.id for _, p in seen}
        v.hostile &= ids                          # out of range, docked, warped away, gone
        for pid in [k for k, t in v.wary.items() if t <= self.ticks or k not in self.players]:
            del v.wary[pid]
        foe = next(((d, p) for d, p in seen if p.id in v.hostile), None)
        if foe is not None:
            v.focus = 0
            if self.tempers.relents(v, foe[1]):
                return                        # (it turns away from the next step on)
            if v.ai not in AI_COMBAT:
                self._vex_mode(v, AI_ATTACK, ticks(8) + self.rng.randint(0, ticks(4)))
            if self.treaties.out:
                foe = self.treaties.nearer(v, *foe)
            v.target = foe[1].id
            self._vex_dogfight(v, foe[1], foe[0])
            return
        v.target = 0
        if v.ai in AI_COMBAT:
            v.ai = AI_PATROL
        if v.ai == AI_WITHDRAW:
            v.ai_t -= self.n
            if v.ai_t > 0:
                v.set_speed = VEX_WITHDRAW_SPEED
                self._steer(v, v.ai_dir)
                return
            v.ai = AI_PATROL
        if v.ai == AI_INSPECT:
            p = self.ships.get(v.focus)
            if p is None or p.id not in ids:
                v.ai, v.focus = AI_PATROL, 0          # lost it
            else:
                self._vex_inspect(v, p)
                return
        if not v.training:
            land, side = TY.land(v), TE.group(v)
            fresh = next((p for d, p in seen if d <= VEX_DETECT and p.id not in v.wary
                          and not self.tempers.spared(p.id, side)
                          and not self.treaties.calm(p, land)), None)
            if fresh is not None and v.boss is not None:
                self._vex_turn_hostile(v, fresh)      # a boss does not stop to look
                return
            if fresh is not None:
                v.ai, v.focus, v.ai_t, v.ai_age = AI_INSPECT, fresh.id, -1, 0
                self._vex_inspect(v, fresh)
                return
        self._vex_roam(v)

    def _vex_roam(self, v: Ship) -> None:
        home = self.rel_to(v, *v.post) if v.post else V.ZERO
        v.ai_t -= self.n
        far = V.length(home) > VEX_LEASH
        if v.waypoint is None or v.ai_t <= 0 or far or (
                V.length(V.sub(v.waypoint, v.pos)) <= VEX_ROAM_DONE):
            base = v.post[2] if v.post else v.pos
            off = (self.rng.uniform(-1, 1), self.rng.uniform(-1, 1), self.rng.uniform(-0.3, 0.3))
            v.waypoint = V.add(base, V.mul(V.norm(off), self.rng.uniform(0.2, 1.0) * VEX_ROAM_R))
            v.ai_t = VEX_ROAM_TICKS
        want = V.sub(v.waypoint, v.pos)
        d = V.length(want)
        v.set_speed = min(VEX_ROAM_SPEED, max(VEX_PATROL_SPEED, d / 5.0))
        self._steer(v, want)

    def _vex_inspect(self, v: Ship, p: Ship) -> None:
        """Close in on a ship and shadow it, then decide: attack or leave."""
        rel = self.rel(v, p)
        d = V.length(rel)
        v.ai_age += self.n
        if d <= VEX_INSPECT_R * 1.5 and v.ai_t < 0:
            lo, hi = VEX_INSPECT_TICKS
            v.ai_t = self.rng.randint(lo, hi)     # in close: start the clock
        if v.ai_t >= 0:
            v.ai_t = max(0, v.ai_t - self.n)
        if v.ai_t == 0 or v.ai_age > VEX_INSPECT_MAX:
            if v.ai_t == 0 and self.rng.random() < VEX_HOSTILE_CHANCE:
                self._vex_turn_hostile(v, p)
                return
            v.wary[p.id] = self.ticks + VEX_WARY_TICKS
            away = V.norm(V.mul(rel, -1.0), v.frame.fwd)
            v.ai_dir = V.norm(V.add(away, V.mul(v.frame.up, 0.3)), away)
            v.ai, v.ai_t, v.focus = AI_WITHDRAW, VEX_WITHDRAW_TICKS, 0
            return
        # approach fast from afar, then match the ship's speed at the
        # inspection distance, holding off to one side
        if d > VEX_INSPECT_R:
            v.set_speed = min(VEX_WITHDRAW_SPEED * 3, max(VEX_ROAM_SPEED,
                              (d - VEX_INSPECT_R) / 4.0 + p.speed))
            self._steer(v, rel)
        else:
            v.set_speed = max(VEX_SLOW_SPEED, p.speed)
            side = V.norm(V.cross(rel, v.frame.up), v.frame.right)
            self._steer(v, V.add(V.mul(p.frame.fwd, 1.0), V.mul(side, 0.2))
                        if p.speed > 1.0 else V.add(side, V.mul(rel, 0.2)))

    def _vex_turn_hostile(self, v: Ship, p: Ship, alert: bool = True) -> None:
        if p.id in v.hostile or not p.is_player or self.treaties.calm(p, TY.land(v)):
            return
        v.hostile.add(p.id)
        v.wary.pop(p.id, None)
        v.focus = 0
        self._vex_mode(v, AI_ATTACK, ticks(8) + self.rng.randint(0, ticks(4)))
        if alert:
            self._alert_hostile(p, v)

    def _alert_hostile(self, p: Ship, v: Ship) -> None:
        st = self.players.get(p.id)
        if st is None or self.ticks - st.last_alert < ALERT_GAP:
            return
        st.last_alert = self.ticks
        d = self.dist(p, v)
        rng = f"{d / 1000:.1f} km" if d < 100_000 else f"{d / 1000:.0f} km"
        self.send(p.id, P.Msg(Channel.ALERT, f"ALERT: {v.name} turned hostile, {rng}."))

    # A Vex dogfights in five modes:
    #   ATTACK  lead pursuit onto the target, firing when the nose is on it;
    #           too close, it breaks off (EXTEND); after the run, CIRCLE
    #   CIRCLE  flies a ~2.5 km circle around the target, banking into the
    #           turn, snapping shots as its nose crosses, then turns in again
    #   EVADE   the target's nose is on it (or it was just hit): it jinks
    #           across the line of fire at full speed, reversing every 0.7 s
    #   EXTEND  runs out to ~4.5 km on a slant, then turns back in (ATTACK)
    # Everything steers with the same turn rate and drive as a player ship.
    def _vex_dogfight(self, v: Ship, t: Ship, dist: float) -> None:
        rng = self.rng
        tr = self.rel(v, t)                         # vex -> target
        los = V.norm(tr, v.frame.fwd)
        v.ai_t -= self.n
        v.ai_cd = max(0, v.ai_cd - self.n)
        rs = TRAINING_RANGE if v.training else 1.0         # ranges scale for drones
        jink = TRAINING_JINK_TICKS if v.training else VEX_JINK_TICKS
        if v.ai not in AI_COMBAT:
            self._vex_mode(v, AI_ATTACK, ticks(8) + rng.randint(0, ticks(4)))
        # in the target's sights? (a player looking at it within laser range)
        sights = (dist <= LASER_RANGE and V.dot(t.frame.fwd, V.mul(los, -1.0)) > 0 and
                  math.degrees(V.angle_between(t.frame.fwd, V.mul(los, -1.0))) <= VEX_THREAT_DEG)
        hit = self.ticks - v.last_hit <= ticks(0.2)
        # on an attack run with its own guns on the target it holds its nerve
        # (only a hit may shake it); otherwise being in the sights is enough
        off = math.degrees(V.angle_between(v.frame.fwd, tr))
        committed = v.ai == AI_ATTACK and dist < LASER_RANGE and off <= VEX_COMMIT_DEG
        chance = (VEX_EVADE_HIT_CHANCE if hit else 0.0) if committed else (
            1.0 if hit else VEX_EVADE_CHANCE if sights else 0.0)
        if v.training:
            chance *= TRAINING_EVADE
        if (v.ai not in (AI_EVADE, AI_EXTEND) and v.ai_cd == 0
                and chance and rng.random() < self.per_step(chance)):
            # jink across the line of fire: perpendicular to it, a random way
            side = V.norm(V.cross(los, (rng.uniform(-1, 1), rng.uniform(-1, 1),
                                        rng.uniform(-1, 1))), v.frame.right)
            v.ai_dir = side
            self._vex_mode(v, AI_EVADE, ticks(1.8) + rng.randint(0, ticks(1)))
        if dist < VEX_MIN_SEP * rs and v.ai != AI_EXTEND:
            self._vex_extend(v, los)
        if v.ai == AI_ATTACK:
            closing = V.dot(V.sub(v.vel, t.vel), los)
            if dist < max(VEX_BREAK_R * rs, closing * VEX_BREAK_S):
                self._vex_extend(v, los)
            elif v.ai_t <= 0 and dist < VEX_EXTEND_R * rs:
                self._vex_circle(v, los)
        elif v.ai == AI_CIRCLE:
            # turn in when the time is up, or cut inside when the circle
            # swings the nose near the target
            if v.ai_t <= 0 or (off <= VEX_COMMIT_DEG and v.ai_t < ticks(3)):
                self._vex_mode(v, AI_ATTACK, ticks(6) + rng.randint(0, ticks(4)))
        elif v.ai == AI_EVADE:
            if v.ai_t % jink == 0:
                v.ai_dir = V.mul(v.ai_dir, -1.0)          # reverse the jink
            if v.ai_t <= 0:
                v.ai_cd = TRAINING_EVADE_COOLDOWN if v.training else VEX_EVADE_COOLDOWN
                if dist < VEX_BREAK_R * rs * 2:
                    self._vex_circle(v, los)
                else:                                     # out of the sights: turn back in
                    self._vex_mode(v, AI_ATTACK, ticks(7) + rng.randint(0, ticks(3)))
        elif v.ai == AI_EXTEND:
            if v.ai_t <= 0 or dist > VEX_EXTEND_R * rs:
                self._vex_mode(v, AI_ATTACK, ticks(7) + rng.randint(0, ticks(4)))

        if v.ai == AI_ATTACK:
            # nose on the point its bolts would meet the target; once on the
            # target's tail (it faces away), match its speed and stay there
            want = (self._lead_dir(tr, t.vel, _PULSE.speed) if dist <= LASER_RANGE else tr)
            on_six = dist < VEX_EXTEND_R * rs and V.dot(t.frame.fwd, los) > 0.5
            speed = (max(VEX_SLOW_SPEED, min(VEX_ATTACK_SPEED, t.speed + 25.0)) if on_six
                     else VEX_ATTACK_SPEED if dist > VEX_CLOSE_R * rs else VEX_CIRCLE_SPEED)
        elif v.ai == AI_CIRCLE:
            out = V.mul(los, -1.0)                       # target -> vex
            tangent = V.norm(V.cross(v.ai_axis, out), v.frame.fwd)
            err = (dist - VEX_ORBIT_R * rs) / (VEX_ORBIT_R * rs)    # > 0: too far, pull in
            want = V.add(tangent, V.mul(los, max(-0.8, min(0.8, err * 1.5))))
            speed = VEX_CIRCLE_SPEED
        elif v.ai == AI_EVADE:
            want = V.add(V.mul(v.frame.fwd, 0.5), v.ai_dir)
            speed = VEX_EVADE_SPEED
        else:                                            # EXTEND
            want = v.ai_dir
            speed = VEX_EXTEND_SPEED
        v.set_speed = speed * v.pace * (TRAINING_SPEED if v.training else 1.0)
        self._steer(v, want)
        if v.ai_t % ticks(1) == 0 and log.isEnabledFor(logging.DEBUG):
            log.debug("vex %d %s t=%d dist=%.0f speed=%.0f set=%.0f off=%.0f "
                      "target_nose=%.0f turn=%.0f", v.id, AI_NAMES[v.ai], v.ai_t, dist,
                      v.speed, v.set_speed, off,
                      math.degrees(V.angle_between(t.frame.fwd, V.mul(los, -1.0))),
                      self._turn_rate(v))

        if v.boss is not None:
            return self._boss_fire(v, t, dist)            # turrets: whatever bears
        aim = math.degrees(V.angle_between(v.frame.fwd, tr))
        if v.ai == AI_EXTEND:
            return                                       # running, not shooting
        for w in v.weapons:
            if w.tech.energy_weapon and dist <= LASER_RANGE and aim <= VEX_LASER_CONE_DEG:
                if self._fire(v, w):
                    w.cooldown = max(w.cooldown, VEX_LASER_COOLDOWN
                                     * (TRAINING_FIRE_SLOWDOWN if v.training else 1))
            elif (not w.tech.energy_weapon and not v.training and v.ai == AI_ATTACK
                  and VEX_ROCKET_MIN <= dist <= VEX_ROCKET_MAX
                  and aim <= ROCKET_LOCK_CONE_DEG):
                if self._fire(v, w):
                    w.cooldown = max(w.cooldown, VEX_ROCKET_COOLDOWN if v.boss is None
                                     else v.boss.rocket_cd)

    def _boss_fire(self, v: Ship, t: Ship, dist: float) -> None:
        """A boss fires every weapon whose mount bears on its target, nose
        or not and in any manoeuvre (its guns are all round it: there is no
        blind side to sit on); rockets within VEX_ROCKET_MIN..MAX."""
        for w in self.bearing(v, t):
            if w.tech.energy_weapon:
                if dist <= LASER_RANGE and self._fire(v, w):
                    w.cooldown = max(w.cooldown, VEX_LASER_COOLDOWN * v.boss.gun_cd)
            elif VEX_ROCKET_MIN <= dist <= VEX_ROCKET_MAX and self._fire(v, w):
                w.cooldown = max(w.cooldown, v.boss.rocket_cd)

    def _vex_mode(self, v: Ship, mode: int, ticks: int) -> None:
        v.ai, v.ai_t = mode, ticks

    def _vex_circle(self, v: Ship, los: V.Vec) -> None:
        """Circle the target about an axis across the line of sight, turning
        the way the ship already is (no reversal)."""
        axis = V.norm(V.cross(V.mul(los, -1.0), v.frame.fwd), v.frame.up)
        tilt = V.norm(V.cross(los, (self.rng.uniform(-1, 1), self.rng.uniform(-1, 1), 0.3)), axis)
        v.ai_axis = V.norm(V.add(V.mul(axis, 2.0), tilt), axis)
        self._vex_mode(v, AI_CIRCLE, ticks(5) + self.rng.randint(0, ticks(5)))

    def _vex_extend(self, v: Ship, los: V.Vec) -> None:
        """Break away from the target on a slant (not straight back past it)."""
        away = V.mul(los, -1.0)
        side = V.norm(V.cross(los, v.frame.up), v.frame.right)
        if V.dot(side, v.frame.fwd) < 0:
            side = V.mul(side, -1.0)                      # the side it is already heading
        v.ai_dir = V.norm(V.add(V.add(away, V.mul(side, 0.9)), V.mul(v.frame.fwd, 0.6)), away)
        if v.boss is not None and v.boss.wake and not v.ally:   # the way it leads: toward its star
            info = self.galaxy.sector(v.sx, v.sy)
            for i in info.hot:
                sun = V.norm(V.sub(self.body_pos(info, i), v.pos))
                if V.dot(sun, los) < 0.5:                 # (not through its target)
                    v.ai_dir = V.norm(V.add(v.ai_dir, sun), away)
        self._vex_mode(v, AI_EXTEND, ticks(7) + self.rng.randint(0, ticks(3)))   # ~1.5-2.5 km out

    def _steer(self, s: Ship, want: V.Vec) -> None:
        """Turn the nose toward a world direction at the ship's turn rate,
        banking into the turn (the top of the ship toward its centre), then
        thrust as usual."""
        rate = math.radians(self._turn_rate(s)) * self.dt
        b = s.frame.to_body(want)
        lat = math.hypot(b[1], b[2])
        if lat > 0.05 * max(abs(b[0]), 1e-6):
            bank = math.atan2(b[1], b[2])                 # from 'up' toward 'right'
            s.frame.roll(max(-rate * ROLL_FACTOR, min(rate * ROLL_FACTOR, bank)))
        s.frame.turn_toward(want, rate)
        self._thrust(s)

    def _step_vex_respawn(self, near: set[tuple[int, int]]) -> None:
        if not self.vex_timers:
            return
        alive: dict[tuple[int, int, int], int] = {}
        for s in self.ships.values():
            if s.garrison is not None:
                alive[s.garrison] = alive.get(s.garrison, 0) + 1
        for key in list(self.vex_timers):
            self.vex_timers[key] -= self.n
            if self.vex_timers[key] > 0 or (key in near and not self.galaxy.single):
                continue
            info = self.galaxy.sector(*key)
            missing = False
            for gi, g in enumerate(info.garrisons):
                have = alive.get((key[0], key[1], g.body), 0)
                # an emptied post gets its one Vex back; more come only as
                # reinforcements (_step_reinforce)
                want = min(1, g.count)
                if have < want and self.galaxy.single and self._player_within(
                        info.sx, info.sy, self.garrison_pos(info, g), VEX_RESPAWN_CLEAR):
                    missing = True           # one world: wait until nobody is near it
                    continue
                if have < want:
                    self._garrison_spawn(info, gi, have + self.ticks)
                    self.reinforce.setdefault((key[0], key[1], g.body),
                                              self.ticks + VEX_REINFORCE_TICKS)
            if missing:
                self.vex_timers[key] = VEX_RESPAWN_TICKS
            else:
                del self.vex_timers[key]

    def in_safe_zone(self, s: Ship) -> bool:
        """Docked, or within SAFE_ZONE of a Waypoint (the server's stations)."""
        if s.docked is not None:
            return True
        info = self.galaxy.sector(s.sx, s.sy)
        return any(V.length(self.rel_to(s, info.sx, info.sy, self.body_pos(info, k)))
                   <= b.radius + SAFE_ZONE for k, b in info.stations())

    def _no_combat(self, target: Ship, attacker: int) -> bool:
        """A Waypoint's no-combat zone: nothing in it is hurt by anyone (and
        nothing in it hurts anyone), but for training and practice drones,
        which are there to be fought."""
        a = self.ships.get(attacker)
        if a is None or target.training or target.practice or a.training or a.practice:
            return False                 # (no ship behind it: not combat)
        if a.spar and a.spar == target.id or target.spar and target.spar == a.id:
            return False                 # (agreed, and it does no harm: spar.py)
        return self.in_safe_zone(target) or self.in_safe_zone(a)

    def _player_within(self, sx: int, sy: int, pos: V.Vec, d: float) -> bool:
        return any(V.length(self.rel_to(p, sx, sy, pos)) <= d
                   for p in self.ships.values() if p.is_player and p.in_space)

    def _step_training(self) -> None:
        for pid in list(self.training_timers):
            self.training_timers[pid] -= self.n
            if self.training_timers[pid] > 0:
                continue
            del self.training_timers[pid]
            s = self.ships.get(pid)
            if s is not None and s.in_space and not any(
                    o.training and o.owner == pid for o in self.ships.values()):
                self._spawn_training(s)

    # ---- weapons
    def _weapon_ready(self, s: Ship, w: Weapon) -> bool:
        m = s.hull.modules[w.module_index]
        return (w.cooldown <= 0 and m.online and s.eff(System.WEAPONS) > 0.05
                and not s.blackout and not s.hull.sections[m.section].overheated)

    def _fire(self, s: Ship, w: Weapon, salvo: bool = False) -> bool:
        """One shot or round from w, the way its tech fires (tech.fire)."""
        if WK.silent(self, s) or not CL.may_fire(self, s):
            return False
        shot = s.aim = self._share(s, w) if s.extra else 0     # (one of those locked)
        try:
            if not w.tech.fire(self, s, w, salvo):
                return False
        finally:
            s.aim = 0
        w.last = shot
        CL.fired(self, s)                    # (a cloak drops as it fires)
        return True

    # ---- ammunition and cargo
    def _reload(self, s: Ship) -> None:
        """Cooldowns, and launchers pulling rounds up from the hold."""
        changed = False
        for w in s.weapons:
            if w.cooldown > 0:
                w.cooldown -= self.n
            item = w.ammo
            if item is None or w.mag >= w.tech.mag or s.cargo.get(item, 0) <= 0:
                w.reload = 0
                continue
            if not s.hull.modules[w.module_index].online:
                continue
            if w.reload <= 0:
                w.reload = w.tech.reload
            w.reload -= self.n
            if w.reload <= 0:
                w.reload = 0
                w.mag += 1
                s.cargo[item] -= 1
                if s.cargo[item] <= 0:
                    del s.cargo[item]
                changed = True
        if changed:
            self._cargo_changed(s)

    def hold_capacity(self, s: Ship) -> int:
        """kg the Cargo holds can carry: all not destroyed (a scrambled one keeps its load)."""
        return sum(int(m.tech.kg) for m in s.hull.modules if m.part in HOLDS and m.alive)

    def _cargo_changed(self, s: Ship) -> None:
        s.hull.volatile = any(ITEMS[i].explosive for i, n in s.cargo.items() if n > 0)
        st = self.players.get(s.id) if s.is_player else None
        if st is not None:
            st.cargo_dirty = True
            new = FB.learn(st, [i for i, n in s.cargo.items() if n > 0] + list(s.gas or ()))
            if ItemId.ELECTRUM_PLATE in new and s.cargo.get(ItemId.ELECTRUM):
                self.send(s.id, P.Msg(Channel.SYSTEM, "First electrum! A starbase's fabricator can make "
                                                      "electrum and neutronium plates for you now."))
            if ItemId.VOIDSTEEL_PLATE in new and s.cargo.get(ItemId.EXOTIC_PARTICLE):
                self.send(s.id, P.Msg(Channel.SYSTEM, "First exotic particle! A starbase's fabricator can "
                                                      "forge voidsteel plates for you now."))

    def _fit_cargo(self, s: Ship, sell: bool = False) -> None:
        """Cargo beyond what the working holds carry is lost (or, when
        commissioning a smaller hold, sold back to the yard)."""
        over = cargo_kg(s.cargo) - self.hold_capacity(s)
        if over <= 0:
            return
        lost: dict[int, int] = {}
        for item in sorted(s.cargo, key=lambda i: -ITEMS[i].mass_kg):
            while over > 0 and s.cargo.get(item, 0) > 0:
                s.cargo[item] -= 1
                lost[item] = lost.get(item, 0) + 1
                over -= ITEMS[item].mass_kg
            if s.cargo.get(item) == 0:
                del s.cargo[item]
        self._cargo_changed(s)
        what = ", ".join(amount(i, n) for i, n in lost.items())
        if sell:
            credit = int(sum(ITEMS[i].price * n for i, n in lost.items()) * REFUND_RATE)
            self.pay(s.id, credit, CreditReason.REFUND,
                     f"Hold too small: sold {what} for {credit} cr.")
        elif s.is_player:
            self.send(s.id, P.Msg(Channel.SYSTEM, f"Cargo hold lost: {what} destroyed."))

    def systems(self, pid: int, op: int = 0, section: int = 0, slot: int = 0,
                alloy: int = 0) -> P.Systems:
        """A SYSTEMS_OP (the ship's workshop), answered with SYSTEMS."""
        s = self.ships.get(pid)
        st = self.players.get(pid)
        if op in (WS.OP_PART, WS.OP_UPGRADE, WS.OP_LOAD):
            return WS.part_msg(self, pid, op, section, slot, alloy)
        if s is None or st is None or s.destroyed_ticks:
            return WS.systems_msg(self, pid, "No ship.")
        return WS.systems_msg(self, pid, WS.start(self, s, st, op, section, slot, alloy))

    def panel_ui(self, pid: int) -> PN.UiState:
        return PN._ui(self, pid)

    def panel_op(self, pid: int, msg: P.PanelOp | P.UiAck) -> P.Ui | None:
        """A key on a UI screen (panel.py), answered with UI."""
        if pid not in self.players:
            return None
        return PN.op(self, pid, msg)

    def market_msg(self, pid: int, text: str = "") -> P.Market:
        """What the docked station sells, and the hold's state."""
        s = self.ships.get(pid)
        st = self.players.get(pid)
        credits = st.credits if st else 0
        if s is None:
            return P.Market(0xFF, credits, 0, 0, [], text or "Not docked.")
        cap = self.hold_capacity(s)
        used = cargo_kg(s.cargo)
        if s.docked is None:                     # in space: just the hold (Systems [alpha])
            held = [P.MarketItem(it.id, it.name, it.mass_kg, 0, 0,
                                 min(0xFFFF, s.cargo[it.id]), 0, int(it.cat))
                    for it in ITEMS.values() if s.cargo.get(it.id, 0) > 0]
            held.sort(key=lambda r: r.cat)
            return P.Market(0xFF, credits, cap, used, held[:24], text or "Not docked.")
        rows = []
        for it in (i for i in ITEMS.values() if i.price):      # (not a mission's crates)
            room = (cap - used) // it.mass_kg + (int(GA.room(s) + 1e-6) if it.cat == ItemCat.GAS else 0)
            price = AD.item_price(st, it)
            rows.append(P.MarketItem(it.id, it.name, it.mass_kg, price,
                                     int(it.price * SELL_RATE), min(0xFFFF, s.cargo.get(it.id, 0)),
                                     max(0, min(0xFFFF, room, credits // price))
                                     if AD.sold(st, it) else 0, int(it.cat)))
        for part in STATION_MODULES:
            pt = PARTS[part]
            fits = fit_module(s.design, part) is not None
            rows.append(P.MarketItem(MODULE_ITEM | part, pt.name, min(0xFFFF, pt.mass * 1000),
                                     AD.part_price(st, part), int(pt.cost * SELL_RATE),
                                     s.design.count(part),
                                     1 if fits and credits >= AD.part_price(st, part) else 0, ItemCat.MODULES))
        booked = st is not None and st.practice is not None
        rows.append(P.MarketItem(PRACTICE_ITEM, "Practice drone", 0, 0, 0,
                                 1 if booked else 0, 0 if booked else 1, ItemCat.SERVICES))
        rows.sort(key=lambda r: r.cat)           # grouped: the Supplies screen heads each group
        return P.Market(s.docked & 0xFF, credits, cap, used, rows, text)

    def trade(self, pid: int, item: int, count: int) -> P.Market:
        """Buy (count > 0) or sell (count < 0) items at the docked station;
        count 0 just asks for the market. Answers with MARKET."""
        s = self.ships.get(pid)
        st = self.players.get(pid)
        if s is None or st is None or s.docked is None or s.destroyed_ticks:
            return self.market_msg(pid, "Dock at a station to trade.")
        if item == PRACTICE_ITEM and count:
            return self._book_practice(s, st, count > 0)
        if item & MODULE_ITEM and (item & ~MODULE_ITEM) in STATION_MODULES and count:
            return self._trade_module(s, st, item & ~MODULE_ITEM, count > 0)
        it = ITEMS.get(item)
        if count == 0 or it is None:
            return self.market_msg(pid, "" if count == 0 else "Not sold here.")
        name = it.name.lower()
        if count > 0 and not AD.sold(st, it):
            if it.id in OUTER_ITEMS:
                return self.market_msg(pid, f"Dock in ring {OUTER_ITEMS[it.id]} once first.")
            if it.id in ITEM_PRINTS:
                return self.market_msg(pid, "It takes a blueprint first.")
            if it.id == ItemId.ELECTRUM:
                return self.market_msg(pid, "Not sold: collect it.")
            return self.market_msg(pid, f"No {name} for sale: collect it." if it.cat == ItemCat.GAS
                                   else f"No {name}s for sale: salvage only.")
        if count > 0:
            tank = int(GA.room(s) + 1e-6) if it.cat == ItemCat.GAS else 0     # (gas goes there first)
            room = (self.hold_capacity(s) - cargo_kg(s.cargo)) // it.mass_kg + tank
            price = AD.item_price(st, it)
            n = min(count, room, st.credits // price)
            if n <= 0:
                why = ("Not enough credits." if st.credits < price else
                       "The tank is full." if it.cat == ItemCat.GAS and not self.hold_capacity(s) else
                       "No cargo hold." if self.hold_capacity(s) == 0 else "The hold is full.")
                return self.market_msg(pid, why)
            st.credits -= n * price
            st.credits_dirty = True
            into = min(n, tank)
            if into:
                GA.add(s, item, into)
            if n > into:
                s.cargo[item] = s.cargo.get(item, 0) + n - into
            self._cargo_changed(s)
            return self.market_msg(pid, f"Bought {amount(item, n)}: "
                                        f"{n * price} cr.")
        n = min(-count, s.cargo.get(item, 0))
        if n <= 0:
            return self.market_msg(pid, f"No {name}{'' if it.cat == ItemCat.GAS else 's'} in the hold.")
        s.cargo[item] -= n
        if s.cargo[item] == 0:
            del s.cargo[item]
        gain = n * int(it.price * SELL_RATE)
        st.credits += gain
        st.credits_dirty = True
        self._cargo_changed(s)
        return self.market_msg(pid, f"Sold {amount(item, n)}: {gain} cr.")

    def _book_practice(self, s: Ship, st: PlayerState, book: bool) -> P.Market:
        """Book (or cancel) a practice drone: free; it launches once the
        pilot is clear of the station."""
        if book:
            if st.practice is not None:
                return self.market_msg(s.id, "A practice drone is already booked.")
            st.practice = Practice()
            return self.market_msg(s.id, "Practice drone booked.")       # <= 40 chars: one line
        if st.practice is None:
            return self.market_msg(s.id, "No practice drone booked.")
        self._end_practice(s.id, "cancelled")
        return self.market_msg(s.id, "Practice drone cancelled.")

    def _trade_module(self, s: Ship, st: PlayerState, part: int, buy: bool) -> P.Market:
        """Fit one module into a free slot (buy) or take one out (sell)."""
        pt = PARTS[part]
        name = pt.name.lower()
        if buy:
            d = fit_module(s.design, part)
            if d is None:
                return self.market_msg(s.id, "No free slot: refit [window].")
            price = AD.part_price(st, part)
            if st.credits < price:
                return self.market_msg(s.id, "Not enough credits.")
            st.credits -= price
            text = f"Fitted a {name}: {price} cr."
        else:
            d = remove_module(s.design, part)
            if d is None:
                return self.market_msg(s.id, f"No {name} fitted.")
            st.credits += int(pt.cost * SELL_RATE)
            text = f"Removed a {name}: {int(pt.cost * SELL_RATE)} cr."
        try:
            validate(d)
        except DesignError as e:
            return self.market_msg(s.id, str(e)[:60])
        st.credits_dirty = True
        st.design_dirty = True
        self.refit(s.id, d)
        return self.market_msg(s.id, text)

    # ---- fights (see fights.py)
    def _foe_name(self, o: Ship | None) -> str:
        if o is None:
            return "unknown"
        if o.practice:
            return "practice drone"
        if o.training:
            return "Vex drone"
        return o.clan if o.kind == HOSTILE else "player"

    def _fight_of(self, s: Ship) -> Fight | None:
        """The pilot's fight under way, started now if there is none."""
        st = self.players.get(s.id) if s.is_player else None
        if st is None:
            return None
        if st.fight is None:
            weapons: dict[str, int] = {}
            for w in s.weapons:
                weapons[PARTS[w.part].name] = weapons.get(PARTS[w.part].name, 0) + 1
            design = FRAMES[s.design.frame].name + ":" + "+".join(
                f"{n}x{k}" if n > 1 else k for k, n in sorted(weapons.items()))
            st.fight = Fight(self.ticks, self.ticks, design,
                             practice=s.spar != 0 or st.practice is not None and st.practice.state == "active")
        return st.fight

    def _fight_shot(self, s: Ship, part: int) -> None:
        f = self._fight_of(s)
        if f is not None:
            f.shot(PARTS[part].name, self.ticks)

    def _fight_hit(self, target: Ship, attacker: int, weapon: str, amount: float) -> None:
        a = self.ships.get(attacker)
        if a is not None and a.is_player and a is not target:
            f = self._fight_of(a)
            if f is not None:
                f.hit(weapon or "unknown", amount, self._foe_name(target), self.ticks)
        if target.is_player and (a is None or a is not target):
            f = self._fight_of(target)
            if f is not None:
                f.took(amount, self._foe_name(a), self.ticks)

    def end_fight(self, pid: int, outcome: str, tell: bool = True) -> None:
        """Close the pilot's fight: a summary to them, a line to the log."""
        st = self.players.get(pid)
        if st is None or st.fight is None:
            return
        f, st.fight = st.fight, None
        log.info("%s", f.log_line(st.name, outcome, P.TICK_RATE))
        if tell:
            self.send(pid, P.Msg(Channel.SYSTEM, f.summary(P.TICK_RATE)))

    def engaged(self, pid: int) -> bool:
        """Is something still out to fight this pilot within their sensor range
        (as far as ships show: detect_range), both in space? However long nobody
        has fired, the fight is on. A hidden one counts. Drones don't."""
        s = self.ships.get(pid)
        if s is None or not s.in_space or s.docked is not None:
            return False
        reach = self.detect_range(s)
        return any(o is not s and o.in_space and o.docked is None and not o.practice
                   and not o.training and self.disposition(s, o) == HOSTILE
                   and self.near(s, o.sx, o.sy) and self.dist(s, o) <= (
                       reach if o.kind != STARBASE else EG.BASE_SEES)
                   for o in self.ships.values())

    def firing_solution(self, s: Ship) -> bool:
        """True if the selected weapon group would hit or lock now: an energy
        weapon with a locked target in its arc and range, a launcher with a
        hostile in its arc and lock range."""
        if not s.weapons or WK.silent(self, s) or s.destroyed or s.docked is not None or s.weapon_none:
            return False
        if s.extra:                          # (they all fire, whatever is selected)
            return bool(self.bearing_any(s))
        part = s.weapons[s.weapon_sel % len(s.weapons)].part
        locks = self.locks(s)
        for w in s.weapons:
            if w.part != part:
                continue
            if w.tech.energy_weapon:
                if any(A.can_engage(self, s, w, t) for t in locks):
                    return True
            elif any(A.can_engage(self, s, w, o) for o in self.ships.values() if o is not s):
                return True
        return False

    def _step_incoming(self) -> None:
        """An alert when a round homing on a pilot comes within reach."""
        for r in self.rockets.values():
            if r.warned or r.target not in self.players:
                continue
            t = self.ships.get(r.target)
            if t is None or not t.in_space or not self.near(r, t.sx, t.sy):
                continue
            d = V.length(self.rel(r, t))
            if d > INCOMING_RANGE:
                continue
            r.warned = True
            st = self.players[r.target]
            if self.ticks - st.last_incoming < INCOMING_GAP:
                continue
            st.last_incoming = self.ticks
            name = ITEMS[r.spec.item].name.lower() if r.spec.item in ITEMS else "round"
            self.send(t.id, P.Msg(Channel.ALERT, f"Incoming {name}, {d / 1000:.1f} km!"))

    # ---- practice drones
    def _step_practice(self, pid: int, st: PlayerState) -> None:
        pr = st.practice
        s = self.ships.get(pid)
        if s is None:
            return
        if pr.state == "armed":
            if (s.in_space and s.docked is None and s.dock_req is None and not s.destroyed
                    and not s.warp and self._clear_of_stations(s, PRACTICE_CLEAR)):
                self._start_practice(s, st)
            return
        d = self.ships.get(pr.drone)
        if d is None:
            self._end_practice(pid, "lost contact")
        elif s.docked is not None:
            self._end_practice(pid, "docked")
        elif s.warp or not self.near(s, d.sx, d.sy) or self.dist(s, d) > PRACTICE_LEASH:
            self._end_practice(pid, "left")
        elif self.ticks - max(pr.start, st.fight.last if st.fight else 0) > PRACTICE_QUIET:
            self._end_practice(pid, "recalled")

    def _clear_of_stations(self, s: Ship, margin: float) -> bool:
        info = self.galaxy.sector(s.sx, s.sy)
        return all(V.length(self.rel_to(s, info.sx, info.sy, self.body_pos(info, k)))
                   > b.radius + margin for k, b in info.stations())

    def _start_practice(self, s: Ship, st: PlayerState) -> None:
        if st.fight is not None:
            self.end_fight(s.id, "quiet")
        pr = st.practice
        pr.snapshot = (copy.deepcopy(s.hull), s.shield, s.capacitor,
                       copy.deepcopy(s.weapons), dict(s.cargo))
        ahead = V.add(s.pos, V.mul(s.frame.right, TRAINING_DISTANCE * 0.15))
        ahead = V.add(ahead, V.mul(s.frame.fwd, TRAINING_DISTANCE * 0.95))
        d = self.spawn_vex(s.sx, s.sy, V.add(ahead, V.mul(s.frame.up, 150.0)), training=True)
        d.practice = True
        d.owner = s.id
        d.hostile.add(s.id)
        d.frame = V.Frame(V.sub(s.pos, d.pos))
        pr.state, pr.drone, pr.start = "active", d.id, self.ticks
        s.target = d.id
        self.send(s.id, P.Msg(Channel.HAIL, "Practice drone launched ahead, locked as your "
                              "target. Weapons free: your ship is restored afterwards."))

    def _end_practice(self, pid: int, outcome: str, restore: bool = True) -> None:
        st = self.players.get(pid)
        if st is None or st.practice is None:
            return
        pr, st.practice = st.practice, None
        d = self.ships.get(pr.drone) if pr.drone else None
        if d is not None and d.practice:
            del self.ships[d.id]
            for o in self.ships.values():
                if o.target == d.id:
                    o.target = 0
        s = self.ships.get(pid)
        if restore and pr.snapshot is not None and s is not None:
            hull, shield, cap, weapons, cargo = pr.snapshot
            s.hull, s.shield, s.capacitor, s.weapons = hull, shield, cap, weapons
            if s.cargo != cargo:
                s.cargo.clear()                  # (the same dict as the PlayerState's)
                s.cargo.update(cargo)
                self._cargo_changed(s)
        if pr.state != "active":
            return
        if st.fight is not None:
            self.end_fight(pid, outcome)
        why = {"won": "Practice won: drone destroyed.",
               "lost": "Practice lost: the drone beat you.",
               "docked": "Practice ended: you docked.",
               "left": "Practice ended: you left the drone behind.",
               "recalled": "Practice ended: the drone was recalled (no fighting for 60 s).",
               "cancelled": "Practice cancelled.",
               "interrupted": "Practice ended: another ship joined in."}.get(
            outcome, "Practice ended.")
        if restore:
            why += " Ship restored."
        self.send(pid, P.Msg(Channel.HAIL, why))

    def _hostile_to(self, a: Ship, b: Ship) -> bool:
        """Vex and players fight; with PvP on, players fight each other too.
        A player station: anyone not its owner or a member may attack it; it
        shoots back at those who did (stations.py). The Vex leave it be."""
        if a is b:
            return False
        if b.fragment:
            if a.kind == STARBASE:
                st = self.station_ships.get(a.id)
                return st is not None and not st.faction and st.opened
            return a.is_player or bool(a.ally)
        if a.fragment:
            return False
        if a.spar and a.spar == b.id:
            return True
        if (got := self.treaties.fight(a, b)) is not None:
            return got and not self.fair.blocked(TY.side(a), TY.side(b))
        if a.is_player and b.is_player and self.fair.blocked(a.id, b.id):
            return False
        if a.kind == STARBASE:
            st = self.station_ships.get(a.id)
            return st is not None and (b.is_player or b.ally or b.raid == st.id) and SN.is_foe(self, st, b.id)
        if b.kind == STARBASE:
            st = self.station_ships.get(b.id)
            return st is not None and (not SN.friend_of(self, st, TY.side(a)) if TY.side(a) else a.raid == st.id)
        return self._hostile_kind(a.kind, b)

    def _hostile_kind(self, kind: int, b: Ship) -> bool:
        return kind != b.kind or (self.pvp and kind == PLAYER and b.is_player)

    def _round_meets(self, r: Rocket, o: Ship) -> bool:
        """Does a round go off at o? Not at its own side."""
        if o.spar and o.spar == r.owner:
            return True
        if r.faction == STARBASE:            # a station's: only at those it fights
            own = self.ships.get(r.owner)
            return o.id == r.target if own is None else self._hostile_to(own, o)
        if not (r.side or o.ally):
            return self._hostile_kind(r.faction, o)
        ours, theirs = r.side or (r.owner if r.faction == PLAYER else 0), TY.side(o)
        return ours != theirs and (self.pvp or not (ours and theirs))

    def _muzzle(self, s: Ship, section: int) -> V.Vec:
        """Where a weapon in `section` fires from: the nose, or out on the
        flank / spine / belly it is mounted on."""
        f, r = s.frame, s.radius
        side = {SEC_PORT: V.mul(f.right, -0.55 * r), SEC_STBD: V.mul(f.right, 0.55 * r),
                SEC_DORSAL: V.mul(f.up, 0.35 * r), SEC_VENTRAL: V.mul(f.up, -0.35 * r)}
        off = V.mul(f.fwd, r if section == SEC_FORE else 0.35 * r)
        return V.add(s.pos, V.add(off, side.get(section, V.ZERO)))

    def _fire_laser(self, s: Ship, section: int = SEC_FORE, spec: Emitter = _PULSE) -> None:
        """A bolt from the mount in `section` (no cooldown, energy or heat:
        tests and tools; weapons fire through their tech)."""
        A.emit_bolt(self, s, section, spec, "laser")

    def _gimbal_target(self, s: Ship, reach: float = LASER_RANGE) -> Ship | None:
        """The selected target, if the laser mounts can swivel onto it."""
        t = self.ships.get(s.target)
        if t is None or not t.in_space or not self._hostile_to(s, t) \
                or not self.near(s, t.sx, t.sy):
            return None
        rel = self.rel(s, t)
        d = V.length(rel)
        if d > reach or V.dot(rel, s.frame.fwd) <= 0:
            return None
        cone = LASER_GIMBAL_DEG + math.degrees(math.atan2(t.radius, d))
        return t if math.degrees(V.angle_between(s.frame.fwd, rel)) <= cone else None

    @staticmethod
    def _lead_dir(rel: V.Vec, tvel: V.Vec, speed: float) -> V.Vec:
        """Direction to fire a bolt (world speed `speed`) from where `rel`
        is measured so it meets a target moving at `tvel`."""
        p = rel
        for _ in range(3):                       # time of flight, refined
            p = V.add(rel, V.mul(tvel, V.length(p) / speed))
        return V.norm(p, V.norm(rel))

    def _step_bolts(self) -> None:
        turn = math.radians(BOLT_TRACK_DEG_S) * self.dt
        for b in list(self.bolts.values()):
            if b.id not in self.bolts:       # (an earlier hit ended a test: drill.py)
                continue
            if b.round and PD.fly(self, b):
                continue
            step = b.spec.speed * self.dt
            t = self.ships.get(b.target) if b.target else None
            if t is not None and t.in_space and self.near(b, t.sx, t.sy):
                rel = self.rel(b, t)
                # this tick's bolt motion relative to the target: a hit if
                # that segment passes through the ship
                vel = t.seen_vel if b.wake else t.vel
                move = V.sub(V.mul(b.dir, step), V.mul(vel, self.dt))
                if _seg_dist(rel, V.ZERO, move) <= t.radius + BOLT_HIT_PAD:
                    del self.bolts[b.id]
                    hit = V.add(b.pos, V.add(rel, b.offset))
                    rep = b.spec.hit(self, t, V.mul(b.dir, -1.0), b.spec, b.amount, b.owner,
                                     b.name)
                    self._effect(b.sx, b.sy, hit, FX.SPARK, SPARK_M, rep, vel, t.id, wake=b.wake,
                                 way=V.norm(V.sub(V.mul(vel, self.dt), V.mul(b.dir, step))))
                    continue
                if V.dot(rel, b.dir) > 0:            # still ahead: bend toward the lead
                    want = self._lead_dir(rel, vel, b.spec.speed)
                    f = V.Frame(b.dir)
                    f.turn_toward(want, turn)
                    b.dir = f.fwd
                else:
                    b.target = 0                     # went past: a miss
            elif b.target:
                b.target = 0                    # target gone: flies on and fades
            b.pos = V.add(b.pos, V.mul(b.dir, step))
            b.travelled += step
            self._wrap(b)
            if b.travelled > b.spec.range * 1.2:
                del self.bolts[b.id]

    def _effect(self, sx: int, sy: int, pos: V.Vec, kind: int, size: float,
                rep: HitReport | None = None, vel: V.Vec = V.ZERO, on: int = 0,
                victim: int = 0, by: int = 0, wake: int = 0, way: V.Vec | None = None) -> None:
        shield = rep is not None and bool(rep.flags & DK_SHIELDED)
        self.effects.append(Effect(self._alloc_id(), sx, sy, pos, kind, size, shield, vel, on,
                                   victim=victim, by=by, ref=self.frame_at(sx, sy, pos)
                                   if self.galaxy.valid(sx, sy) else -1, wake=wake, way=way))

    def _launch_rocket(self, s: Ship, spec: Munition = _POD, section: int = SEC_FORE,
                       arc: float | None = None) -> Rocket:
        """A round out of the mount in `section` (tests and tools; launchers
        fire through their tech)."""
        if arc is None:
            arc = LAUNCHERS[PartId.ROCKET_POD].arc
        return A.launch_round(self, s, section, arc, spec)

    def _came_from(self, r: Rocket, o: Ship, step: V.Vec) -> V.Vec:
        """The direction (from o's middle) that r reached o from, at the end of a
        `step` in which o moved too: where it came within its fuse of the hull."""
        end = V.mul(self.rel(r, o), -1.0)
        move = V.sub(step, V.mul(o.seen_vel if r.wake else o.vel, self.dt))
        start = V.sub(end, move)
        a, b = V.dot(move, move), V.dot(start, move)
        c = V.dot(start, start) - (o.radius + r.spec.fuse) ** 2
        t = 0.0
        if c > 0 and a > 0:
            under = b * b - a * c
            t = min(1.0, max(0.0, (-b - math.sqrt(under)) / a if under > 0 else -b / a))
        return V.norm(V.add(start, V.mul(move, t)), V.mul(V.norm(move), -1.0))

    @staticmethod
    def _voidsteel_share(s: Ship) -> float:
        """Fraction (0..1) of a ship's hull and installed parts made from Voidsteel."""
        d = s.design
        if d.hull_alloy != Alloy.VOIDSTEEL and d.alloys is None:
            return 0.0
        hull_w = 0.5 if d.hull_alloy == Alloy.VOIDSTEEL else 0.0
        total = sum(1 for row in d.slots for p in row if p)
        if total <= 0:
            return hull_w
        void_parts = sum(1 for sec, row in enumerate(d.slots) for sl, p in enumerate(row)
                         if p and d.alloy(sec, sl) == Alloy.VOIDSTEEL)
        return hull_w + 0.5 * (void_parts / total)

    def _step_rockets(self) -> None:
        targets = None
        if len(self.rockets) > 1 and len(self.ships) >= MIN_ENTITIES:
            targets = SpatialIndex(self.ships.values())
            max_radius = max(o.radius for o in targets.items)
        for r in list(self.rockets.values()):
            if r.id not in self.rockets:
                continue
            t = self.ships.get(r.target)
            fwd = V.norm(V.sub(r.vel, r.base_vel))
            if r.fuel > 0:
                r.fuel -= self.n
                if t is not None and t.cloaked and (
                        (by := self.ships.get(r.owner)) is None or not CL.sees(by, t)):
                    t, r.target = None, 0           # it has lost it: straight on
                if t is not None and t.in_space and self.near(r, t.sx, t.sy):
                    # pure pursuit with a turn-rate limit
                    # (at where t was when r was here: ships have moved this step already,
                    # and a fast one by more than its own length)
                    want = V.sub(self.rel(r, t), V.mul(t.seen_vel if r.wake else t.vel, self.dt))
                    # Voidsteel plating has a small chance to disrupt incoming homing guidance
                    vs = self._voidsteel_share(t)
                    if vs > 0.0 and self.rng.random() < 0.04 * vs:
                        wf = V.Frame(V.norm(want, fwd))
                        wf.pitch(self.rng.uniform(-0.85, 0.85))
                        wf.yaw(self.rng.uniform(-0.85, 0.85))
                        want = wf.fwd
                    f = V.Frame(fwd)
                    f.turn_toward(want, math.radians(r.spec.turn) * self.dt)
                    fwd = f.fwd
                rel_speed = min(r.spec.max_speed, V.length(V.sub(r.vel, r.base_vel))
                                + r.spec.accel * self.dt)
                r.vel = V.add(r.base_vel, V.mul(fwd, rel_speed))
            p0 = r.pos
            if self.every(TRAIL_EVERY) or not r.trail:
                r.trail = (r.trail + [(r.sx, r.sy, p0)])[-ROCKET_TRAIL:]
            step = V.mul(r.vel, self.dt)
            dx, dy, dz = abs(step[0]), abs(step[1]), abs(step[2])
            r.ttl -= self.n
            hit = None
            candidates = self.ships.values()
            if targets is not None:
                candidates = targets.query(r, V.length(step) + max_radius + r.spec.fuse)
            for o in candidates:
                if (o.id == r.owner or not self._round_meets(r, o)
                        or o.kind == STARBASE and r.faction == HOSTILE and r.target != o.id
                        or not o.in_space or not self.near(r, o.sx, o.sy)):
                    continue
                # in the rocket's frame: segment 0 -> step against the ship
                rel = self.rel(r, o)
                radius = o.radius + r.spec.fuse
                # Reject ships outside the swept bounds before projecting
                # onto the segment. Keep the exact test at the boundary.
                if (abs(rel[0]) - dx > radius or abs(rel[1]) - dy > radius
                        or abs(rel[2]) - dz > radius):
                    continue
                if _seg_dist(rel, V.ZERO, step) <= radius:
                    hit = o
                    break
            r.pos = V.add(p0, step)
            if hit is not None:
                way = self._came_from(r, hit, step)
                del self.rockets[r.id]
                rep = r.spec.hit(self, hit, way, r.spec, 1.0, r.owner, r.name)     # (not where it is now: past it)
                # Damage may remove ships or spawn replacements.
                targets = None
                self._effect(r.sx, r.sy, r.pos, FX.BLAST, r.spec.blast, rep,
                             hit.seen_vel if r.wake else hit.vel, hit.id, wake=r.wake, way=way)
                continue
            self._wrap(r)
            if r.ttl <= 0:
                del self.rockets[r.id]
                self._effect(r.sx, r.sy, r.pos, FX.BLAST, r.spec.blast * 0.7, wake=r.wake)

    def damage(self, target: Ship, from_world: V.Vec, dmg: Damage, attacker: int,
               weapon: str = "", pierce: float = 0.0, jolt: float = 0.0) -> HitReport | None:
        """Apply a damage packet arriving from world direction from_world
        (target -> source). Shields soak it first, except the `pierce`
        fraction; `jolt` then goes straight into the struck section's
        modules (a disruptor). `weapon`: what fired it (fight statistics)."""
        if not target.in_space:
            return None
        if self.drills.hurt(target, attacker):
            return None                  # (a test of a station's defenses is its own affair)
        if attacker != target.id and self.treaties.spared(target, attacker):
            return None
        if attacker != target.id and self._no_combat(target, attacker):
            if attacker in self.players and \
                    self.ticks - self.safe_warned.get(attacker, -10_000) >= ticks(5):
                self.safe_warned[attacker] = self.ticks
                self.send(attacker, P.Msg(Channel.HAIL, "Waypoint control: no fighting "
                                          f"within {SAFE_ZONE / 1000:.0f} km of the station."))
            return None
        if target.kind == STARBASE and not SN.attacked(self, target, attacker):
            return None                  # its owner's or a member's: friendly fire does nothing
        if self.spars.hurt(target, attacker):
            return None                  # the rest of a spar that is over
        spar = target.spar != 0 and target.spar == attacker
        by = self.ships.get(attacker)
        who = TY.side(by) if by is not None else attacker    # (what an ally does its pilot answers for)
        if who in self.players and not spar and self.fair.shields(target, who):
            return None
        if target.is_player and self.station_ships and not spar:
            SN.defended(self, attacker, target.id)
        if by is not None and by.might != 1.0:
            dmg, jolt = dmg.scaled(by.might), jolt * by.might
        if target.fragment:
            target.last_hit = self.ticks
            if attacker in self.players and attacker != target.id:
                self.players[attacker].combat["hits"] += 1
            rep = self.novae.apply_damage(target, dmg, attacker, jolt)
            if rep is not None:
                self._after_damage(target, rep, attacker)
            return rep
        body = target.frame.to_body(from_world)
        sec, aim, spare = self.tempers.aimed(by, target, body, section_hit(body))
        target.last_hit = self.ticks
        if target.is_player and who in self.players and who != target.id \
                and dmg.total > 0 and not spar:
            self.duels.hit(who, target.id)
        if not spar:
            self._provoked(target, attacker)
        if attacker in self.players and attacker != target.id:
            self.players[attacker].combat["hits"] += 1
        if target.is_player and target.id in self.players:
            self.players[target.id].combat["hit_by"] += 1
        target.shield_cd = SHIELD_DELAY
        shielded = 0
        total = dmg.total
        self._fight_hit(target, attacker, weapon, total)
        if target.boss is not None and total > 0 and attacker in self.players:
            target.fought.add(self.players[attacker].name.lower())
        facet = target.facet_for(body)
        charge = target.facets.get(facet, 0.0) if facet is not None else 0.0
        if charge > 0 and total > 0:
            soak = min(charge, total * (1.0 - pierce))
            target.facets[facet] = charge - soak
            dmg = dmg.scaled((total - soak) / total)
            shielded = DK_SHIELDED
        if dmg.total <= 1e-9:
            rep = HitReport(sec, dmg.flags | shielded)
        else:
            rep = target.hull.apply(sec, dmg, aim, spare)
            rep.flags |= shielded
        if by is not None and by.boss is not None and by.boss.bite and aim & by.boss.aim and not target.hull.dead:
            target.hull.bite(sec, aim, total * by.boss.bite * by.might, rep)
        if jolt > 0 and not target.hull.dead:
            target.hull.jolt(sec, jolt, rep)
        self._after_damage(target, rep, attacker)
        return rep

    def _provoked(self, target: Ship, attacker: int) -> None:
        """A player hit `target`: a Vex (and its mates close by) turns on
        them; a player remembers who shot at them (CONTACTS shows them as
        hostile for a while)."""
        a = self.ships.get(attacker)
        if a is None or not TY.side(a) or attacker == target.id:
            return
        if TY.side(target):
            st = self.players.get(TY.side(target))
            if st is not None:
                st.attacked_by[attacker] = self.ticks
            return
        if a.ally:                           # what an ally does its pilot answers for
            attacker = a.ally
            if (a := self.ships.get(attacker)) is None:
                return
        if target.kind != HOSTILE:
            return
        if self.tempers.provoked(attacker, target):
            return
        self.treaties.provoked(attacker, target)
        for v in self.ships.values():
            if v.kind == HOSTILE and not v.destroyed and not v.ally and attacker not in v.hostile and (
                    v is target or (self.near(v, target.sx, target.sy)
                                    and self.dist(v, target) <= VEX_CALL_R)):
                self._vex_turn_hostile(v, a)

    def _after_damage(self, target: Ship, rep: HitReport, attacker: int | None) -> None:
        if attacker is not None:
            self.broadcast_near(target, P.Event(
                EventKind.HIT, target.id, (rep.flags << 8) | rep.section))
            if attacker in self.players and attacker != target.id:
                self.send(attacker, P.Event(EventKind.HIT_DEALT, target.id,
                                            (rep.flags << 8) | rep.section))
        if target.is_player:
            for m in rep.lost:
                self.send(target.id, P.Msg(
                    Channel.SYSTEM, f"{PARTS[m.part].name} ({SECTION_NAMES[m.section]}) "
                                    f"{'exploded' if getattr(m.tech, 'blast', 0.0) else 'offline'}!"))
            if rep.scrambled:
                names = Counter(PARTS[m.part].name for m in rep.scrambled)
                text = "Scrambled: " + ", ".join(f"{k} x{n}" if n > 1 else k for k, n in names.items())
                self.send(target.id, P.Msg(Channel.ALERT, text if len(text) <= 90 else
                                           f"Scrambled: {len(rep.scrambled)} modules offline!"))
                if any(m.part == PartId.BRIDGE for m in rep.scrambled):
                    target.target = 0                # (it has to find it again)
        if target.hull.dead and target.id in self.ships and not target.destroyed_ticks:
            st = self.players.get(target.id) if target.is_player else None
            if st is not None and st.practice is not None and st.practice.state == "active":
                if attacker == st.practice.drone:
                    self._end_practice(target.id, "lost")   # beaten: put back, not destroyed
                    return
                self._end_practice(target.id, "interrupted", restore=False)
            if target.kind == STARBASE and self.drills.fell(target):
                return
            self._destroy(target, attacker or 0)

    @staticmethod
    def _wreck(s: Ship) -> None:
        """A pilot's ship is gone, until it respawns."""
        s.destroyed_ticks = RESPAWN_TICKS
        s.vel = s.fall = V.ZERO
        s.set_speed = 0.0
        s.warp = False
        s.course = None
        s.docked, s.berth = None, 0
        s.orbit = None
        s.dock_req = None

    def _destroy(self, target: Ship, killer: int) -> None:
        if target.is_player and self.drills.beaten(target):
            return
        by = self.ships.get(killer)
        if by is not None and by.ally:       # an ally's kills are its pilot's
            killer = by.ally
        if not target.claimed:               # (nothing gets out of a black hole, not even that)
            self._effect(target.sx, target.sy, target.pos, FX.DEATH,
                         target.radius * DEATH_SCALE, vel=target.seen_vel, victim=target.id, by=killer,
                         wake=target.wake)
        self.broadcast_near(target, P.Event(EventKind.DESTROYED, target.id, killer & 0xFFFF))
        if target.kind == STARBASE:
            SN.destroyed(self, target, killer)
            return
        if target.spar:                      # beaten in a spar: nothing is lost
            self._wreck(target)
            self.spars.beaten(target)
            return
        if killer in self.players and killer != target.id:
            self.players[killer].combat["kills"] += 1
            f = self.players[killer].fight
            if f is not None:
                f.kills += 1
        if target.is_player and target.id in self.players:
            self.players[target.id].combat["deaths"] += 1
            if self.players[target.id].fight is not None:
                self.players[target.id].fight.deaths += 1
                self.end_fight(target.id, "lost")
        if target.is_player:
            self.duels.down(target.id, killer)
            self._wreck(target)
            p = self.players.get(target.id)
            if p is not None and p.blueprints:   # and so do its blueprints
                self.send(target.id, P.Msg(Channel.ALERT, f"Blueprints lost with the ship: "
                                                          f"{self._part_names(p.blueprints)}."))
                p.blueprints = set()
                p.record_dirty = True
            if target.cargo:
                target.cargo.clear()             # the hold goes down with the ship
                self._cargo_changed(target)
            self.send(target.id, P.Msg(Channel.SYSTEM,
                                       f"Ship lost: {target.hull.cause}. Insurance "
                                       f"covers a new one."))
            self.errands.pilot_down(target.id)
            return
        del self.ships[target.id]
        CL.forget(self, target.id)
        for s in self.ships.values():
            if s.target == target.id:
                s.target = 0
        if target.errand and self.errands.down(target):
            return
        if target.ally:
            self.treaties.lost(target)
            return
        if target.practice:
            if target.owner in self.players:
                self._end_practice(target.owner, "won")
            return
        if target.training:
            owner = target.owner if target.owner in self.ships else None
            if owner is not None:
                self.training_timers[owner] = TRAINING_RESPAWN_TICKS
                self.send(owner, P.Msg(Channel.HAIL, "Waypoint control: drone down. "
                                       "Next one in 20 s."))
            return
        if target.boss is not None:
            self._boss_down(target, killer)
            return
        key = (target.sx, target.sy)
        if target.garrison is not None:
            key = (target.garrison[0], target.garrison[1])
            self.vex_timers.setdefault(key, VEX_RESPAWN_TICKS)
            # one down: the post may call another in (at the smaller count's odds)
            self.reinforce.setdefault(target.garrison, self.ticks + VEX_REINFORCE_TICKS)
        if killer in self.players and not target.unpaid:
            amount = round((BOUNTY + self.rng.randint(-BOUNTY_SPREAD, BOUNTY_SPREAD)) * target.level
                           * ring_pay(target.sx, target.sy))
            got = self._salvage(killer, target.sx, target.sy, target.level)
            self.pay(killer, amount, CreditReason.BOUNTY,
                     f"{target.name} destroyed: {amount} cr{got}.")
            self._credit_kill(killer, target)
            self.errands.killed(killer, target)

    def _boss_down(self, v: Ship, killer: int) -> None:
        """A boss destroyed: back in BOSS_RESPAWN_TICKS; its bounty and its
        plates to the pilot who did it, and word to every pilot."""
        boss = v.boss
        self.bosses.pop(boss.key, None)
        self.boss_back[boss.key] = self.ticks + BOSS_RESPAWN_TICKS
        self._boss_feat(v, killer)
        st = self.players.get(killer)
        if st is not None:
            self.news.post(f"{st.name} destroyed the {boss.name} in sector {v.sx},{v.sy}.", "boss")
            self._boss_spoils(v, killer, st)
        if boss.key == RE.KEY:
            self.endgame.relic_fell(st.name if st is not None else "")

    def _boss_spoils(self, v: Ship, killer: int, st: PlayerState) -> None:
        boss = v.boss
        s = self.ships.get(killer)
        got = []
        if s is not None:
            for alloy, n in boss.salvage:
                item = ALLOYS[alloy].item
                fit = max(0, min(n, (self.hold_capacity(s) - cargo_kg(s.cargo))
                                 // ITEMS[item].mass_kg))
                if fit:
                    s.cargo[item] = s.cargo.get(item, 0) + fit
                    got.append(f"{fit} {ALLOYS[alloy].name.lower()}")
            if got:
                self._cargo_changed(s)
        amount = round(boss.bounty * ring_pay(v.sx, v.sy))
        self.pay(killer, amount, CreditReason.BOUNTY,
                 f"{boss.name} destroyed: {amount} cr"
                 + (", salvaged " + " and ".join(got) + " plates" if got else "") + ".")
        self._credit_kill(killer, v)
        new = set(boss.drops) - set(self.shared.parts) - st.blueprints
        if new and s is not None and not s.destroyed:
            st.blueprints |= new
            st.record_dirty = True
            self.send(killer, P.Msg(Channel.ALERT, f"Blueprints recovered: {self._part_names(new)}. "
                                                   f"Get them to a Waypoint or your own station!"))
        for pid in self.players:
            if pid != killer:
                self.send(pid, P.Msg(Channel.SYSTEM, f"{st.name} destroyed the {boss.name}."))
        log.info("boss %s destroyed by %s", boss.name, st.name)

    def _salvage(self, pid: int, sx: int, sy: int, level: float = 1.0) -> str:
        """Alloy plates from a Vex wreck into the killer's hold, as far as it
        has room (more from a stronger Vex: counts times its level, the
        titanium and durasteel chances too). Returns the text for the kill message."""
        s = self.ships.get(pid)
        if s is None:
            return ""
        found, left = [], 0
        for alloy, chance, lo, hi in _vex_salvage(ring_of(sx, sy)):
            if alloy == Alloy.TITANIUM:
                chance = min(0.75, chance * level)
            elif alloy == Alloy.DURASTEEL:
                chance = min(0.50, chance * level)
            if self.rng.random() >= chance:
                continue
            n = max(1, round(self.rng.randint(lo, hi) * level))
            item = ALLOYS[alloy].item
            fit = min(n, (self.hold_capacity(s) - cargo_kg(s.cargo)) // ITEMS[item].mass_kg)
            if fit > 0:
                s.cargo[item] = s.cargo.get(item, 0) + fit
                found.append(f"{fit} {ALLOYS[alloy].name.lower()}")
            left += n - max(0, fit)
        if found:
            self._cargo_changed(s)
        text = (", salvaged " + " and ".join(found) + " plates") if found else ""
        return text + (f" ({left} plates left: hold full)" if left else "")

    # ---- missions
    def assign_mission(self, pid: int) -> None:
        st = self.players[pid]
        s = self.ships[pid]
        self.activate_around(s.sx, s.sy, MISSION_RING)
        posts: dict[tuple[int, int, int], int] = {}
        for v in self.ships.values():
            if v.garrison is not None and not v.destroyed \
                    and max(abs(v.garrison[0] - s.sx), abs(v.garrison[1] - s.sy)) <= MISSION_RING:
                posts[v.garrison] = posts.get(v.garrison, 0) + 1
        for sx, sy in self.active:                # posts not spawned yet: they wake with one
            if max(abs(sx - s.sx), abs(sy - s.sy)) <= MISSION_RING:
                for g in self.galaxy.sector(sx, sy).garrisons:
                    if (sx, sy, g.body) not in self.posts and g.count:
                        posts[(sx, sy, g.body)] = 1
        known = st.charted | {(s.sx, s.sy)}       # (set_course refuses the others)
        posts = {g: n for g, n in posts.items()
                 if self.galaxy.sector(g[0], g[1]).bodies[g[2]].name not in MISSION_EXCLUDE
                 and TY.land_key(g[0], g[1]) not in s.peace
                 and (g[:2] in known or not self.galaxy.single)}
        if not posts:
            st.mission = None
            st.mission_retry = MISSION_RETRY_TICKS
            return

        def level(g) -> float:
            info = self.galaxy.sector(g[0], g[1])
            gar = next((x for x in info.garrisons if x.body == g[2]), None)
            return gar.level if gar else 1.0
        # a new pilot's first patrol is the easiest post; after that any post
        # up to the level their patrols have earned (not the last one again)
        def near_easy(g):
            # the nearest post, weighted by how strong its Vex are
            info = self.galaxy.sector(g[0], g[1])
            far = V.length(self.rel_to(s, g[0], g[1], self.body_arrival(info, g[2])))
            return (far * level(g), g)
        reach = MISSION_LEVEL_START + MISSION_LEVEL_STEP * st.missions_done
        easy = min(posts, key=near_easy)
        if st.missions_done == 0 and st.last_patrol is None:
            g = easy
        else:
            pool = sorted(g for g in posts if level(g) <= reach) or [easy]
            if len(pool) > 1 and st.last_patrol in pool:
                pool.remove(st.last_patrol)
            g = self.rng.choice(pool)
        st.last_patrol = g
        need = min(MISSION_MAX_KILLS, posts[g])
        st.mission = Mission((g[0], g[1]), g[2], need)
        info = self.galaxy.sector(g[0], g[1])
        pay = patrol_pay(MISSION_PAY_PER_LEVEL * level(g) * need, g[0], g[1])
        self.send(pid, P.Msg(Channel.MISSION,
                             f"PATROL ORDERS: Destroy {need} Vex at {body_name(info, g[2])}, "
                             f"sector {g[0]},{g[1]}, for about {pay} cr. Set course on the map."))

    @staticmethod
    def patrol_rate(g) -> float:
        """What a patrol pays for one Vex of garrison g."""
        return MISSION_PAY_PER_LEVEL * (g.level if g is not None else 1.0)

    def _credit_kill(self, pid: int, vex: Ship) -> None:
        st = self.players[pid]
        m = st.mission
        if m is None or vex.garrison != (m.sector[0], m.sector[1], m.body):
            return
        m.progress += 1
        m.earned += MISSION_PAY_PER_LEVEL * max(0.0, vex.level)
        if m.progress < m.required:
            self.send(pid, P.Msg(Channel.MISSION,
                                 f"Patrol progress: {m.progress}/{m.required} Vex destroyed."))
            return
        st.missions_done += 1
        st.record_dirty = True
        ship = self.ships[pid]
        for w in ship.weapons:                   # the patrol bonus: launchers reloaded
            if w.ammo is not None:
                w.mag, w.reload = LAUNCHERS[w.part].mag, 0
        pay = patrol_pay(m.earned, *m.sector)
        self.pay(pid, pay, CreditReason.MISSION,
                 f"MISSION COMPLETE: {pay} cr paid. Launchers reloaded.")
        st.mission = None
        st.mission_retry = MISSION_RETRY_TICKS


# ---- helpers ---------------------------------------------------------------

def ring_pay(sx: int, sy: int) -> float:
    """x what a fight won in sector (sx, sy) pays at home."""
    return 1.0 + RING_PAY * min(ring_of(sx, sy), FINAL_RING)


def patrol_pay(earned: float, sx: int, sy: int) -> int:
    return round(max(MISSION_PAY_MIN, earned) * ring_pay(sx, sy))


def ladder_step(cur: float, up: bool, cap: float) -> float:
    """Next / previous sublight ladder step from cur, never above cap. The
    cap itself is the top step."""
    if up:
        for v in SPEED_LADDER:
            if v > cur + 1e-6:
                return min(v, cap) if cap > cur else cur
        return min(cap, cur) if cap < cur else cap
    best = 0.0
    for v in SPEED_LADDER:
        if v < min(cur, cap) - 1e-6:
            best = v
    return best


def stop_distance(v: float, accel: float) -> float:
    """Distance flight assist needs to stop from v (decel = accel + SPEED_K v)."""
    k = SPEED_K
    if accel <= 0:
        return v / k
    return v / k - accel / (k * k) * math.log1p(k * v / accel)


def brake_speed(dist: float, accel: float) -> float:
    """Highest speed from which the ship can still stop within dist."""
    if dist <= 0:
        return 0.0
    lo, hi = 0.0, 1e13
    for _ in range(60):
        mid = (lo + hi) / 2
        if stop_distance(mid, accel) <= dist:
            lo = mid
        else:
            hi = mid
    return lo


def _seg_dist(p: V.Vec, a: V.Vec, b: V.Vec) -> float:
    """Distance from point p to segment a-b (swept rocket hits)."""
    ab = V.sub(b, a)
    L2 = V.dot(ab, ab)
    u = 0.0 if L2 == 0 else max(0.0, min(1.0, V.dot(V.sub(p, a), ab) / L2))
    return V.dist(p, V.add(a, V.mul(ab, u)))


def _km(m: float) -> str:
    return f"{max(0.0, m) / 1000.0:,.0f}"
