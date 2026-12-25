"""Simulation: flight, power, warp, autopilot, continuous space, weapons,
damage routing, AI, missions, credits, client assets."""
import dataclasses
import math

import pytest

from expance_server import defaults as DF
from expance_server.clock import TICK, ticks
from expance_server import fx as FX
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import vec as V
from expance_server import view as VW
from expance_server.combat import DK_SHIELDED, Damage
from expance_server.galaxy import HOME, LS, SECTOR_HALF, SECTOR_M, Galaxy
from expance_server.protocol import (Action, AssetFormat, AssetTag, BodyKind, ContactKind,
                                     Channel, Controls, CreditReason, EventKind, StatusFlags,
                                     StatusFlags2, System,
                                     WarpDrop)
from expance_server.ships import C, PartId, Section

PATROL = SH.TEMPLATES[0].design
LANCER = SH.TEMPLATES[1].design
COURIER = SH.TEMPLATES[2].design
# the Courier with the fastest drive there is (a blueprint part: warp 7)
RACER = dataclasses.replace(COURIER, slots=tuple(
    tuple(SH.PartId.CORONA_DRIVE if p == SH.PartId.WARP_DRIVE else p for p in r)
    for r in COURIER.slots))
WARDEN = SH.TEMPLATES[3].design
SUBLIGHT = SH._d(SH.FrameId.SKIFF, (PartId.LASER, PartId.ARMOR), (PartId.ION_DRIVE, PartId.RADIATOR),
                 (PartId.RCS, PartId.ARMOR), (PartId.ARMOR, PartId.ARMOR), (PartId.BRIDGE,), (PartId.FISSION,))


@pytest.fixture
def world():
    return S.Sim(Galaxy(7470))


@pytest.fixture
def alpha():
    return S.Sim(Galaxy(7470, "alpha"))


def garrisons(sim):
    """Spawn every post in the sectors pilots have been near, as if a pilot
    had flown past each one (they spawn on approach: Sim._spawn_posts)."""
    for sx, sy in sorted(sim.active):
        info = sim.galaxy.sector(sx, sy)
        for gi, g in enumerate(info.garrisons):
            if (sx, sy, g.body) not in sim.posts:
                sim.posts.add((sx, sy, g.body))
                for k in range(g.count):
                    sim._garrison_spawn(info, gi, k)


def clear_vex(sim):
    for sid in [i for i, s in sim.ships.items() if s.kind == ContactKind.HOSTILE]:
        del sim.ships[sid]


def pilot(sim, design=PATROL, name="A"):
    pid = sim.add_player(name)
    ship = sim.launch(pid, design)
    sim.drain(pid)
    return pid, ship


def ahead(ship, d, right=0.0, up=0.0):
    return V.add(V.add(V.add(ship.pos, V.mul(ship.frame.fwd, d)),
                       V.mul(ship.frame.right, right)), V.mul(ship.frame.up, up))


def events(msgs, kind=None):
    return [m for m in msgs if isinstance(m, P.Event) and (kind is None or m.kind == kind)]


def texts(msgs):
    return [m.text for m in msgs if isinstance(m, P.Msg)]


def give_textures(sim, pid, tags):
    """Upload a small test texture for each tag (as the client would)."""
    for tag in tags:
        assert sim.set_texture(pid, tag, bytes([AssetFormat.TEXTURE, 4, 4]) + bytes([7] * 15 + [255])) is None


def sprite_keys(sim, pid, view):
    """Cache keys of the sprites this VIEW shows."""
    es = sim.players[pid].sprites.entries
    return [es[p.args[0]].key for p in view.prims if p.op == P.Op.SPRITE]


def textures(sim, pid, view):
    """Tags of the textures this VIEW shows (as sprites)."""
    es = sim.players[pid].sprites.entries
    keys = [es[p.args[0]].key for p in view.prims if p.op == P.Op.SPRITE]
    return {int(k[1].split(":")[1]) for k in keys if k[0] == "tex" and k[1].startswith("own:")}


def run(sim, n):
    """n ticks (a fraction rounds up): ticks(seconds) for a time."""
    for _ in range(math.ceil(n)):
        sim.step()


def kill(sim, v, pid, s):
    v.hull.keel = 0.5
    for sec in v.hull.sections:
        sec.armor, sec.structure = 0, 0.1
    sim.damage(v, sim.rel(v, s), Damage(kinetic=5), pid)


def clear_of_waypoint(sim, s):
    """Out of the Waypoint's no-combat zone (Sim._no_combat), facing on:
    for the fights staged at the spawn point."""
    info, idx, station = sim.galaxy.nearest_station(s.sx, s.sy)
    out = V.norm(V.sub(s.pos, sim.body_pos(info, idx)))
    s.pos = V.add(s.pos, V.mul(out, S.SAFE_ZONE * 2))
    s.docked = None
    sim.ref_of(s)


def undock(sim, pid, s):
    """Move into empty space, nose along +x, at rest."""
    s.docked = None
    s.pos = (1000 * LS, -3000 * LS, 0.0)
    s.frame = V.Frame((1.0, 0.0, 0.0))
    s.vel = V.ZERO


# ---- launch ---------------------------------------------------------------

def test_add_player_is_in_shipyard(world):
    pid = world.add_player("A")
    assert pid in world.players and pid not in world.ships
    assert world.players[pid].credits == SH.START_CREDITS
    world.set_input(pid, 1, Controls.FIRE)      # no ship yet: harmless
    world.action(pid, Action.ENGAGE)
    world.set_power(pid, System.ENGINES, 3)
    assert not world.set_course(pid, *HOME, 0)
    run(world, 2)


def test_launch_near_home_station_facing_it(world):
    pid = world.add_player("A")
    ship = world.launch(pid, PATROL)
    msgs = world.drain(pid)
    assert (ship.sx, ship.sy) == HOME
    assert msgs[0] == P.Event(EventKind.LAUNCHED, 0, 0)
    assert isinstance(msgs[1], P.Sector) and (msgs[1].sx, msgs[1].sy) == HOME
    assert any(isinstance(m, P.Msg) and m.channel == P.Channel.MISSION for m in msgs)
    info, _, station = world.galaxy.nearest_station(*HOME)
    assert V.angle_between(ship.frame.fwd, V.sub(station.pos, ship.pos)) < 1e-6
    st = world.status_msg(pid)
    assert st.hull == 100 and st.capacitor == 100 and st.flags & StatusFlags.THIRD_PERSON
    assert st.shields == 255                      # no emitter
    assert st.credits == SH.START_CREDITS
    assert [w.part for w in st.weapons] == [PartId.LASER, PartId.ROCKET_POD]
    assert st.weapons[1].ammo == SH.POD_ROCKETS and st.weapons[1].reserve == 0
    assert st.weapons[0].ammo == 255 and st.weapons[0].reserve == 0xFFFF
    assert st.max_speed == pytest.approx(0.3 * C, abs=1) and st.warp_max == 20


def test_launch_rejects_invalid_design(world):
    pid = world.add_player("A")
    with pytest.raises(SH.DesignError):
        world.launch(pid, SH.empty_design(SH.FrameId.SKIFF))


def test_messages_round_trip(world):
    pid, s = pilot(world, WARDEN)
    run(world, 3)
    for m in (world.status_msg(pid), world.power_msg(pid), world.contacts_msg(pid),
              world.sector_msg(pid), world.view_msg(pid)):
        assert P.decode_frame(P.encode(m)) == m
    assert world.status_msg(pid).shields == 100


# ---- flight ---------------------------------------------------------------

def test_speed_ladder():
    cap = 0.3 * C
    v, steps = 0.0, []
    for _ in range(40):
        v = S.ladder_step(v, True, cap)
        steps.append(v)
    assert steps[0] == 10.0 and steps == sorted(steps) and steps[-1] == cap
    assert S.ladder_step(cap, False, cap) < cap
    assert S.ladder_step(10.0, False, cap) == 0.0
    assert S.ladder_step(0.0, True, 5.0) == 5.0         # cap below the first step
    assert S.ladder_step(1000.0, False, 200.0) < 200.0  # cap lowered under the setting


def test_speed_actions_and_flight_assist(world):
    clear_vex(world)
    pid, s = pilot(world)
    undock(world, pid, s)
    for _ in range(4):
        world.action(pid, Action.SPEED_UP)
    assert s.set_speed == 100.0
    run(world, 200)
    assert s.speed == pytest.approx(100.0, rel=1e-3)
    assert V.angle_between(s.vel, s.frame.fwd) < 1e-3
    assert world.status_msg(pid).set_speed == 100
    world.action(pid, Action.SPEED_DOWN)
    assert s.set_speed == 50.0
    world.action(pid, Action.ALL_STOP)
    assert s.set_speed == 0.0
    run(world, 300)
    assert s.speed < 0.01


def test_full_sublight_reached_in_seconds(world):
    clear_vex(world)
    pid, s = pilot(world)
    undock(world, pid, s)
    for _ in range(40):
        world.action(pid, Action.SPEED_UP)
    assert s.set_speed == pytest.approx(0.3 * C)
    run(world, 600)
    assert s.speed > 0.29 * C


def test_engine_level_caps_sublight(world):
    pid, s = pilot(world)
    undock(world, pid, s)
    for _ in range(40):
        world.action(pid, Action.SPEED_UP)
    world.set_power(pid, System.ENGINES, 5)
    assert s.set_speed == pytest.approx(0.15 * C)
    assert world.status_msg(pid).max_speed == pytest.approx(0.15 * C, abs=1)


def test_turn_rates_and_axes(world):
    pid, s = pilot(world)
    f0 = s.frame.fwd
    world.set_input(pid, 1, Controls.YAW_RIGHT)
    run(world, ticks(1.0))                      # 1 s at the design turn rate
    assert math.degrees(V.angle_between(f0, s.frame.fwd)) == pytest.approx(
        s.hull.stats.turn, rel=1e-3)
    u0 = s.frame.up
    world.set_input(pid, 2, Controls.PITCH_UP)
    run(world, 1)
    assert V.dot(s.frame.fwd, u0) > 0           # nose came up
    r0 = s.frame.right
    world.set_input(pid, 3, Controls.ROLL_RIGHT)
    run(world, 1)
    assert V.dot(s.frame.right, u0) < V.dot(r0, u0)   # right wing went down


def test_losing_rcs_slows_turning(world):
    pid, s = pilot(world)
    rcs = next(m for m in s.hull.modules if m.part == PartId.RCS)
    rcs.hp = 0
    f0 = s.frame.fwd
    world.set_input(pid, 1, Controls.YAW_LEFT)
    run(world, ticks(1.0))
    assert math.degrees(V.angle_between(f0, s.frame.fwd)) == pytest.approx(SH.BASE_TURN, rel=1e-3)


def test_retired_throttle_bits_are_ignored(world):
    pid, s = pilot(world)
    world.set_input(pid, 1, 0x40 | 0x80)
    assert s.controls == 0


# ---- continuous space -----------------------------------------------------

def test_sector_crossing_is_seamless(world):
    clear_vex(world)
    pid, s = pilot(world)
    s.docked = None
    s.pos = (SECTOR_HALF - 5.0, 0.0, 0.0)
    s.frame = V.Frame((1.0, 0.0, 0.0))
    s.vel = (100.0, 0.0, 0.0)
    s.set_speed = 100.0
    run(world, 2)
    assert (s.sx, s.sy) == (HOME[0] + 1, HOME[1])
    assert s.pos[0] == pytest.approx(-SECTOR_HALF + 100.0 * 2 * TICK - 5.0, abs=0.5)
    assert s.speed == pytest.approx(100.0)
    msgs = world.drain(pid)
    assert events(msgs, EventKind.SECTOR_ENTERED)[0].a == ((HOME[0] + 1) << 8) | HOME[1]
    assert any(isinstance(m, P.Sector) and m.sx == HOME[0] + 1 for m in msgs)


def test_galactic_rim_stops_the_ship(world):
    clear_vex(world)
    pid, s = pilot(world)
    s.docked = None
    s.sx, s.sy = P.GALAXY_SIZE - 1, 5
    s.pos = (SECTOR_HALF - 5.0, 0.0, 0.0)
    s.frame = V.Frame((1.0, 0.0, 0.0))
    s.vel = (100.0, 0.0, 0.0)
    s.set_speed = 100.0
    run(world, 2)
    assert s.sx == P.GALAXY_SIZE - 1 and s.pos[0] == SECTOR_HALF
    assert s.set_speed == 0.0
    assert any("rim" in t for t in texts(world.drain(pid)))


def test_relative_vectors_span_sectors(world):
    pid, s = pilot(world)
    v = world.spawn_vex(s.sx + 1, s.sy, (-SECTOR_HALF + 100.0, 0.0, 0.0))
    s.pos = (SECTOR_HALF - 100.0, 0.0, 0.0)
    assert world.rel(s, v) == pytest.approx((200.0, 0.0, 0.0))
    assert world.dist(s, v) == pytest.approx(200.0)
    far = world.spawn_vex(s.sx + 2, s.sy, (0.0, 0.0, 0.0))
    assert world.dist(s, far) == math.inf


def test_sector_size_matches_int16_chart(world):
    assert SECTOR_M == 65536 * LS
    pid, s = pilot(world)
    s.pos = (32767.5 * LS, -32768 * LS, 0.0)
    st = world.status_msg(pid)
    assert st.x == round(32767.5 * 65536) and st.y == -32768 * 65536


# ---- warp -------------------------------------------------------------------

def test_warp_engage_speed_and_drop(world):
    clear_vex(world)
    pid, s = pilot(world, RACER)
    undock(world, pid, s)
    world.action(pid, Action.WARP)
    assert s.warp
    ev = events(world.drain(pid), EventKind.WARP_ENGAGED)
    assert ev and ev[0].a == round(s.warp_set * 10)
    s.warp_set = 3.0
    run(world, 400)
    assert s.speed == pytest.approx(8 * C, rel=1e-3)
    st = world.status_msg(pid)
    assert st.flags & StatusFlags.WARPING and st.warp_set == 30 and st.warp_max == 70
    assert st.warp_now == 30
    assert world.view_msg(pid).flags & 0x04
    world.action(pid, Action.SPEED_UP)
    assert s.warp_set == pytest.approx(3.1)
    world.action(pid, Action.SPEED_DOWN)
    world.action(pid, Action.SPEED_DOWN)
    assert s.warp_set == pytest.approx(2.9)
    world.action(pid, Action.WARP)
    assert not s.warp
    assert events(world.drain(pid), EventKind.WARP_DROPPED)[0].a == WarpDrop.PILOT
    assert s.set_speed <= world.sublight_cap(s)


def test_warp_factor_limits(world):
    clear_vex(world)
    pid, s = pilot(world, COURIER)
    undock(world, pid, s)
    world.action(pid, Action.WARP)
    for _ in range(100):
        world.action(pid, Action.SPEED_UP)
    assert s.warp_set == pytest.approx(3.0)
    for _ in range(100):
        world.action(pid, Action.SPEED_DOWN)
    assert s.warp_set == pytest.approx(S.WARP_MIN)


def test_warp_by_hand_starts_at_factor_1_every_time(world):
    clear_vex(world)
    pid, s = pilot(world, RACER)
    undock(world, pid, s)
    assert world.status_msg(pid).warp_set == 10
    for _ in range(2):                                 # the last factor is not kept either
        world.drain(pid)
        world.action(pid, Action.WARP)
        assert events(world.drain(pid), EventKind.WARP_ENGAGED)[0].a == 10
        run(world, 100)
        assert s.warp and s.speed <= 2 * C * 1.001
        for _ in range(30):
            world.action(pid, Action.SPEED_UP)
        assert s.warp_set == pytest.approx(4.0)
        world.action(pid, Action.WARP)
        assert not s.warp


def test_the_autopilot_warps_past_1_and_taking_over_drops_out(world):
    clear_vex(world)
    pid, s = pilot(world, RACER)
    undock(world, pid, s)
    world.action(pid, Action.WARP)                     # (a tap by hand leaves the setting at 1)
    world.action(pid, Action.WARP)
    world.set_course(pid, s.sx + 1, s.sy, 0xFF)
    for _ in range(1600):
        world.step()
        if s.warp and world._warp_now(s) > 3.0:
            break
    assert s.warp and world._warp_now(s) > 3.0
    run(world, 60)
    assert s.speed > 2 * C
    world.drain(pid)
    world.action(pid, Action.SPEED_DOWN)               # taken over: out of warp, and its speed gone
    assert s.course is None and not s.warp
    assert events(world.drain(pid), EventKind.WARP_DROPPED)[0].a == WarpDrop.AUTOPILOT
    assert s.speed <= world.sublight_rating(s) * 1.001


@pytest.mark.parametrize("setup,text", [
    ("docked", "docked"),
    ("no_warp", "No warp"),
    ("fired", "Weapons hot"),
])
def test_warp_refusals(world, setup, text):
    design = SUBLIGHT if setup == "no_warp" else COURIER
    pid, s = pilot(world, design)
    if setup == "docked":
        s.docked = 0
    else:
        undock(world, pid, s)
    if setup == "fired":
        s.last_fire = world.ticks
    world.action(pid, Action.WARP)
    assert not s.warp
    assert any(text in t for t in texts(world.drain(pid)))


def test_warp_drops_when_engine_lost(world):
    clear_vex(world)
    pid, s = pilot(world, COURIER)
    undock(world, pid, s)
    world.action(pid, Action.WARP)
    world.drain(pid)
    for m in s.hull.modules:
        if m.part in SH.ENGINES:
            m.hp = 0
    world.step()
    assert not s.warp
    assert events(world.drain(pid), EventKind.WARP_DROPPED)[0].a == WarpDrop.ENGINE


def test_no_firing_in_warp(world):
    clear_vex(world)
    pid, s = pilot(world, COURIER)
    undock(world, pid, s)
    world.action(pid, Action.WARP)
    world.set_input(pid, 1, Controls.FIRE)
    world.step()
    assert not world.bolts


# ---- power ------------------------------------------------------------------

def test_power_budget_at_rest_and_cruise(world):
    clear_vex(world)
    pid, s = pilot(world)
    undock(world, pid, s)
    world.step()
    pw = world.power_msg(pid)
    assert pw.gen == pw.gen_max == 120        # tenths of PU/s
    assert pw.demand < pw.gen
    assert len(pw.systems) == S.NSYS
    assert pw.systems[System.ENGINES].draw == 0          # standing still
    for _ in range(40):
        world.action(pid, Action.SPEED_UP)
    world.step()
    assert world.power_msg(pid).systems[System.ENGINES].draw == 80


def test_power_levels_scale_draw(world):
    pid, s = pilot(world)
    world.step()
    full = s.req[System.SENSORS]
    world.set_power(pid, System.SENSORS, 5)
    world.step()
    assert s.req[System.SENSORS] == pytest.approx(full / 2)
    world.set_power(pid, System.SENSORS, 0)
    world.step()
    assert s.req[System.SENSORS] == 0
    world.set_power(pid, System.SENSORS, 11)        # out of range: ignored
    world.set_power(pid, System.LIFE, 0)            # life support is not adjustable
    assert s.levels[System.SENSORS] == 0 and s.levels[System.LIFE] == S.LEVEL_MAX


def test_capacitor_buffers_then_blackout(world):
    clear_vex(world)
    pid, s = pilot(world)
    undock(world, pid, s)
    world.action(pid, Action.WARP)
    s.warp_set = 2.0                        # Patrol: warp 2 draws more than the reactor
    assert s.warp
    world.step()
    assert s.ratio == 1.0 and s.capacitor < s.hull.stats.capacitor
    world.drain(pid)
    for _ in range(600):
        world.step()
        if s.blackout:
            break
    # out of power: dead in the water, out of warp, coasting at sublight
    assert s.blackout and s.ratio == 0.0 and not s.warp and s.shield == 0.0
    assert s.speed <= world.sublight_rating(s) + 1e-6
    st = world.status_msg(pid)
    assert st.flags2 & StatusFlags2.BLACKOUT and st.flags & StatusFlags.BROWNOUT
    assert any(isinstance(m, P.Msg) and m.channel == Channel.ALERT and "Power failure" in m.text
               for m in world.drain(pid))
    assert world._turn_rate(s) == 0.0
    heading, vel = s.frame.fwd, s.vel
    pull = V.length(world.gravity(s)[0])
    world.step()
    # no turning, no thrust: only the star's and planets' pull on it
    assert s.frame.fwd == heading and V.dist(s.vel, vel) <= pull * S.TICK * 1.01 + 1e-9
    # the generators refill the capacitor; at 25 % everything comes back
    for _ in range(3000):
        world.step()
        if not s.blackout:
            break
    assert not s.blackout and s.capacitor >= 0.25 * s.hull.stats.capacitor - 1e-6
    assert any(isinstance(m, P.Msg) and "Power restored" in m.text for m in world.drain(pid))
    assert not world.status_msg(pid).flags2 & StatusFlags2.BLACKOUT


def test_damaged_generator_produces_less(world):
    pid, s = pilot(world)
    world.step()
    g0 = s.gen
    gen = next(m for m in s.hull.modules if m.part in SH.GENERATORS)
    gen.hp = gen.max_hp * 0.5
    world.step()
    assert s.gen == pytest.approx(g0 * (S.GEN_FLOOR + (1 - S.GEN_FLOOR) * 0.5))


def test_overheated_generator_scrams(world):
    pid, s = pilot(world)
    gen = next(m for m in s.hull.modules if m.part in SH.GENERATORS)
    s.hull.sections[gen.section].heat = S.GENERATOR_SCRAM_HEAT + 1
    world.step()
    assert s.gen == 0.0


def test_no_generator_and_empty_capacitor_is_total_brownout(world):
    pid, s = pilot(world)
    for m in s.hull.modules:
        if m.part in SH.GENERATORS:
            m.hp = 0
    s.capacitor = 0.0
    world.step()
    assert s.gen == 0.0 and s.ratio == 0.0
    assert world.status_msg(pid).flags & StatusFlags.BROWNOUT


# ---- shields ------------------------------------------------------------------

def test_shields_soak_then_recharge(world):
    clear_vex(world)
    pid, s = pilot(world, WARDEN)
    smax = world.shield_max(s)
    assert smax == s.hull.stats.shields > 0
    before = [x.structure + x.armor for x in s.hull.sections]
    rep = world.damage(s, s.frame.fwd, Damage(kinetic=10), 0)
    assert rep.flags & DK_SHIELDED
    assert [x.structure + x.armor for x in s.hull.sections] == before
    assert s.shield == pytest.approx(smax - 10)
    run(world, S.SHIELD_DELAY + 50)
    assert s.shield > smax - 10


def test_shields_overflow_reaches_hull(world):
    pid, s = pilot(world, WARDEN)
    s.shield = 5.0
    before = sum(x.structure + x.armor for x in s.hull.sections)
    world.damage(s, s.frame.fwd, Damage(kinetic=20), 0)
    assert s.shield == 0.0
    assert sum(x.structure + x.armor for x in s.hull.sections) < before


def _facets_design(fore, aft):
    return SH._d(SH.FrameId.SKIFF, (PartId.LASER, fore), (PartId.ION_DRIVE, aft),
                 (PartId.RCS, PartId.ARMOR), (PartId.ARMOR, PartId.ARMOR), (PartId.BRIDGE,),
                 (PartId.FISSION,))


def test_one_emitter_shields_the_whole_ship(world):
    clear_vex(world)
    pid, s = pilot(world, _facets_design(PartId.SHIELD, PartId.ARMOR))
    assert set(s.facets) == {Section.FORE} and s.shield > 0
    for d in (s.frame.fwd, V.mul(s.frame.fwd, -1.0), s.frame.right, s.frame.up):
        s.shield = 100.0
        assert world.damage(s, d, Damage(kinetic=5), 0).flags & DK_SHIELDED


def test_two_emitters_split_the_ship(world):
    clear_vex(world)
    pid, s = pilot(world, _facets_design(PartId.SHIELD, PartId.SHIELD))
    fmax = s.facet_max()
    assert set(fmax) == {Section.FORE, Section.AFT}
    assert s.facets == pytest.approx(fmax)
    # a hit astern drains only the aft facet ...
    s.facets[Section.AFT] = 4.0
    world.damage(s, V.mul(s.frame.fwd, -1.0), Damage(kinetic=10), 0)
    assert s.facets[Section.AFT] == 0.0
    assert s.facets[Section.FORE] == pytest.approx(fmax[Section.FORE])
    # ... so the next one there reaches the hull, while the bow is still covered
    assert not world.damage(s, V.mul(s.frame.fwd, -1.0), Damage(kinetic=10), 0).flags & DK_SHIELDED
    assert world.damage(s, s.frame.fwd, Damage(kinetic=10), 0).flags & DK_SHIELDED
    # a hit square on the beam goes to the stronger facet
    assert s.facet_for(s.frame.to_body(s.frame.right)) == Section.FORE


def test_each_facet_recharges_from_its_own_emitters(world):
    clear_vex(world)
    pid, s = pilot(world, _facets_design(PartId.SHIELD, PartId.SHIELD))
    fmax = s.facet_max()
    s.facets = {Section.FORE: fmax[Section.FORE], Section.AFT: 0.0}
    run(world, S.SHIELD_DELAY + 20)
    assert 0.0 < s.facets[Section.AFT] < fmax[Section.AFT]
    assert s.facets[Section.FORE] == pytest.approx(fmax[Section.FORE])
    # a dead emitter takes its facet with it
    for m in s.hull.in_section(Section.AFT):
        if m.part == PartId.SHIELD:
            m.hp = 0
    world.step()
    assert set(s.facets) == {Section.FORE}


# ---- autopilot ----------------------------------------------------------------

def test_stop_distance_and_brake_speed_agree():
    for v in (10.0, 1000.0, 0.3 * C, 16 * C):
        d = S.stop_distance(v, 30.0)
        assert S.brake_speed(d, 30.0) == pytest.approx(v, rel=1e-6)
    assert S.brake_speed(0.0, 30.0) == 0.0


def test_set_course_refusals(world):
    pid, s = pilot(world)
    assert not world.set_course(pid, P.GALAXY_SIZE, 0, 0xFF)
    assert not world.set_course(pid, *HOME, 200)
    assert all("refused" in t for t in texts(world.drain(pid)))
    assert s.course is None


def test_manual_input_cancels_course(world):
    pid, s = pilot(world)
    assert world.set_course(pid, *HOME, 0xFF)
    assert world.status_msg(pid).flags & StatusFlags.COURSE
    world.set_input(pid, 1, Controls.YAW_LEFT)
    assert s.course is None
    assert any("Autopilot off" in t for t in texts(world.drain(pid)))
    world.set_course(pid, *HOME, 0xFF)
    world.action(pid, Action.CANCEL_COURSE)
    assert s.course is None


def test_autopilot_reaches_planet_orbits_and_docks_back(world):
    clear_vex(world)
    pid, s = pilot(world)
    info = world.galaxy.sector(*HOME)
    planets = [i for i, b in enumerate(info.bodies) if b.kind == BodyKind.PLANET]
    target = planets[1]
    assert world.set_course(pid, *HOME, target)
    for _ in range(3000):
        world.step()
        if s.course is None:
            break
    assert s.course is None
    msgs = world.drain(pid)
    assert events(msgs, EventKind.COURSE_COMPLETE)[0].a == target
    assert V.dist(s.pos, world.body_arrival(info, target)) < S.AP_STOP_POINT + S.AP_DONE + 50
    assert s.set_speed == 0.0 and not s.warp
    assert "Autopilot: arrived. [y=] orbit." in texts(msgs)
    # high orbit is in orbit range: [y=]
    world.action(pid, Action.DOCK_ORBIT)
    assert s.orbit is not None and s.orbit.body == target
    # and home again (a course leaves orbit): the autopilot parks inside
    # docking range, and [y=] docks
    clear_vex(world)
    idx, _ = info.stations()[0]
    world.set_course(pid, *HOME, idx)
    assert s.orbit is None
    for _ in range(3000):
        world.step()
        if s.course is None:
            break
    assert s.docked is None                  # no longer automatic
    assert "Autopilot: arrived. [y=] dock." in texts(world.drain(pid))
    world.action(pid, Action.DOCK_ORBIT)     # still braking: docks once slow
    for _ in range(100):
        world.step()
        if s.docked is not None:
            break
    assert s.docked == idx


def test_autopilot_uses_warp_on_long_trips(world):
    clear_vex(world)
    pid, s = pilot(world, RACER)
    info = world.galaxy.sector(*HOME)
    far = max((i for i, b in enumerate(info.bodies) if b.kind == BodyKind.PLANET),
              key=lambda i: V.length(info.bodies[i].pos))
    world.set_course(pid, *HOME, far)
    warped = False
    for _ in range(4000):
        world.step()
        warped = warped or s.warp
        if s.course is None:
            break
    assert warped and s.course is None and not s.warp


def test_course_to_neighbour_sector(world, monkeypatch):
    monkeypatch.setattr("expance_server.wake.CHANCE", 0.0)     # (no Ghost on the way: test_wake.py)
    clear_vex(world)
    pid, s = pilot(world, RACER)
    s.docked = None
    s.pos = (SECTOR_HALF - 2000 * LS, 0.0, 0.0)
    world.set_course(pid, HOME[0] + 1, HOME[1], 0xFF)
    msgs = []
    for _ in range(20000):          # ~34800 ls at up to warp 7, browned out
        world.step()
        msgs += world.drain(pid)
        if s.course is None:
            break
    assert (s.sx, s.sy) == (HOME[0] + 1, HOME[1])
    assert s.course is None
    assert events(msgs, EventKind.SECTOR_ENTERED)
    assert events(msgs, EventKind.COURSE_COMPLETE)[0].a == 0xFF


# ---- weapons --------------------------------------------------------------

def test_laser_hits_target_in_cone_and_uses_capacitor(world):
    clear_vex(world)
    pid, s = pilot(world)
    clear_of_waypoint(world, s)
    v = world.spawn_vex(s.sx, s.sy, ahead(s, 600, right=20))
    world.set_input(pid, 1, Controls.FIRE)
    world.step()
    # the bolt leaves the muzzle this tick; the hit lands when it arrives
    (bolt,) = world.bolts.values()
    assert bolt.team == FX.TEAM_PLAYER and bolt.target == v.id and bolt.travelled == 0
    assert V.length(V.sub(bolt.pos, s.pos)) <= s.radius + 1
    assert not events(world.drain(pid), EventKind.HIT)
    assert s.capacitor < s.hull.stats.capacitor
    world.set_input(pid, 2, 0)
    msgs = []
    for _ in range(int(600 / (S.LASER_BOLT_SPEED * S.TICK)) + 1):
        world.step()
        msgs += world.drain(pid)
    hit = events(msgs, EventKind.HIT)
    assert hit and hit[0].a == v.id and (hit[0].b >> 8) & 0x01   # thermal
    assert max(sec.heat for sec in v.hull.sections) > 0
    assert not world.bolts
    assert any(e.kind == FX.SPARK for e in world.effects)


def test_lasers_fire_from_their_mount(world):
    clear_vex(world)
    pid, s = pilot(world)
    undock(world, pid, s)
    f, r = s.frame, s.radius
    nose = world._muzzle(s, SH.Section.FORE)
    port = world._muzzle(s, SH.Section.PORT)
    assert V.dot(V.sub(nose, s.pos), f.fwd) == pytest.approx(r)
    assert V.dot(V.sub(port, s.pos), f.right) < -0.4 * r


def _shot_after_sidestep(world, step_m, shield=0.0):
    """Fire at a still Vex 1.5 km ahead, which then sidesteps step_m."""
    clear_vex(world)
    pid, s = pilot(world)
    undock(world, pid, s)
    v = world.spawn_vex(s.sx, s.sy, ahead(s, 1500))
    world._step_vex = lambda _v: None                     # hold it still
    world.set_input(pid, 1, Controls.FIRE)
    world.step()
    world.set_input(pid, 2, 0)
    hull0 = v.last_hit
    v.pos = V.add(v.pos, V.mul(s.frame.right, step_m))
    for _ in range(int(1500 / (S.LASER_BOLT_SPEED * S.TICK)) + 4):
        v.facets = {SH.Section.FORE: shield} if shield else {}   # (a Vex has no emitters)
        world.step()
    assert not [b for b in world.bolts.values() if b.owner == pid and b.target]
    return v, v.last_hit != hull0


def test_bolt_bends_onto_a_small_sidestep_and_shields_flare(world):
    v, hit = _shot_after_sidestep(world, 8.0, shield=50.0)
    assert hit
    near_v = [e for e in world.effects
              if e.kind == FX.SPARK and V.length(V.sub(e.pos, v.pos)) < 60]
    assert near_v and all(e.shield for e in near_v)


def test_a_real_jink_dodges_a_bolt(world):
    v, hit = _shot_after_sidestep(world, 80.0)
    assert not hit


def test_bolts_lead_a_crossing_target(world):
    clear_vex(world)
    pid, s = pilot(world)
    undock(world, pid, s)
    v = world.spawn_vex(s.sx, s.sy, ahead(s, 1200))
    world._step_vex = lambda _v: None
    v.vel = V.mul(s.frame.right, 200.0)                   # crossing at 200 m/s, steady
    s.target = v.id
    h0 = v.last_hit
    world._fire_laser(s)
    (b,) = world.bolts.values()
    assert V.dot(b.dir, s.frame.right) > 0.05             # aimed ahead of it
    for _ in range(15):
        v.pos = V.add(v.pos, V.mul(v.vel, S.TICK))
        world.step()
    assert v.last_hit != h0


def test_rocket_leaves_a_trail_and_a_blast(world):
    clear_vex(world)
    pid, s = pilot(world, WARDEN)
    undock(world, pid, s)
    v = world.spawn_vex(s.sx, s.sy, ahead(s, 1200))
    s.target = v.id
    world.action(pid, Action.NEXT_WEAPON)
    world.set_input(pid, 1, Controls.FIRE)
    world.step()
    world.set_input(pid, 2, 0)
    (rk,) = [r for r in world.rockets.values() if r.owner == pid]
    for _ in range(4):
        world.step()
    assert 2 <= len(rk.trail) <= S.ROCKET_TRAIL
    for _ in range(80):
        world.step()
        if rk.id not in world.rockets:
            break
    assert any(e.kind == FX.BLAST for e in world.effects)


def test_view_draws_fire_and_explosions_as_sprites(world):
    clear_vex(world)
    pid, s = pilot(world)
    undock(world, pid, s)
    v = world.spawn_vex(s.sx, s.sy, ahead(s, 900))
    world.set_input(pid, 1, Controls.FIRE)
    world.step()
    world.step()
    keys = [k[0] for k in sprite_keys(world, pid, world.view_msg(pid))]
    assert "bolt" in keys
    world._effect(s.sx, s.sy, v.pos, FX.DEATH, 40.0)
    keys = [k[0] for k in sprite_keys(world, pid, world.view_msg(pid))]
    assert "fx" in keys
    assert len(P.encode(world.view_msg(pid))) <= P.MAX_FRAME + 2


def test_fire_layers_above_ships_and_own_hits_hide_in_the_cockpit(world):
    clear_vex(world)
    pid, s = pilot(world)
    undock(world, pid, s)
    v = world.spawn_vex(s.sx, s.sy, ahead(s, 400))
    world._effect(s.sx, s.sy, v.pos, FX.BLAST, 30.0, on=v.id)
    s.third_person = True
    world._effect(s.sx, s.sy, s.pos, FX.SPARK, 9.0, on=s.id)
    view = world.view_msg(pid)
    es = world.players[pid].sprites.entries
    order = [es[p.args[0]].key[0] for p in view.prims if p.op == P.Op.SPRITE]
    assert order.index("fx") < order.index("mesh")        # drawn over the ships
    assert sum(1 for k in order if k == "fx") == 2
    s.third_person = False
    view = world.view_msg(pid)
    order = [es[p.args[0]].key for p in view.prims if p.op == P.Op.SPRITE]
    assert sum(1 for k in order if k[0] == "fx") == 1      # not the hit on our own hull


def test_laser_needs_capacitor(world):
    clear_vex(world)
    pid, s = pilot(world)
    world.spawn_vex(s.sx, s.sy, ahead(s, 600))
    for m in s.hull.modules:
        if m.part in SH.GENERATORS:
            m.hp = 0
    s.capacitor = 1.0
    world.set_input(pid, 1, Controls.FIRE)
    world.step()
    assert not events(world.drain(pid), EventKind.HIT) and not world.bolts


def test_weapons_need_weapon_power(world):
    clear_vex(world)
    pid, s = pilot(world)
    world.spawn_vex(s.sx, s.sy, ahead(s, 600))
    world.set_power(pid, System.WEAPONS, 0)
    world.set_input(pid, 1, Controls.FIRE)
    world.step()
    assert not world.bolts


def test_laser_misses_outside_cone_and_range(world):
    clear_vex(world)
    pid, s = pilot(world)
    off = world.spawn_vex(s.sx, s.sy, ahead(s, 600, right=200))     # ~18 deg
    far = world.spawn_vex(s.sx, s.sy, ahead(s, S.LASER_RANGE + 200))
    world.set_input(pid, 1, Controls.FIRE)
    world.step()
    world.set_input(pid, 2, 0)
    assert all(b.target == 0 for b in world.bolts.values())
    for _ in range(int(S.LASER_RANGE * 1.2 / (S.LASER_BOLT_SPEED * S.TICK)) + 2):
        world.step()
    hits = [e for e in events(world.drain(pid), EventKind.HIT) if e.a in (off.id, far.id)]
    assert not hits and not any(b.owner == pid for b in world.bolts.values())
    assert off.hull.integrity == far.hull.integrity == 1.0


def test_weapon_groups_and_rocket_kill(world):
    clear_vex(world)
    pid, s = pilot(world, WARDEN)
    clear_of_waypoint(world, s)
    v = world.spawn_vex(s.sx, s.sy, ahead(s, 2500))
    s.target = v.id
    world.action(pid, Action.NEXT_WEAPON)
    assert s.weapons[s.weapon_sel].part == PartId.ROCKET_POD
    pods = [w for w in s.weapons if w.part == PartId.ROCKET_POD]
    assert [w.mag for w in pods] == [SH.POD_ROCKETS] * 2
    s.cargo[SH.ItemId.ROCKET] = 20
    world.set_input(pid, 1, Controls.FIRE)
    world.step()
    assert sorted(w.mag for w in pods) == [3, 4] and len(world.rockets) == 1   # one per tick
    world.step()
    assert [w.mag for w in pods] == [3, 3]                      # second pod alternates
    for _ in range(400):
        world.step()
        if v.id not in world.ships:
            break
    assert v.id not in world.ships
    world.set_input(pid, 2, 0)
    world.action(pid, Action.NEXT_WEAPON)
    assert s.weapons[s.weapon_sel].part == PartId.LASER


def test_rocket_damage_is_mostly_explosive():
    d = S.ROCKET_DAMAGE
    assert d.explosive > 3 * d.kinetic and d.thermal == 0


def test_damage_routes_to_facing_section(world):
    pid, s = pilot(world)
    before = [x.structure + x.armor for x in s.hull.sections]
    world.damage(s, s.frame.right, Damage(kinetic=10), 0)
    after = [x.structure + x.armor for x in s.hull.sections]
    changed = [i for i in range(6) if after[i] != before[i]]
    assert changed == [Section.STARBOARD]


def test_module_loss_message_and_status(world):
    pid, s = pilot(world)
    s.hull.sections[Section.FORE].armor = 0
    world.damage(s, s.frame.fwd, Damage(kinetic=80), 0)
    assert any("offline" in t for t in texts(world.drain(pid)))
    st = world.status_msg(pid)
    assert st.weapons[0].state == P.WeaponState.OFFLINE
    assert st.sections[Section.FORE].structure == 0


def test_player_destroyed_and_respawn_free(world):
    clear_vex(world)
    pid, s = pilot(world)
    credits = world.players[pid].credits
    s.sx, s.sy = 3, 3
    s.hull.sections[Section.DORSAL].armor = 0
    world.damage(s, s.frame.up, Damage(kinetic=500), 0)
    st = world.status_msg(pid)
    assert st.flags & StatusFlags.DESTROYED and st.hull == 0
    assert any("Insurance" in t for t in texts(world.drain(pid)))
    assert pid not in [c.id for c in world.contacts_msg(pid).contacts]
    run(world, S.RESPAWN_TICKS)
    assert events(world.drain(pid), EventKind.RESPAWN)
    info, _, _ = world.galaxy.nearest_station(3, 3)
    assert (s.sx, s.sy) == (info.sx, info.sy)
    assert world.status_msg(pid).hull == 100 and not s.destroyed
    assert world.players[pid].credits == credits


def test_docking_repairs_and_restocks(world):
    clear_vex(world)
    pid, s = pilot(world)
    pod = next(w for w in s.weapons if w.part == PartId.ROCKET_POD)
    pod.mag = 0
    s.capacitor = 0.0
    s.hull.sections[Section.AFT].structure = 5
    info, idx, station = world.galaxy.nearest_station(s.sx, s.sy)
    s.pos = V.add(station.pos, (station.radius + 100, 0, 0))
    s.vel, s.set_speed = V.ZERO, 0.0
    world.step()
    assert s.docked is None                  # docking is the pilot's call: [y=]
    world.action(pid, Action.DOCK_ORBIT)
    assert s.docked is not None
    assert events(world.drain(pid), EventKind.DOCKED)
    assert world.status_msg(pid).flags & StatusFlags.DOCKED
    run(world, ticks(6.0))
    assert s.hull.sections[Section.AFT].structure == 40
    assert pod.mag == 0                     # no free rearm: buy rockets (TRADE)
    assert s.capacitor == s.hull.stats.capacitor
    world.action(pid, Action.SPEED_UP)
    assert s.docked is None


def test_no_docking_while_moving(world):
    clear_vex(world)
    pid, s = pilot(world)
    info, idx, station = world.galaxy.nearest_station(s.sx, s.sy)
    s.pos = V.add(station.pos, (station.radius + 100, 0, 0))
    s.vel = V.mul(s.frame.fwd, 20.0)         # under 30 m/s: docks at once
    s.set_speed = 20.0
    world.action(pid, Action.DOCK_ORBIT)
    assert s.docked == idx and s.speed == 0.0 and s.set_speed == 0.0


def test_a_hit_does_not_undock(world):
    """Docking is the pilot's choice ([y=]); fire does not knock a ship out
    of dock (and off the Supplies screen)."""
    clear_vex(world)
    pid, s = pilot(world)
    idx = dock(world, s)
    hull = s.hull.sections[Section.AFT].structure
    assert world.damage(s, V.mul(s.frame.fwd, -1.0), Damage(kinetic=8.0), 0)
    assert s.hull.sections[Section.AFT].structure < hull
    run(world, 2)
    assert s.docked == idx


def test_docking_too_fast_slows_down_first(world):
    clear_vex(world)
    pid, s = pilot(world)
    info, idx, station = world.galaxy.nearest_station(s.sx, s.sy)
    s.pos = V.add(station.pos, (station.radius + 100, 0, 0))
    s.vel, s.set_speed = V.mul(s.frame.fwd, 60.0), 60.0
    world.action(pid, Action.DOCK_ORBIT)
    assert s.docked is None and s.set_speed == 0.0
    assert "Docking: slowing down." in texts(world.drain(pid))
    for _ in range(100):
        world.step()
        if s.docked is not None:
            break
    assert s.docked == idx and s.dock_req is None
    # throttling up while slowing cancels it
    world.action(pid, Action.SPEED_UP)
    s.vel, s.set_speed = V.mul(s.frame.fwd, 60.0), 60.0
    world.action(pid, Action.DOCK_ORBIT)
    world.action(pid, Action.SPEED_UP)
    world.step()
    assert s.docked is None and s.dock_req is None
    assert "Docking cancelled." in texts(world.drain(pid))


def _near_planet(world, s, radii=3.0):
    info = world.galaxy.sector(s.sx, s.sy)
    idx, b = next((i, b) for i, b in enumerate(info.bodies) if b.kind == BodyKind.PLANET)
    s.pos = V.add(b.pos, (b.radius * radii, 0.0, 0.0))
    s.vel, s.set_speed, s.course = V.ZERO, 0.0, None
    s.frame = V.Frame((0.0, 1.0, 0.0))
    return idx, b


def test_orbital_speed_is_real():
    # Earth: 7.9 km/s at the surface, 4.6 km/s three radii out
    assert S.orbital_speed(6_371e3, 6_371e3) == pytest.approx(7_900, rel=0.02)
    assert S.orbital_speed(6_371e3, 3 * 6_371e3) == pytest.approx(4_560, rel=0.02)
    # a gas giant the size of Jupiter: about 42 km/s at the cloud tops
    assert S.orbital_speed(69_911e3, 69_911e3) == pytest.approx(42_000, rel=0.05)


def test_orbit_a_planet(world):
    clear_vex(world)
    pid, s = pilot(world)
    idx, b = _near_planet(world, s)
    world.action(pid, Action.DOCK_ORBIT)
    o = s.orbit
    assert o is not None and o.body == idx
    assert o.radius == pytest.approx(3 * b.radius)
    assert world.status_msg(pid).flags & StatusFlags.ORBIT
    assert any(t.startswith("Orbit: Planet 1, ") for t in texts(world.drain(pid)))
    info = world.galaxy.sector(s.sx, s.sy)
    start = V.sub(s.pos, world.body_pos(info, idx))     # (the planet moves on: so does the orbit)
    run(world, ticks(10.0))                   # a short arc at constant height
    now = V.sub(s.pos, world.body_pos(info, idx))
    assert V.length(now) == pytest.approx(o.radius, rel=1e-6)
    assert V.dist(now, start) == pytest.approx(o.speed * 10.0, rel=0.01)
    assert s.speed == pytest.approx(o.speed)
    assert V.dot(s.vel, now) == pytest.approx(0.0, abs=1e-3 * o.speed * o.radius)
    # the pilot can look around without leaving orbit
    world.set_input(pid, 1, Controls.YAW_LEFT)
    run(world, 5)
    world.set_input(pid, 2, 0)
    assert s.orbit is o
    # [y=] again leaves orbit, cruising on at the orbital speed (engine permitting)
    world.action(pid, Action.DOCK_ORBIT)
    assert s.orbit is None and not world.status_msg(pid).flags & StatusFlags.ORBIT
    assert s.set_speed == pytest.approx(min(o.speed, world.sublight_cap(s)))


@pytest.mark.parametrize("leave", ["speed", "all_stop", "warp", "course"])
def test_flying_off_leaves_orbit(world, leave):
    clear_vex(world)
    pid, s = pilot(world, COURIER)
    _near_planet(world, s)
    world.action(pid, Action.DOCK_ORBIT)
    assert s.orbit is not None
    if leave == "speed":
        world.action(pid, Action.SPEED_UP)
    elif leave == "all_stop":
        world.action(pid, Action.ALL_STOP)
        assert s.set_speed == 0.0
    elif leave == "warp":                    # high orbit is inside the planet's gravity well
        world.action(pid, Action.WARP)
        assert not s.warp and s.orbit is not None
        assert any(t.startswith("Gravity well: Planet 1") for t in texts(world.drain(pid)))
        return
    else:
        assert world.set_course(pid, s.sx, s.sy, 0xFF)
    assert s.orbit is None


def test_nothing_to_dock_with_or_orbit(world):
    clear_vex(world)
    pid, s = pilot(world)
    _near_planet(world, s, radii=S.ORBIT_RANGE + 0.5)
    world.action(pid, Action.DOCK_ORBIT)
    assert s.orbit is None and s.docked is None
    # nothing to dock with: the station screen for space (found one here)
    (p,) = [m for m in world.drain(pid) if isinstance(m, P.Panel)]
    assert p.panel == P.PanelId.SPACE and p.flags & P.PANEL_SHOW


def test_orbit_needs_sublight(world):
    clear_vex(world)
    pid, s = pilot(world, COURIER)
    _near_planet(world, s)
    s.warp = True
    world.action(pid, Action.DOCK_ORBIT)
    assert s.orbit is None
    assert "Drop out of warp first." in texts(world.drain(pid))


def test_respawn_clears_orbit(world):
    clear_vex(world)
    pid, s = pilot(world)
    _near_planet(world, s)
    world.action(pid, Action.DOCK_ORBIT)
    world._respawn(s)
    assert s.orbit is None


# ---- AI, training ---------------------------------------------------------

def test_vex_pursues_and_fires(world):
    clear_vex(world)
    pid, s = pilot(world)
    clear_of_waypoint(world, s)
    v = world.spawn_vex(s.sx, s.sy, ahead(s, -6000))
    v.hostile.add(pid)                       # (it has already made up its mind)
    d0 = world.dist(v, s)
    msgs = []
    for _ in range(300):
        world.step()
        msgs += world.drain(pid)
    assert world.dist(v, s) < d0
    assert any(h.a == pid for h in events(msgs, EventKind.HIT))
    assert s.hull.integrity < 1.0


def test_vex_ignore_ships_in_warp(world):
    clear_vex(world)
    pid, s = pilot(world, COURIER)
    undock(world, pid, s)
    world.action(pid, Action.WARP)
    v = world.spawn_vex(s.sx, s.sy, ahead(s, 1000))
    world.step()
    assert v.target == 0


def test_vex_idle_far_from_players(world):
    clear_vex(world)
    v = world.spawn_vex(3, 3, (0.0, 0.0, 0.0))
    p0 = v.pos
    run(world, 20)
    assert v.pos == p0


def test_garrisons_activate_near_players(world):
    pid, s = pilot(world)
    s.docked = None
    s.sx, s.sy = 40, 40
    s.pos = (SECTOR_HALF - 1.0, 0.0, 0.0)
    s.frame = V.Frame((1.0, 0.0, 0.0))
    s.vel = (100.0, 0.0, 0.0)
    s.set_speed = 100.0
    world.step()
    assert (41, 40) in world.active and (42, 41) in world.active


def test_training_drone_spawn_and_respawn():
    sim = S.Sim(Galaxy(7470), training_drones=True)
    clear_vex(sim)
    pid, s = pilot(sim)
    drones = [o for o in sim.ships.values() if o.training]
    assert len(drones) == 1
    d = drones[0]
    assert math.degrees(V.angle_between(s.frame.fwd, sim.rel(s, d))) < 15   # off the nose
    kill(sim, d, pid, s)
    assert d.id not in sim.ships
    msgs = sim.drain(pid)
    assert any("drone down" in t for t in texts(msgs))
    assert not events(msgs, EventKind.CREDITS)              # no bounty on drones
    assert sim.players[pid].missions_done == 0
    run(sim, S.TRAINING_RESPAWN_TICKS)
    drones = [o for o in sim.ships.values() if o.training]
    assert len(drones) == 1 and drones[0].owner == pid


def test_training_drones_are_per_pilot_and_leave_with_them():
    sim = S.Sim(Galaxy(7470), training_drones=True)
    clear_vex(sim)
    a, _ = pilot(sim, name="A")
    b, _ = pilot(sim, name="B")
    owners = sorted(o.owner for o in sim.ships.values() if o.training)
    assert owners == sorted([a, b])
    sim.remove_player(a)
    assert [o.owner for o in sim.ships.values() if o.training] == [b]


def test_training_drone_never_fires_rockets():
    sim = S.Sim(Galaxy(7470), training_drones=True)
    clear_vex(sim)
    pilot(sim)
    for _ in range(300):
        sim.step()
        assert not any(r.faction == ContactKind.HOSTILE for r in sim.rockets.values())


def test_garrison_respawns_when_no_one_near(world):
    garrisons(world)
    garrison = next(v for v in world.ships.values() if v.garrison is not None)
    key = garrison.garrison
    n = sum(1 for v in world.ships.values() if v.garrison == key)
    del world.ships[garrison.id]
    world.vex_timers[(key[0], key[1])] = 2
    run(world, 2)
    assert sum(1 for v in world.ships.values() if v.garrison == key) == n


# ---- scan, missions, credits ---------------------------------------------------

def test_longscan_radius_depends_on_sensors(world):
    pid, s = pilot(world)
    near = {(x, y) for x in range(HOME[0] - 3, HOME[0] + 4) for y in range(HOME[1] - 3, HOME[1] + 4)}
    st = world.players[pid]

    def reach(k):          # what it knows beyond the radius comes after all within it
        got = [max(abs(e.sx - s.sx), abs(e.sy - s.sy)) for e in world.drain(pid)[0].entries]
        n = (2 * k + 1) ** 2
        assert len(got) == len(near) and max(got[:n]) == k and min(got[n:]) == k + 1
    assert world.request_scan(pid)
    assert [(e.sx, e.sy) for e in world.drain(pid)[0].entries] == [HOME]    # nowhere else yet
    s.scan_cd, st.charted = 0, set(near)
    assert world.request_scan(pid)
    assert not world.request_scan(pid)           # cooldown
    ls = world.drain(pid)[0]
    assert isinstance(ls, P.LongScan) and len(ls.entries) == P.MAX_SCAN
    home = next(e for e in ls.entries if (e.sx, e.sy) == HOME)
    assert home.stations >= 1 and home.hostiles >= 1    # (one per post until reinforced)
    s.scan_cd = 0
    world.set_power(pid, System.SENSORS, 2)
    world.request_scan(pid)
    reach(1)


def test_mission_orders_name_a_body(world):
    pid = world.add_player("A")
    world.launch(pid, PATROL)
    orders = [t for t in texts(world.drain(pid)) if "PATROL ORDERS" in t]
    assert orders and "Planet" in orders[0] and f"sector {HOME[0]},{HOME[1]}" in orders[0]
    m = world.players[pid].mission
    info = world.galaxy.sector(*m.sector)
    assert info.bodies[m.body].kind == BodyKind.PLANET
    # ...and STATUS carries it for the chart
    st = world.status_msg(pid)
    assert (st.patrol_sx, st.patrol_sy, st.patrol_body, st.patrol_done, st.patrol_need) \
        == (*m.sector, m.body, 0, m.required)


def test_bounty_and_mission_pay(world):
    pid, s = pilot(world)
    clear_of_waypoint(world, s)
    garrisons(world)
    st = world.players[pid]
    m = st.mission
    targets = [v for v in world.ships.values()
               if v.garrison == (m.sector[0], m.sector[1], m.body)][:m.required]
    c0 = st.credits
    for k, v in enumerate(targets):
        if k:
            assert world.status_msg(pid).patrol_done == k
        kill(world, v, pid, s)
    assert world.status_msg(pid).patrol_body == 0xFF      # done: no patrol on the chart
    msgs = world.drain(pid)
    reasons = [p.b for p in events(msgs, EventKind.CREDITS)]
    assert reasons == [CreditReason.BOUNTY] * m.required + [CreditReason.MISSION]
    level = targets[0].level
    pay = max(S.MISSION_PAY_MIN, round(S.MISSION_PAY_PER_LEVEL * level * m.required))
    bounty = st.credits - c0 - pay
    assert (S.BOUNTY - S.BOUNTY_SPREAD) * m.required <= bounty \
        <= (S.BOUNTY + S.BOUNTY_SPREAD) * m.required
    assert st.credits_dirty
    assert any("MISSION COMPLETE" in t for t in texts(msgs))
    assert st.missions_done == 1 and st.mission is None and st.record_dirty
    assert any(f"MISSION COMPLETE: {pay} cr" in x for x in texts(msgs))
    assert world.status_msg(pid).credits == st.credits


def test_kills_outside_the_mission_pay_only_bounty(world):
    clear_vex(world)
    pid, s = pilot(world)
    clear_of_waypoint(world, s)
    st = world.players[pid]
    c0 = st.credits
    v = world.spawn_vex(s.sx, s.sy, ahead(s, 5000))
    kill(world, v, pid, s)
    assert S.BOUNTY - S.BOUNTY_SPREAD <= st.credits - c0 <= S.BOUNTY + S.BOUNTY_SPREAD
    assert st.missions_done == 0
    assert [p.b for p in events(world.drain(pid), EventKind.CREDITS)] == [CreditReason.BOUNTY]
    assert not any(k.kind == ContactKind.CACHE for k in world.contacts_msg(pid).contacts)


# ---- client assets ------------------------------------------------------------

def tetra():
    return P.WireModel([(40, 0, 0), (-20, 30, 0), (-20, -30, 0), (-20, 0, 25)],
                       [(0, 1, 0, 0), (0, 2, 0, 0), (0, 3, 4, 0), (1, 2, 1, 0),
                        (1, 3, 1, 5), (2, 3, 1, 0)])


def test_manifest_filters_bad_entries(world):
    pid = world.add_player("A")
    # only the ship (model/mesh/texture) and the palette can be customised
    assert world.set_manifest(pid, [(0, AssetFormat.TEXTURE), (1, AssetFormat.TEXTURE),
                                    (4, AssetFormat.MODEL), (7, AssetFormat.PALETTE),
                                    (7, AssetFormat.MODEL), (40, AssetFormat.TEXTURE), (2, 9)])
    st = world.players[pid]
    assert st.formats == {0: AssetFormat.TEXTURE, 7: AssetFormat.PALETTE}
    assert st.texture(0) is None                       # listed, not uploaded yet
    give_textures(world, pid, [0])
    assert st.texture(0) is not None
    assert not world.set_manifest(pid, [(AssetTag.SHIP, AssetFormat.PALETTE), (3, 2)])


def test_only_ship_and_palette_uploads_are_accepted(world):
    pid = world.add_player("A")
    st = world.players[pid]
    tex = bytes([AssetFormat.TEXTURE, 2, 2, 1, 2, 3, 4])
    for tag in (1, 2, 3, 4, 5, 6, 8, 31):
        assert "only your ship" in world.asset_chunk(pid, P.Asset(tag, len(tex), 0, tex))
    assert st.uploads == {} and st.textures == {}
    # a chunk of an unknown tag is dropped without buffering
    assert world.asset_chunk(pid, P.Asset(3, 100, 0, bytes(10))) is False and st.uploads == {}
    pal = bytes([AssetFormat.PALETTE, 1, 1, 2, 3])
    assert world.asset_chunk(pid, P.Asset(AssetTag.SHIP, len(pal), 0, pal)) == \
        "wrong format for this tag"
    assert world.asset_chunk(pid, P.Asset(AssetTag.PALETTE, len(tex), 0, tex)) == \
        "wrong format for this tag"
    assert world.asset_chunk(pid, P.Asset(AssetTag.SHIP, len(tex), 0, tex)) is None
    assert world.asset_chunk(pid, P.Asset(AssetTag.PALETTE, len(pal), 0, pal)) is None


def test_set_model_validates(world):
    pid = world.add_player("A")
    assert world.set_model(pid, 0, tetra()) is None
    bad = P.WireModel([(0, 0, 0)], [(0, 5, 0, 0)])
    assert world.set_model(pid, 4, bad) is not None
    assert world.players[pid].model(4) is None
    assert world.set_model(9999, 0, tetra()) == "not joined"


def _custom_skiff(world, name="A"):
    pid = world.add_player(name)
    world.set_manifest(pid, [(AssetTag.SHIP, AssetFormat.MODEL)])
    world.set_model(pid, AssetTag.SHIP, tetra())
    s = world.launch(pid, PATROL)
    undock(world, pid, s)
    return pid, s


def test_custom_ship_model_is_shared_with_other_players(world):
    clear_vex(world)
    pid, s = _custom_skiff(world)
    model, tex = world._model_for(s, world.players[pid])
    assert isinstance(model, dict) and tex is None
    assert len(model["verts"]) == 4                  # the uploaded tetrahedron
    # other pilots see the owner's ship as uploaded ...
    pid2, _ = pilot(world, name="B")
    model2, tex2 = world._model_for(s, world.players[pid2])
    assert tex2 is None and len(model2["verts"]) == 4
    assert world._model_for(s, None) == (s.model, None)
    assert len(P.encode(world.view_msg(pid))) <= P.MAX_FRAME + 2
    # ... until the owner disconnects: nothing of the upload is kept
    world.remove_player(pid)
    assert pid not in world.players and s.id not in world.ships


def test_stock_only_server_shows_only_default_art_to_others(world):
    clear_vex(world)
    world.stock_only = True
    pid, s = _custom_skiff(world)
    pid2, _ = pilot(world, name="B")
    assert len(world._model_for(s, world.players[pid])[0]["verts"]) == 4   # own view
    model2, _ = world._model_for(s, world.players[pid2])
    assert len(model2["verts"]) == len(DF.skiff()["verts"])


def test_custom_textures_are_shared_in_the_viewers_palette(world):
    clear_vex(world)
    pid = world.add_player("A")
    world.set_manifest(pid, [(AssetTag.SHIP, AssetFormat.TEXTURE)])
    give_textures(world, pid, [AssetTag.SHIP])
    s = world.launch(pid, PATROL)
    own = world._model_for(s, world.players[pid])[1]
    pid2, _ = pilot(world, name="B")
    seen = world._model_for(s, world.players[pid2])[1]
    assert own is not None and seen is own           # same RGB look, any palette


def test_vex_are_always_stock_art(world):
    pid = world.add_player("A")
    world.set_manifest(pid, [(5, AssetFormat.MODEL)])          # the retired VEX tag
    world.set_model(pid, 5, tetra())
    garrisons(world)
    vex = next(o for o in world.ships.values() if o.kind == ContactKind.HOSTILE)
    model, tex = world._model_for(vex, world.players[pid])
    assert tex is None and len(model["verts"]) == len(DF.vex_raider()["verts"])


def test_takedown_strike_hides_custom_ship_from_others(world, tmp_path):
    from expance_server.policy import AssetPolicy
    world.policy = AssetPolicy(tmp_path / "asset_policy.json")
    clear_vex(world)
    pid, s = _custom_skiff(world, name="Ace")
    pid2, _ = pilot(world, name="B")
    assert len(world._model_for(s, world.players[pid2])[0]["verts"]) == 4
    world.policy.strike("ACE", "test notice")
    assert len(world._model_for(s, world.players[pid2])[0]["verts"]) != 4
    assert len(world._model_for(s, world.players[pid])[0]["verts"]) == 4   # owner still


def test_repeat_infringer_assets_are_refused(world, tmp_path):
    from expance_server.policy import REPEAT_INFRINGER, AssetPolicy
    world.policy = AssetPolicy(tmp_path / "asset_policy.json")
    for _ in range(REPEAT_INFRINGER):
        world.policy.strike("Ace")
    pid = world.add_player("Ace")
    assert world.set_manifest(pid, [(AssetTag.SHIP, AssetFormat.MODEL)]) is False
    st = world.players[pid]
    assert st.formats == {}
    msg = P.Asset(AssetTag.SHIP, 10, 0, bytes(10))
    assert "disabled" in world.asset_chunk(pid, msg)
    assert st.models == {} and st.uploads == {}


def test_palette_asset_replaces_art_colours_and_resets_sprites(world):
    pid = world.add_player("A")
    st = world.players[pid]
    old = st.sprites
    value = bytes([AssetFormat.PALETTE, 2, 255, 0, 0, 0, 255, 0])
    assert world.set_palette(pid, value) is None
    assert st.sprites is not old and st.palette.rgb[20].tolist() == [255, 0, 0]
    assert st.palette.rgb[22].tolist() == DF.ART_PALETTE[2].tolist()
    msg = world.palette_msg(pid)
    assert msg.first == P.ART_BASE and msg.rgb[:6] == bytes([255, 0, 0, 0, 255, 0])
    for bad in (bytes([AssetFormat.PALETTE, 0]), bytes([AssetFormat.PALETTE, 2, 1, 2, 3]),
                bytes([AssetFormat.PALETTE, 237]) + bytes(711)):
        assert world.set_palette(pid, bad) is not None


def _heavy_model(nverts: int = 64, nedges: int = 128) -> P.WireModel:
    """The largest model the protocol allows: a 64-point ring, 128 edges."""
    verts = [(int(100 * math.cos(2 * math.pi * k / nverts)),
              int(100 * math.sin(2 * math.pi * k / nverts)), (k % 4) * 10 - 15)
             for k in range(nverts)]
    edges = [(k % nverts, (k * 7 + 1) % nverts, 255, 0) for k in range(nedges)]
    return P.WireModel(verts, edges)


def test_heavy_models_do_not_crowd_out_planets(world):
    # the launch view looks past the home station at its planet; maximal ship
    # and station models must leave room for the planet (1-2 primitives)
    clear_vex(world)
    for third in (False, True):
        pid = world.add_player(f"H{len(world.players)}")
        assert world.set_model(pid, AssetTag.SHIP, _heavy_model()) is None
        s = world.launch(pid, PATROL)
        s.third_person = third
        info = world.galaxy.sector(*HOME)
        planet = min((b for b in info.bodies if b.kind == BodyKind.PLANET),
                     key=lambda b: V.dist(b.pos, s.pos))
        s.frame = V.Frame(V.sub(planet.pos, s.pos))
        # the first VIEWs spend the sprite budget on the station; once the
        # cache is warm the planet sprite must still make it in
        for _ in range(6):
            v = world.view_msg(pid)
            used = sum(1 + P.OP_SIZES[P.Op(p.op)] for p in v.prims)
            assert used <= VW.BYTE_BUDGET and len(P.encode(v)) <= P.MAX_FRAME + 2
        assert any(str(k[1]).startswith("planet:") for k in sprite_keys(world, pid, v))
        assert len(P.encode(v)) <= P.MAX_FRAME + 2
        world.remove_player(pid)


def test_ship_texture_becomes_a_sprite_and_scenery_stays_stock(world):
    clear_vex(world)
    pid = world.add_player("A")
    world.set_manifest(pid, [(AssetTag.SHIP, AssetFormat.TEXTURE)])
    give_textures(world, pid, [AssetTag.SHIP, 1, 2, 3])   # 1-3: retired scenery tags
    s = world.launch(pid, PATROL)
    undock(world, pid, s)
    s.third_person = True
    assert textures(world, pid, world.view_msg(pid)) == {AssetTag.SHIP}
    info = world.galaxy.sector(*HOME)
    s.third_person = False
    s.pos = next(b for b in info.bodies if b.kind == BodyKind.ASTEROIDS).pos
    keys = set()
    for d in ((1.0, 0, 0), (0, 1.0, 0), (-1.0, 0, 0), (0, -1.0, 0)):
        s.frame = V.Frame(d)
        v = world.view_msg(pid)
        assert not textures(world, pid, v)
        keys |= {str(k[1]) for k in sprite_keys(world, pid, v)}
    assert any(k.startswith("rock:") for k in keys)


# ---- outgoing views -------------------------------------------------------

def test_view_and_contacts_fit_and_encode(world):
    pid, s = pilot(world, WARDEN)
    for i in range(40):
        world.spawn_vex(s.sx, s.sy, ahead(s, 1500 + 40 * i, right=(i % 7 - 3) * 60))
    world.set_input(pid, 1, Controls.FIRE)
    for cam in (True, False):
        s.third_person = cam
        run(world, 3)
        v = world.view_msg(pid)
        assert len(P.encode(v)) <= P.MAX_FRAME + 2 and len(v.prims) <= P.MAX_PRIMS
        c = world.contacts_msg(pid)
        assert len(c.contacts) == P.MAX_CONTACTS
        assert c.contacts[0].kind == ContactKind.STATION
        d = [x.range_m for x in c.contacts[1:]]
        assert d == sorted(d)
        P.encode(world.status_msg(pid))


def test_sensor_level_limits_contacts(world):
    clear_vex(world)
    pid, s = pilot(world)
    full = world.detect_range(s)
    assert full == S.SENSOR_BASE * S.SHIP_DETECT          # bridge sensors: 1000 km
    v = world.spawn_vex(s.sx, s.sy, ahead(s, full * 0.8))
    world.step()
    assert any(c.id == v.id for c in world.contacts_msg(pid).contacts)
    world.set_power(pid, System.SENSORS, 5)
    world.step()
    assert not any(c.id == v.id for c in world.contacts_msg(pid).contacts)


def test_view_renders_neighbour_stars(world):
    g = world.galaxy
    sx = next(x for x in range(HOME[0], HOME[0] + 60)
              if g.sector(x + 1, HOME[1]).count(BodyKind.STAR))
    pid, s = pilot(world)
    s.docked = None
    s.sx = sx
    s.pos = (SECTOR_HALF - 10.0, 0.0, 0.0)
    s.frame = V.Frame((1.0, 0.0, 0.0))
    v = world.view_msg(pid)       # the next sector's star dead ahead
    star = DF.star_kind(g.sector(sx + 1, HOME[1]).bodies[0].look)
    assert any(p.op == P.Op.DISC and p.args[0] == star.core and p.args[3] == 1 for p in v.prims)
    assert not any(p.op == P.Op.RING and p.args[0] == star.ring for p in v.prims)      # not a second sun


def test_tick_wraps(world):
    world.ticks = 0xFFFF
    world.step()
    assert world.tick == 0


def test_every_sprite_in_a_view_was_sent_first(world):
    """Approach the home planet with textures: VIEWs keep referencing only
    slots whose data went out earlier (or in the same batch, before)."""
    clear_vex(world)
    pid = world.add_player("A")
    s = world.launch(pid, PATROL)
    info = world.galaxy.sector(*HOME)
    planet = min((b for b in info.bodies if b.kind == BodyKind.PLANET),
                 key=lambda b: V.dist(b.pos, s.pos))
    have: dict[int, tuple] = {}                 # slot -> (base, len) fully received
    partial: dict[int, bytearray] = {}
    seen_sprites = 0
    for k in range(40):
        f = 0.6 + 0.01 * k
        s.pos = V.add(planet.pos, V.mul(V.sub(s.pos, planet.pos), 0.97 if k else f))
        s.frame = V.Frame(V.sub(planet.pos, s.pos))
        msgs = world.view_msgs(pid)
        for m in msgs[:-1]:
            assert isinstance(m, P.Sprite)
            for slot, (b, n) in list(have.items()):  # overwritten bytes kill a slot
                if b < m.base + m.at + len(m.data) and m.base + m.at < b + n:
                    del have[slot]
            have.pop(m.slot, None)
            buf = partial.setdefault(m.slot, bytearray()) if m.at else partial.__setitem__(m.slot, bytearray()) or partial[m.slot]
            buf += m.data
            if m.at + len(m.data) == m.length:
                have[m.slot] = (m.base, m.length)
                del partial[m.slot]
        v = msgs[-1]
        for p in v.prims:
            if p.op == P.Op.SPRITE:
                seen_sprites += 1
                assert p.args[0] in have, f"frame {k}: slot {p.args[0]} not loaded"
        assert len(P.encode(v)) <= P.MAX_FRAME + 2
    assert seen_sprites > 20


# ---- ammunition, cargo, trading, laser gimbal ----------------------------

def dock(world, s):
    info, idx, station = world.galaxy.nearest_station(s.sx, s.sy)
    s.pos = V.add(station.pos, (station.radius + 100, 0, 0))
    s.vel, s.set_speed = V.ZERO, 0.0
    world.action(s.id, Action.DOCK_ORBIT)
    world.step()
    assert s.docked is not None
    return idx


def test_pods_reload_from_the_hold_until_it_is_empty(world):
    clear_vex(world)
    pid, s = pilot(world)
    pod = next(w for w in s.weapons if w.part == PartId.ROCKET_POD)
    pod.mag = 0
    s.cargo[SH.ItemId.ROCKET] = 2
    run(world, SH.POD_RELOAD_TICKS - 1)
    assert pod.mag == 0
    run(world, 1)
    assert pod.mag == 1 and s.cargo[SH.ItemId.ROCKET] == 1
    run(world, SH.POD_RELOAD_TICKS * 3)
    assert pod.mag == 2 and SH.ItemId.ROCKET not in s.cargo      # hold empty: stops
    st = world.status_msg(pid).weapons[1]
    assert (st.ammo, st.reserve) == (2, 0)
    assert world.players[pid].cargo_dirty


def test_firing_empties_the_magazine_without_a_hold_stock(world):
    clear_vex(world)
    pid, s = pilot(world)
    pod = next(w for w in s.weapons if w.part == PartId.ROCKET_POD)
    fired = 0
    for _ in range(SH.POD_ROCKETS + 2):
        pod.cooldown = 0
        fired += world._fire(s, pod)
    assert fired == SH.POD_ROCKETS and pod.mag == 0


def test_buy_and_sell_rockets_when_docked(world):
    clear_vex(world)
    pid, s = pilot(world)
    st = world.players[pid]
    assert "Dock" in world.trade(pid, SH.ItemId.ROCKET, 5).text and not s.cargo
    dock(world, s)
    c0 = st.credits
    m = world.trade(pid, SH.ItemId.ROCKET, 5)
    assert m.text.startswith("Bought 5") and s.cargo == {SH.ItemId.ROCKET: 5}
    assert st.credits == c0 - 5 * 50 and m.credits == st.credits
    assert (m.hold_kg, m.cargo_kg) == (SH.HOLD_KG, 300)
    # every item, module and service is for sale, grouped by category
    assert sorted(r.item for r in m.items) == sorted([i for i in SH.ITEMS if i != SH.ItemId.FREIGHT] + [
        SH.MODULE_ITEM | p for p in SH.STATION_MODULES] + [SH.PRACTICE_ITEM])
    cats = [r.cat for r in m.items]
    assert cats == sorted(cats) and cats[-1] == SH.ItemCat.SERVICES
    assert all(r.cat == SH.ITEMS[r.item].cat for r in m.items if r.item in SH.ITEMS)
    assert all(r.cat == SH.ItemCat.MODULES for r in m.items if r.item & SH.MODULE_ITEM
               and r.item != SH.PRACTICE_ITEM)
    row = next(r for r in m.items if r.item == SH.ItemId.ROCKET)
    assert (row.have, row.mass_kg, row.price, row.sell) == (5, 60, 50, 25)
    assert row.max_buy == (SH.HOLD_KG - 300) // 60
    m = world.trade(pid, SH.ItemId.ROCKET, -2)
    assert m.text.startswith("Sold 2") and s.cargo[SH.ItemId.ROCKET] == 3
    assert st.credits == c0 - 250 + 50
    # the hold limits how many fit; the wallet limits what you can pay for
    m = world.trade(pid, SH.ItemId.ROCKET, 10_000)
    assert SH.cargo_kg(s.cargo) <= SH.HOLD_KG and next(
        r for r in m.items if r.item == SH.ItemId.ROCKET).max_buy == 0
    assert "full" in world.trade(pid, SH.ItemId.ROCKET, 1).text
    world.trade(pid, SH.ItemId.ROCKET, -10_000)
    st.credits = 10
    assert "credits" in world.trade(pid, SH.ItemId.ROCKET, 1).text
    assert "Not sold" in world.trade(pid, 99, 1).text
    assert world.trade(pid, SH.ItemId.ROCKET, 0).text == ""


def test_no_hold_no_cargo(world):
    clear_vex(world)
    pid, s = pilot(world, LANCER)           # lasers only, no hold
    dock(world, s)
    assert "No cargo hold" in world.trade(pid, SH.ItemId.ROCKET, 1).text


def test_cargo_mass_slows_the_ship(world):
    clear_vex(world)
    pid, s = pilot(world)
    a0, t0 = world._accel(s), world._turn_rate(s)
    s.cargo[SH.ItemId.ROCKET] = 160                     # 9.6 t
    assert world._accel(s) == pytest.approx(a0 * 166 / (166 + 9.6))
    assert world._turn_rate(s) < t0


def test_losing_the_hold_loses_its_cargo_and_ammo_cooks_off(world):
    clear_vex(world)
    pid, s = pilot(world)
    s.cargo[SH.ItemId.ROCKET] = 10
    world._cargo_changed(s)
    assert s.hull.volatile
    hold = next(m for m in s.hull.modules if m.part == PartId.CARGO_HOLD)
    hold.hp = 0.0
    world.drain(pid)
    world.step()
    assert not s.cargo and not s.hull.volatile
    assert any("destroyed" in t for t in texts(world.drain(pid)))


def test_commissioning_a_smaller_hold_sells_the_excess(world):
    clear_vex(world)
    pid = world.add_player("A", 1000, {SH.ItemId.ROCKET: 30, 99: 4})
    assert world.players[pid].cargo == {SH.ItemId.ROCKET: 30}     # unknown items dropped
    s = world.launch(pid, LANCER)                                 # no hold
    assert not s.cargo and world.players[pid].credits == 1000 + 30 * 25
    s2_pid = world.add_player("B", 0, {SH.ItemId.ROCKET: 30})
    s2 = world.launch(s2_pid, PATROL)
    assert s2.cargo == {SH.ItemId.ROCKET: 30} and world.players[s2_pid].cargo is s2.cargo


def test_destroyed_ship_loses_its_cargo(world):
    clear_vex(world)
    pid, s = pilot(world)
    clear_of_waypoint(world, s)
    s.cargo[SH.ItemId.ROCKET] = 10
    v = world.spawn_vex(s.sx, s.sy, ahead(s, 500))
    kill(world, s, v.id, v)
    assert not world.players[pid].cargo


def test_lasers_gimbal_onto_the_selected_target(world):
    clear_vex(world)
    pid, s = pilot(world)
    clear_of_waypoint(world, s)
    s.docked = None
    v = world.spawn_vex(s.sx, s.sy, ahead(s, 800, right=800 * math.tan(math.radians(9))))
    laser = next(w for w in s.weapons if w.part == PartId.LASER)
    world._fire(s, laser)
    assert all(b.target == 0 for b in world.bolts.values())          # unselected: a miss
    world.bolts.clear()
    s.target = v.id
    laser.cooldown = 0
    world._fire(s, laser)
    (b,) = world.bolts.values()
    assert b.target == v.id
    world.drain(pid)
    run(world, 10)
    assert [e for e in events(world.drain(pid), EventKind.HIT) if e.a == v.id]
    # beyond the gimbal the selected target is missed too
    world.bolts.clear()
    v.pos = ahead(s, 800, right=800 * math.tan(math.radians(55)))
    laser.cooldown = 0
    world._fire(s, laser)
    assert all(b.target == 0 for b in world.bolts.values())


# ---- Vex only near pilots ----------------------------------------------

def test_a_post_spawns_only_when_a_pilot_comes_near(world):
    pid, s = pilot(world)
    info = world.galaxy.sector(*HOME)
    g = info.garrisons[0]
    key = (HOME[0], HOME[1], g.body)
    run(world, S.VEX_WAKE_TICKS)
    assert key not in world.posts                   # the station is far from it
    assert not [v for v in world.ships.values() if v.garrison == key]
    s.docked = None
    s.pos = V.add(g.pos, (world.wake_range(s) * 0.5, 0.0, 0.0))
    run(world, S.VEX_WAKE_TICKS)
    assert key in world.posts
    assert len([v for v in world.ships.values() if v.garrison == key]) == 1   # one at first
    assert world.reinforce[key] > world.ticks


def still(info):
    """The sector with its bodies stopped (for tests that jump the clock)."""
    import dataclasses
    return dataclasses.replace(info, bodies=tuple(dataclasses.replace(b, rate=0.0)
                                                  for b in info.bodies))


def post_near(world, cap=4):
    """A pilot parked at the home garrison (its cap raised to `cap`), which
    wakes with one Vex. The bodies stand still (the test jumps the clock)."""
    import dataclasses
    real = world.galaxy.sector
    info = still(real(*HOME))
    big = dataclasses.replace(info, garrisons=(dataclasses.replace(info.garrisons[0], count=cap),)
                              + info.garrisons[1:])
    world.galaxy.sector = lambda sx, sy: big if (sx, sy) == HOME else real(sx, sy)
    pid, s = pilot(world)
    g = big.garrisons[0]
    key = (HOME[0], HOME[1], g.body)
    s.docked = None
    s.pos = V.add(g.pos, (world.wake_range(s) * 0.5, 0.0, 0.0))
    s.vel = V.ZERO
    world._wake_vex()
    return pid, s, g, key


def mine(world, key):
    return [v for v in world.ships.values() if v.garrison == key and not v.destroyed]


@pytest.mark.parametrize("rolls,expect", [((0.0, 0.0, 0.0), 4), ((0.0, 0.99), 2),
                                          ((0.99,), 1), ((0.0, 0.3), 2)])
def test_reinforcements_come_one_at_a_time_ever_less_likely(world, rolls, expect, monkeypatch):
    pid, s, g, key = post_near(world)
    assert len(mine(world, key)) == 1
    seq = iter(rolls)
    monkeypatch.setattr(world, "_reinforce_roll",
                        lambda alive: next(seq, 0.99) < S.VEX_REINFORCE_CHANCE[alive - 1])
    for _ in range(len(rolls) + 1):
        world.ticks = world.reinforce.get(key, world.ticks)
        world._step_reinforce(world._pilots_in_space())
    assert len(mine(world, key)) == min(expect, g.count)
    assert key not in world.reinforce or len(mine(world, key)) < g.count


def test_no_reinforcement_roll_while_nobody_is_near(world, monkeypatch):
    pid, s, g, key = post_near(world)
    monkeypatch.setattr(world, "_reinforce_roll", lambda alive: True)
    s.pos = V.add(g.pos, (world.wake_range(s) * 3, 0.0, 0.0))
    world.ticks = world.reinforce[key]
    world._step_reinforce(world._pilots_in_space())
    assert len(mine(world, key)) == 1 and key in world.reinforce     # it waits


def test_a_lost_vex_reopens_the_chain(world, monkeypatch):
    pid, s, g, key = post_near(world)
    monkeypatch.setattr(world, "_reinforce_roll", lambda alive: False)   # every roll fails
    world.ticks = world.reinforce[key]
    world.spawn_vex(HOME[0], HOME[1], g.pos, garrison=key)    # two there
    world._step_reinforce(world._pilots_in_space())
    assert key not in world.reinforce                         # the chain is over
    v = mine(world, key)[0]
    kill(world, v, pid, s)
    assert key in world.reinforce                             # one down: it may call another
    monkeypatch.setattr(world, "_reinforce_roll", lambda alive: alive == 1)
    world.ticks = world.reinforce[key]
    world._step_reinforce(world._pilots_in_space())
    assert len(mine(world, key)) == 2


def test_garrison_sizes_come_out_mostly_one():
    """The chain's odds: 1 all but always, 2 sometimes, 3 rarely, 4 almost never."""
    import random as R
    r, counts = R.Random(1), [0] * 6
    for _ in range(20000):
        n = 1
        while n <= len(S.VEX_REINFORCE_CHANCE) and r.random() < S.VEX_REINFORCE_CHANCE[n - 1]:
            n += 1
        counts[min(n, 5)] += 1
    share = [c / 20000 for c in counts]
    assert share[1] > 0.6 and 0.2 < share[2] < 0.3 and 0.05 < share[3] < 0.12
    assert share[4] < 0.015 and share[5] < 0.002


def test_a_vex_nobody_is_near_stops_and_wakes_when_one_comes(world):
    clear_vex(world)
    pid, s = pilot(world)
    s.docked = None
    v = world.spawn_vex(s.sx, s.sy, ahead(s, 3000))
    v.hostile.add(pid)
    run(world, S.VEX_WAKE_TICKS)
    assert v.awake
    s.pos = V.add(s.pos, (world.wake_range(s) * 2, 0.0, 0.0))   # gone far away
    run(world, S.VEX_WAKE_TICKS)
    assert not v.awake and v.vel == V.ZERO and not v.hostile and v.target == 0
    info = world.galaxy.sector(v.sx, v.sy)
    parked = V.sub(v.pos, world.where(v.sx, v.sy)[v.ref])
    run(world, 50)
    assert V.dist(V.sub(v.pos, world.where(v.sx, v.sy)[v.ref]), parked) < 1e-3   # only carried along
    s.pos = V.add(v.pos, (2000.0, 0.0, 0.0))        # back
    run(world, S.VEX_WAKE_TICKS + 30)
    assert v.awake and v.pos != parked


def test_unspawned_posts_still_count(world):
    pid, s = pilot(world)
    info = world.galaxy.sector(*HOME)
    assert world.unspawned_vex(*HOME) == sum(min(1, g.count) for g in info.garrisons)
    assert world.players[pid].mission is not None   # patrol orders to a post not spawned yet


def test_station_fits_a_torpedo_tube_that_fires_its_torpedoes(world):
    clear_vex(world)
    pid, s = pilot(world)
    st = world.players[pid]
    st.credits = 100_000
    dock(world, s)
    tube = SH.MODULE_ITEM | PartId.TORPEDO_TUBE
    row = next(r for r in world.trade(pid, 0, 0).items if r.item == tube)
    assert row.cat == SH.ItemCat.MODULES and row.max_buy == 0     # the Patrol is full
    world.trade(pid, SH.MODULE_ITEM | PartId.ARMOR, -1)           # make room
    m = world.trade(pid, tube, 1)
    assert m.text.startswith("Fitted a torpedo tube"), m.text
    s = world.ships[pid]
    assert s.design.count(PartId.TORPEDO_TUBE) == 1 and st.design_dirty
    w = next(w for w in s.weapons if w.part == PartId.TORPEDO_TUBE)
    assert w.tech.family == SH.Family.TORPEDO
    assert world.trade(pid, SH.ItemId.TORPEDO, 2).text.startswith("Bought 2")
    run(world, 200)                                               # loads from the hold
    assert w.mag == w.tech.mag
    assert "Removed a torpedo tube" in world.trade(pid, tube, -1).text


def test_market_in_space_lists_only_the_hold(world):
    clear_vex(world)
    pid, s = pilot(world)
    s.cargo = {SH.ItemId.ROCKET: 3, SH.ItemId.STEEL: 2}
    m = world.trade(pid, 0, 0)
    assert m.station == 0xFF and m.text.startswith("Dock")
    assert (m.hold_kg, m.cargo_kg) == (world.hold_capacity(s), SH.cargo_kg(s.cargo))
    assert {(r.item, r.have) for r in m.items} == {(SH.ItemId.ROCKET, 3),
                                                   (SH.ItemId.STEEL, 2)}
    assert all(r.price == 0 and r.sell == 0 and r.max_buy == 0 for r in m.items)
    assert [r.cat for r in m.items] == sorted(r.cat for r in m.items)
    # buying in space still changes nothing
    m = world.trade(pid, SH.ItemId.ROCKET, 1)
    assert m.text.startswith("Dock") and s.cargo[SH.ItemId.ROCKET] == 3


def test_patrols_go_to_every_post_but_pluto_as_the_pilot_earns_it(alpha):
    pid, s = pilot(alpha)
    st = alpha.players[pid]
    info = alpha.galaxy.sector(*HOME)
    seen = set()
    for done in range(0, 12):
        st.missions_done = done
        for _ in range(12):
            st.mission = None
            alpha.assign_mission(pid)
            m = st.mission
            name = info.bodies[m.body].name
            gar = next(g for g in info.garrisons if g.body == m.body)
            assert name != "Pluto"
            if done:
                assert gar.level <= S.MISSION_LEVEL_START + S.MISSION_LEVEL_STEP * done + 1e-9 \
                    or gar.level == min(g.level for g in info.garrisons)
            seen.add(name)
    posts = {info.bodies[g.body].name for g in info.garrisons} - {"Pluto"}
    assert seen == posts and {"Jupiter", "Neptune", "Mars", "Venus"} <= seen


def test_patrol_pay_follows_the_vex_destroyed(alpha):
    pid, s = pilot(alpha)
    clear_of_waypoint(alpha, s)
    st = alpha.players[pid]
    garrisons(alpha)
    info = alpha.galaxy.sector(*HOME)
    nep = next(g for g in info.garrisons if info.bodies[g.body].name == "Neptune")
    st.mission = S.Mission(HOME, nep.body, 2)
    targets = [v for v in alpha.ships.values() if v.garrison == (*HOME, nep.body)][:2]
    c0 = st.credits
    for v in targets:
        kill(alpha, v, pid, s)
    pay = round(S.MISSION_PAY_PER_LEVEL * nep.level * 2)
    assert any(f"MISSION COMPLETE: {pay} cr" in t for t in texts(alpha.drain(pid)))
    assert st.credits - c0 >= pay and pay > 5 * S.MISSION_PAY_MIN
