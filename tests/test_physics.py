"""Space physics: bodies on their orbits (placed for the start date, moving
on), things near a body moving with it, gravity from G x mass, gravity
wells and warp, starlight heat, black holes' tides, asteroid strikes."""
import dataclasses
import math

import pytest

from expance_server import physics as PH
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import vec as V
from expance_server.clock import ticks
from expance_server.galaxy import (ALPHA_EPOCH_UNIX, AU, HOME, LS, PLANETS, Galaxy,
                                   _heliocentric)
from expance_server.protocol import Action, BodyKind, EventKind

from tests.test_sim import clear_vex, pilot, run, texts

PATROL, COURIER, WARDEN = (SH.TEMPLATES[i].design for i in (0, 2, 3))
# the Courier with the fastest drive there is (a blueprint part: warp 7)
RACER = dataclasses.replace(COURIER, slots=tuple(
    tuple(SH.PartId.CORONA_DRIVE if p == SH.PartId.WARP_DRIVE else p for p in r)
    for r in COURIER.slots))
DAY = 86400.0


def sol(start=ALPHA_EPOCH_UNIX, design=WARDEN):
    sim = S.Sim(Galaxy(11, "alpha", start), seed=3)
    sim._step_bosses = lambda pilots: None
    clear_vex(sim)
    pid, s = pilot(sim, design)
    return sim, pid, s


def idx(sim, name):
    info = sim.galaxy.sector(*HOME)
    return info, next(i for i, b in enumerate(info.bodies) if b.name == name)


def place(s, pos, fwd=(0.0, 1.0, 0.0)):
    s.docked, s.orbit, s.course = None, None, None
    s.pos, s.vel, s.fall, s.set_speed, s.ref = pos, V.ZERO, V.ZERO, 0.0, -2
    s.frame = V.Frame(fwd)


def black_hole_sector():
    g = Galaxy(7470)
    for sx in range(96, 160):
        for sy in range(96, 160):
            if g.sector(sx, sy).holes:
                return g, (sx, sy)
    raise AssertionError("no black hole near the middle of the galaxy")


# ------------------------------------------------------------- 1. the date
def test_orbit_samples_across_rate_changes_and_clock_jumps():
    sim, _, _ = sol()
    info = sim.galaxy.sector(*HOME)
    for gap, step in ((1, 1), (2, 2), (3, 3), (10, 1), (1, 1)):
        previous = sim.where(*HOME)
        sim.n = step
        sim.ticks += gap
        current = sim.where(*HOME)
        assert current == info.positions(sim.ticks * S.TICK)
        if gap == step:
            assert sim.where(*HOME, step) is previous
        assert sim.where(*HOME, 1) == info.positions((sim.ticks - 1) * S.TICK)


def test_the_planets_are_where_they_are_on_the_start_date():
    for days in (0, 1, 200):
        info = Galaxy(11, "alpha", ALPHA_EPOCH_UNIX + days * DAY).sector(*HOME)
        earth = next(b for b in info.bodies if b.name == "Earth")
        a, l0, rate, inc, node, _, _ = PLANETS["Earth"]
        jd = 2461394.5 + days
        assert V.dist(earth.pos, _heliocentric(a, l0, rate, inc, node, jd)) < 0.01 * AU


def test_a_restart_a_day_later_finds_the_planets_moved_on():
    then = Galaxy(11, "alpha").sector(*HOME)
    later = Galaxy(11, "alpha", ALPHA_EPOCH_UNIX + DAY).sector(*HOME)
    run_on = then.positions(DAY)
    for b, a, c in zip(later.bodies, then.bodies, run_on):
        # = a day further along its rail (the ephemeris's day agrees to 0.1 %)
        assert V.dist(b.pos, c) <= 1e-3 * V.dist(a.pos, c) + 1.0
    earth = next(i for i, b in enumerate(then.bodies) if b.name == "Earth")
    assert V.dist(later.bodies[earth].pos, then.bodies[earth].pos) == pytest.approx(
        2.57e9, rel=0.02)                                    # 29.8 km/s for a day
    for sx, sy, lit in ((128, 128, True), (131, 126, False)):  # the galaxy's planets too,
        g0 = Galaxy(7470).sector(sx, sy)                        # where they have a star
        g1 = Galaxy(7470, start=ALPHA_EPOCH_UNIX + DAY).sector(sx, sy)
        moved = [V.dist(a.pos, b.pos) for a, b in zip(g0.bodies, g1.bodies)
                 if a.kind == BodyKind.PLANET]
        assert moved and all((m > 1e8) == lit for m in moved)


# ------------------------------------------------------ 2. moving bodies
def test_bodies_orbit_at_the_speed_gravity_gives():
    sim, pid, s = sol()
    run(sim, 2)
    info, earth = idx(sim, "Earth")
    _, moon = idx(sim, "Moon")
    _, way = idx(sim, "Waypoint")
    _, sun = idx(sim, "Sun")
    v_e = sim.body_vel(info, earth)
    assert V.length(v_e) == pytest.approx(29_780, rel=0.01)
    assert V.length(v_e) == pytest.approx(math.sqrt(PH.G * PH.M_SUN / V.length(
        sim.body_pos(info, earth))), rel=1e-3)
    assert V.length(V.sub(sim.body_vel(info, moon), v_e)) == pytest.approx(1_018, rel=0.02)
    assert V.dist(sim.body_vel(info, way), v_e) < 1e-6                 # it holds its place
    assert sim.body_vel(info, sun) == (0.0, 0.0, 0.0)
    assert info.bodies[earth].mass == pytest.approx(5.972e24)


def test_a_ship_parked_by_earth_stays_by_earth():
    sim, pid, s = sol()
    info, earth = idx(sim, "Earth")
    _, way = idx(sim, "Waypoint")
    place(s, V.add(sim.body_pos(info, way), (5_000e3, 0.0, 0.0)))
    run(sim, 1)
    rel = V.sub(s.pos, sim.body_pos(info, earth))
    e0 = sim.body_pos(info, earth)
    run(sim, ticks(60))
    assert V.dist(sim.body_pos(info, earth), e0) > 1.7e6      # Earth went 1 800 km
    assert V.dist(V.sub(s.pos, sim.body_pos(info, earth)), rel) < 1.0
    assert s.ref == earth


def test_the_ship_comes_back_beside_its_planet_after_a_restart():
    sim, pid, s = sol()
    info, earth = idx(sim, "Earth")
    place(s, V.add(sim.body_pos(info, earth), (60_000e3, 2_000e3, 0.0)))
    run(sim, 3)
    rel = V.sub(s.pos, sim.body_pos(info, earth))
    saved = sim.ship_state(pid)
    later, pid2, _ = sol(ALPHA_EPOCH_UNIX + DAY)              # the server back a day later
    later.remove_player(pid2)
    pid3 = later.add_player("A")
    s2 = later.launch(pid3, WARDEN, saved)
    info2, earth2 = idx(later, "Earth")
    assert V.dist(V.sub(s2.pos, later.body_pos(info2, earth2)), rel) < 1.0
    assert V.dist(s2.pos, s.pos) > 1e9                         # not where Earth was


def test_the_chart_is_sent_again_as_the_bodies_move():
    sim, pid, s = sol()
    sim.drain(pid)
    run(sim, S.SECTOR_REFRESH)
    sect = [m for m in sim.drain(pid) if isinstance(m, P.Sector)]
    info, earth = idx(sim, "Earth")
    assert sect and sect[-1].bodies[earth].x == P.to_fix(sim.body_pos(info, earth)[0] / LS)


def test_generated_planets_stations_and_holes_keep_their_distance():
    g = Galaxy(7470)
    holes = sectors = 0
    for sx in range(112, 144):
        for sy in range(112, 144):
            info = g.sector(sx, sy)
            sectors += 1
            holes += bool(info.holes)
            star = info.bodies[0] if info.bodies and info.bodies[0].mass > PH.M_SUN / 10 else None
            for i, b in enumerate(info.bodies):
                if star is not None and b.kind in (BodyKind.PLANET, BodyKind.ASTEROIDS) \
                        and b.parent == 0:
                    keep = max(PH.well_radius(star.mass), PH.hot_radius(star.lum))
                    assert V.length(b.pos) > keep
                if b.kind == BodyKind.STATION:
                    host = info.bodies[b.parent]
                    assert host.kind == BodyKind.PLANET and b.rate == 0.0
                    assert PH.pull(host.mass, b.dist) <= PH.STATION_G_MAX * 1.001
    assert 0 < holes < sectors * 0.06                          # rare


# -------------------------------------------------------------- 3. gravity
def test_gravity_is_G_times_mass_over_r_squared():
    sim, pid, s = sol()
    info, earth = idx(sim, "Earth")
    e = sim.body_pos(info, earth)
    r = 3 * 6_371e3
    place(s, V.add(e, (r, 0.0, 0.0)))
    s.ref = earth
    g, inside = sim.gravity(s)
    assert inside is None
    assert V.length(g) == pytest.approx(PH.G * 5.972e24 / r ** 2, rel=0.01)    # 1.09 m/s^2
    assert V.dot(V.norm(g), (-1.0, 0.0, 0.0)) > 0.999                          # toward Earth


def test_the_drive_holds_against_a_weak_pull_and_a_dead_ship_falls():
    sim, pid, s = sol()
    info, earth = idx(sim, "Earth")
    e = sim.body_pos(info, earth)
    place(s, V.add(e, (1.05 * 6_371e3, 0.0, 0.0)))           # 330 km up: 8.9 m/s^2
    run(sim, ticks(5))
    assert s.fall == V.ZERO and V.length(s.vel) < 1e-6         # held
    def dead():                                                # power gone: it falls
        s.blackout, s.capacitor = True, 0.0
        sim.step()
    for _ in range(ticks(5)):
        dead()
    assert V.length(s.fall) == pytest.approx(5 * 8.9, rel=0.05)
    msgs = []
    for _ in range(ticks(600)):
        dead()
        msgs += texts(sim.drain(pid))
        if s.destroyed:
            break
    assert s.destroyed and any("crashed into Earth" in t for t in msgs)


def test_a_pull_stronger_than_the_drive_drags_a_ship_down():
    sim, pid, s = sol()
    info, sun = idx(sim, "Sun")
    r = 1.3 * PH.R_SUN                                         # 160 m/s^2: a Warden has 30
    place(s, (r, 0.0, 0.0))
    run(sim, ticks(5))                                         # (before the heat kills it)
    assert not s.destroyed
    assert V.length(s.pos) < r and V.dot(s.fall, (1.0, 0.0, 0.0)) < -500.0


def test_orbits_go_at_the_speed_the_mass_gives():
    sim, pid, s = sol()
    info, earth = idx(sim, "Earth")
    place(s, V.add(sim.body_pos(info, earth), (3 * 6_371e3, 0.0, 0.0)))
    sim.action(pid, Action.DOCK_ORBIT)
    assert s.orbit is not None
    assert s.orbit.speed == pytest.approx(math.sqrt(PH.G * 5.972e24 / (3 * 6_371e3)), rel=1e-6)


def test_no_warp_inside_a_gravity_well():
    sim, pid, s = sol()
    s.docked = None
    sim.action(pid, Action.WARP)
    assert not s.warp
    assert any(t.startswith("Gravity well: Earth holds the warp field") for t in texts(sim.drain(pid)))


def test_warp_drops_out_at_a_gravity_well():
    sim, pid, s = sol()
    info, earth = idx(sim, "Earth")
    e = sim.body_pos(info, earth)
    well = sim.warp_edges(s)[earth]
    pull = PH.warp_pull(sim.warp_rating(s))
    assert well == pytest.approx(math.sqrt(PH.G * 5.972e24 / pull), rel=1e-6)
    place(s, V.add(e, (well * 3, 0.0, 0.0)), fwd=(-1.0, 0.0, 0.0))     # outside, facing in
    sim.action(pid, Action.WARP)
    assert s.warp
    drops = []
    for _ in range(ticks(10)):
        sim.step()
        drops += [m for m in sim.drain(pid) if isinstance(m, P.Event)
                  and m.kind == EventKind.WARP_DROPPED]
        if drops:
            break
    assert drops and drops[0].a == P.WarpDrop.GRAVITY
    d = V.dist(s.pos, sim.body_pos(info, earth))
    assert d == pytest.approx(well, rel=0.01) and not s.destroyed
    # slowed to what it can stop from before the surface
    assert s.speed <= S.SPEED_K * (d - 6_371e3) * S.WELL_EXIT * 1.01


@pytest.mark.parametrize("name", ["Mars", "Jupiter", "Moon"])
def test_the_autopilot_rounds_what_is_in_the_way(name):
    """From Waypoint (on Earth's sunward side) the outer planets are through
    Earth; the Moon may be."""
    sim, pid, s = sol()
    info, target = idx(sim, name)
    assert sim.set_course(pid, *HOME, target)
    for _ in range(ticks(900)):
        sim.step()
        if s.course is None or s.destroyed:
            break
    assert not s.destroyed and s.course is None
    assert V.dist(s.pos, sim.body_arrival(info, target)) < S.AP_STOP_POINT + S.AP_DONE + 50


def test_the_autopilot_stops_by_a_star_where_it_is_safe_to_idle():
    sim, pid, s = sol()
    info, sun = idx(sim, "Sun")
    b = info.bodies[sun]
    stop = sim.star_stop(b)
    assert stop == pytest.approx(info.safe[sun])
    assert stop > info.wells[sun]                              # outside the well: warp away
    assert PH.exposure(PH.flux(b.lum, stop)) == 0.0            # no heat
    assert PH.pull(b.mass, stop) < S.STAR_STOP_G
    assert all(SH.validate(t.design).accel > S.STAR_STOP_G for t in SH.TEMPLATES)
    g, at = black_hole_sector()
    hole = g.sector(*at)
    h = hole.bodies[hole.holes[0]]
    assert PH.tidal(h.mass, sim.star_stop(h), S.TIDAL_LENGTH) < PH.TIDAL_SAFE
    assert PH.pull(h.mass, sim.star_stop(h)) <= S.STAR_STOP_G * 1.0001


def test_the_autopilot_to_the_sun_arrives_cool():
    sim, pid, s = sol(design=PATROL)
    info, sun = idx(sim, "Sun")
    assert sim.set_course(pid, *HOME, sun)
    for _ in range(ticks(900)):
        sim.step()
        if s.course is None or s.destroyed:
            break
    assert not s.destroyed and s.course is None
    run(sim, ticks(60))                                        # and idles there
    assert max(x.heat for x in s.hull.sections) == 0.0 and not s.destroyed


def test_warping_at_the_sun_goes_through_its_heat_to_the_well_with_a_warning():
    sim, pid, s = sol()
    info, sun = idx(sim, "Sun")
    place(s, (info.safe[sun] * 1.02, 0.0, 0.0), fwd=(-1.0, 0.0, 0.0))
    sim.action(pid, Action.WARP)
    s.warp_set = 2.0
    assert s.warp
    got, hud = [], False
    for _ in range(ticks(120)):
        sim.step()
        got += sim.drain(pid)
        hud |= bool(sim.status_msg(pid).flags & P.StatusFlags.OVERHEAT)
        if not s.warp:
            break
    drops = [m for m in got if isinstance(m, P.Event) and m.kind == EventKind.WARP_DROPPED]
    assert [m.a for m in drops] == [P.WarpDrop.GRAVITY]        # once, not at the heat's edge
    assert any(t.startswith("Heat: Sun") for t in texts(got))
    assert hud
    assert V.length(s.pos) == pytest.approx(sim.warp_edges(s)[sun], rel=1e-3) and not s.destroyed


def test_one_alert_for_a_spell_of_heat():
    sim, pid, s = sol()
    info, sun = idx(sim, "Sun")
    at = (info.safe[sun] * 0.9, 0.0, 0.0)

    def lit(seconds):
        n = 0
        for _ in range(ticks(seconds)):
            sim.ticks += 1
            sim._starlight(s, info)
            for sec in s.hull.sections:
                sec.heat = 0.0
            n += sum(t.startswith("Heat:") for t in texts(sim.drain(pid)))
        return n
    place(s, at)
    assert PH.exposure(PH.flux(info.bodies[sun].lum, V.length(at))) > 0
    assert lit(90) == 1
    sim.ticks += ticks(20)                          # out of it for a moment: the same spell
    assert lit(5) == 0
    sim.ticks += ticks(61)
    assert lit(5) == 1


def rated(monkeypatch, sim, factor):
    monkeypatch.setattr(sim, "warp_rating", lambda s: factor)


def test_a_stronger_drive_warps_deeper_into_a_well_both_ways(monkeypatch):
    sim, pid, s = sol()
    info, sun = idx(sim, "Sun")
    depth = []
    for factor in (1.0, 2.0, 4.0, 10.0):
        rated(monkeypatch, sim, factor)
        edge = sim.warp_edges(s)[sun]
        depth.append(edge)
        for at, able in ((edge * 0.99, False), (edge * 1.01, True)):
            place(s, (at, 0.0, 0.0), fwd=(1.0, 0.0, 0.0))
            s.warp = False
            assert sim._engage_warp(s) is able
    assert depth[0] == depth[1] == pytest.approx(info.wells[sun])       # never worse than the well
    assert depth[1] > 52 * LS > depth[2] > depth[3]


def test_a_drive_hit_deep_in_a_well_loses_the_bubble_there(monkeypatch):
    sim, pid, s = sol()
    info, sun = idx(sim, "Sun")
    rated(monkeypatch, sim, 10.0)
    place(s, (50 * LS, 0.0, 0.0), fwd=(1.0, 0.0, 0.0))
    sim.action(pid, Action.WARP)
    sim.step()
    assert s.warp
    rated(monkeypatch, sim, 2.0)
    sim.step()
    assert not s.warp and s.dropped == P.WarpDrop.GRAVITY
    assert 50 * LS <= V.length(s.pos) < 52 * LS


def test_the_autopilot_passes_the_sun_by_its_well_but_a_giant_by_its_heat(monkeypatch):
    sim, pid, s = sol()
    info, sun = idx(sim, "Sun")
    for factor in (2.0, 3.0, 4.0, 7.0, 10.0, 16.0):
        rated(monkeypatch, sim, factor)
        edge = sim.warp_edges(s)[sun]
        assert sim._pass_radius(s, info, sun, edge) == edge
    giant = dataclasses.replace(info.bodies[sun], mass=10 * PH.M_SUN,
                                lum=PH.star_luminosity(10 * PH.M_SUN))
    big = dataclasses.replace(info, bodies=(giant, *info.bodies[1:]))
    rated(monkeypatch, sim, 4.0)
    assert sim._pass_radius(s, big, sun, big.warp_edges(PH.warp_pull(4.0))[sun]) == big.safe[sun]
    rated(monkeypatch, sim, 0.0)              # no warp: slow, but a hull sheds the Sun's heat at its well
    assert sim._pass_radius(s, info, sun, info.wells[sun]) == info.wells[sun]
    assert sim._pass_radius(s, big, sun, big.wells[sun]) == big.safe[sun]


# ------------------------------------------------------------ 4. starlight
def test_starlight_drains_the_shields_then_heats_the_hull():
    sim, pid, s = sol()
    place(s, (3.0 * PH.R_SUN, 0.0, 0.0))
    run(sim, 2)
    full = s.shield
    run(sim, ticks(3))
    assert s.shield < full                              # the facet toward the Sun drains
    alerts = texts(sim.drain(pid))
    assert any("Sun is overloading the shields" in t for t in alerts)
    for _ in range(ticks(120)):
        sim.step()
        if s.destroyed:
            break
    assert s.destroyed and "overheated near Sun" in s.hull.cause


def test_no_heat_at_earth_or_mercury():
    sim, pid, s = sol(design=PATROL)
    info, merc = idx(sim, "Mercury")
    place(s, V.add(sim.body_pos(info, merc), (0.0, 0.0, 50_000e3)))
    run(sim, ticks(30))
    assert max(x.heat for x in s.hull.sections) == 0.0
    assert PH.exposure(PH.flux(PH.L_SUN, 0.387 * AU)) == 0.0     # 6.7 x Earth's sunlight


def test_a_warden_can_hold_where_the_corona_fights():
    sim, pid, s = sol()
    info, sun = idx(sim, "Sun")
    place(s, (sim.star_stop(info.bodies[sun]), 0.0, 0.0))
    run(sim, ticks(120))
    assert not s.destroyed and max(x.heat for x in s.hull.sections) < 100.0
    corona = next(b for b in S.BOSSES if b.key == "corona")
    assert corona.heatproof


# ---------------------------------------------- 5. black holes and rocks
def test_black_holes_are_dark_heavy_and_tiny():
    g, at = black_hole_sector()
    info = g.sector(*at)
    b = info.bodies[info.holes[0]]
    assert b.kind == BodyKind.BLACK_HOLE and b.lum == 0.0
    assert 5 * PH.M_SUN <= b.mass <= 30 * PH.M_SUN
    assert b.radius == pytest.approx(PH.schwarzschild(b.mass))          # 15-90 km
    assert S.body_name(info, info.holes[0]) == "Black hole 1"


@pytest.mark.parametrize("km,cause", [(50_000, "torn apart by Black hole 1's tides"),
                                      (20_000, "torn apart by Black hole 1's tides")])
def test_a_black_holes_tides_tear_a_ship_apart(km, cause):
    g, at = black_hole_sector()
    sim = S.Sim(g, seed=1)
    clear_vex(sim)
    pid, s = pilot(sim, WARDEN)
    s.sx, s.sy = at
    place(s, (km * 1e3, 0.0, 0.0))
    for _ in range(ticks(120)):
        sim.step()
        if s.destroyed:
            break
    assert s.destroyed
    assert s.hull.cause in (cause, "fell into Black hole 1")


def test_tidal_stretch_grows_with_the_cube_of_closeness():
    m = 10 * PH.M_SUN
    assert PH.tidal(m, 1e7, 24.0) == pytest.approx(8 * PH.tidal(m, 2e7, 24.0))
    assert PH.tidal(PH.M_SUN, PH.R_SUN, 24.0) < 1e-3          # the Sun: nothing to speak of


def _in_core(sim, s, name="L4 cloud"):
    info, f = idx(sim, name)
    place(s, V.add(sim.body_pos(info, f), (1_000e3, 0.0, 0.0)), fwd=(0.0, 1.0, 0.0))
    return info, f


def test_rocks_wreck_a_ship_racing_through_a_field():
    sim, pid, s = sol(design=PATROL)
    info, f = _in_core(sim, s, "Main belt")
    safe = sim.field_speed(info, f)
    hits = []
    real = sim.damage

    def spy(t, d, dmg, a, weapon="", **k):
        if weapon == "rock":
            hits.append(dmg.kinetic)
        return real(t, d, dmg, a, weapon, **k)
    sim.damage = spy
    sim.rng.seed(5)
    s.vel = (0.0, safe * 20, 0.0)                              # twenty times too fast
    for _ in range(ticks(60)):
        sim._rocks(s, info)
        if s.destroyed or hits:
            break
    assert hits and hits[0] == S.IMPACT_MAX
    assert any(t.startswith("Rock strike") for t in texts(sim.drain(pid)))


def test_rocks_barely_matter_at_a_dogfights_speed():
    sim, pid, s = sol()
    info, f = idx(sim, "Main belt")
    core = sim.field_core(info, f)
    per_s = 1.0 / (S.IMPACT_PATH * core) * 300.0                      # a strike every ...
    assert 1.0 / per_s > 10 * 86400                                   # ... over ten days
    worst = S.IMPACT_REF * S.IMPACT_KG[1] / 10 * (300.0 / sim.field_speed(info, f)) ** 2
    assert worst < 0.01


def test_the_autopilot_slows_for_the_field_it_is_going_to():
    sim, pid, s = sol()
    info, f = idx(sim, "L4 cloud")
    core = sim.field_core(info, f)
    safe = sim.field_speed(info, f)
    assert sim.set_course(pid, *HOME, f)
    fastest = 0.0
    for _ in range(ticks(600)):
        sim.step()
        if V.dist(s.pos, sim.body_pos(info, f)) < core * 0.95:
            fastest = max(fastest, s.speed)
        if s.course is None:
            break
    assert s.course is None and 0 < fastest <= safe * 1.05


# ---- gravity on the sensors (STATUS grav, 1.22) ------------------------------------------

def near(sim, s, name, r):
    """s at rest r metres from body `name`, on the +x side."""
    info, i = idx(sim, name)
    at = sim.body_pos(info, i)
    place(s, (at[0] + r, at[1], at[2]))
    s.ref = sim.frame_at(s.sx, s.sy, s.pos)
    return at


def warnings(sim, pid):
    return [t for t in texts(sim.drain(pid)) if t.startswith("Gravity:")]


def test_no_line_where_gravity_is_not_meaningful():
    sim, pid, s = sol()
    info, i = idx(sim, "Sun")
    at = sim.body_pos(info, i)
    place(s, (at[0] + 40 * AU, at[1] + 3 * AU, at[2]))      # out past Neptune
    s.ref = sim.frame_at(s.sx, s.sy, s.pos)
    run(sim, 2)
    assert sim.status_msg(pid).grav == 0


def test_the_line_points_at_the_pull_and_is_green_within_tolerance():
    sim, pid, s = sol()
    at = near(sim, s, "Earth", 12_000e3)
    run(sim, 2)
    st = sim.status_msg(pid)
    assert 0 < st.grav < 66                                 # a Warden holds Earth's pull easily
    want = S.u8_angle(at[0] - s.pos[0], at[1] - s.pos[1])
    assert abs((st.grav_dir - want + 128) % 256 - 128) <= 2
    assert st.grav_flat >= 95                               # Earth is beside it, in the plane
    assert warnings(sim, pid) == []


def test_ninety_percent_is_red_and_warns_once_then_every_15_s():
    sim, pid, s = sol()
    near(sim, s, "Earth", 12_000e3)
    sim.step()
    hold = V.length(s.g) / 0.92                             # the drive at 92 % of what it holds
    real = sim._accel
    sim._accel = lambda ship: hold if ship is s else real(ship)
    sim.drain(pid)
    sim.step()
    assert sim.status_msg(pid).grav >= 90
    (w,) = warnings(sim, pid)
    assert "Earth" in w and "[graph]" in w and len(w) <= 40
    run(sim, ticks(5))
    assert warnings(sim, pid) == []                         # not every tick
    run(sim, ticks(11))
    assert len(warnings(sim, pid)) == 1                     # again while it lasts
    del sim._accel                                          # eased off: the alarm resets
    sim.step()
    assert not s.g_alarm and sim.status_msg(pid).grav < 66


def test_no_drive_to_hold_it_is_255_and_the_pilot_is_told():
    sim, pid, s = sol()
    near(sim, s, "Earth", 12_000e3)
    for m in s.hull.modules:
        if m.part in SH.GENERATORS:
            m.hp = 0.0
    s.capacitor = 0.0
    sim.drain(pid)
    run(sim, 3)
    assert s.blackout and sim.status_msg(pid).grav == 255
    assert any("pulls you in" in t for t in warnings(sim, pid))


def test_no_line_in_orbit():
    sim, pid, s = sol()
    near(sim, s, "Earth", 12_000e3)
    sim.step()
    assert sim.status_msg(pid).grav > 0
    sim.action(pid, Action.DOCK_ORBIT)                      # within 6 radii: orbit
    sim.step()
    assert s.orbit is not None and sim.status_msg(pid).grav == 0


# ---- the autopilot braking out of warp (a Courier flew through Earth) ---------------------

def test_leaving_warp_keeps_no_more_than_sublight_speed():
    sim, pid, s = sol(design=RACER)
    info, i = idx(sim, "Sun")
    place(s, V.add(sim.body_pos(info, i), (300 * LS, 200 * LS, 0.0)), (1.0, 0.0, 0.0))
    s.ref = sim.frame_at(s.sx, s.sy, s.pos)
    sim.action(pid, Action.WARP)
    s.warp_set = 7.0
    run(sim, ticks(3))
    assert s.warp and s.speed > 10 * S.C
    sim.action(pid, Action.WARP)                            # dropped at speed: not 10c on
    sim.step()
    assert not s.warp and V.length(s.vel) <= sim.sublight_rating(s) * 1.01


def upgraded_warden():
    """A Corvette Warden with its drives upgraded all the way (warp 6)."""
    d = SH.TEMPLATES[3].design
    for sec, i, part in list(d.parts()):
        if part.cat == SH.Cat.ENGINE:
            for stat in part.tech.upgrades:
                d = d.with_level(sec, i, stat, 3)
    return d


@pytest.mark.parametrize("start,dest,off,warden", [
    ("Sun", "Waypoint", (50315e6, 8114e6, 1266e6), False),  # warp 7 into Earth's well
    ("Venus", "Neptune", (31e6, 0.0, 0.0), False),
    ("Earth", "Jupiter", None, True),                       # out of warp 6 into Jupiter
])
def test_the_autopilot_brakes_in_time_out_of_warp(start, dest, off, warden):
    sim, pid, s = sol(design=upgraded_warden() if warden else RACER)
    info, i = idx(sim, start)
    _, j = idx(sim, dest)
    if off is None:
        off = (info.wells[i] * 1.3, 0.0, 0.0)
    place(s, V.add(sim.body_pos(info, i), off))
    s.ref = sim.frame_at(s.sx, s.sy, s.pos)
    sim.set_course(pid, s.sx, s.sy, j)
    for _ in range(ticks(900)):
        sim.step()
        assert not s.hull.dead, s.hull.cause
        if s.course is None:
            break
    assert s.course is None
    assert V.dist(s.pos, sim.body_arrival(info, j)) < 50_000.0


def collisions(sim, pid):
    return [t for t in texts(sim.drain(pid)) if t.startswith("Collision:")]


def dive(sim, s, name, up, speed):
    """s `up` metres above body `name`'s surface, flying straight down at `speed`."""
    info, i = idx(sim, name)
    at = sim.body_pos(info, i)
    place(s, (at[0] + info.bodies[i].radius + up, at[1], at[2]), fwd=(-1.0, 0.0, 0.0))
    s.ref = sim.frame_at(s.sx, s.sy, s.pos)
    s.vel, s.set_speed = (-speed, 0.0, 0.0), speed


@pytest.mark.parametrize("speed", [20e3, 2e6])
def test_flying_into_a_planet_warns_while_there_is_time_to_brake(speed):
    sim, pid, s = sol()
    dive(sim, s, "Earth", speed * 60, speed)
    sim.drain(pid)
    t = 0
    while not s.collide:
        sim.step()
        t += 1
        assert t < ticks(60), "no warning"
    (w,) = collisions(sim, pid)
    assert w == "Collision: Earth ahead! Slow down." and len(w) <= 40
    assert sim.status_msg(pid).flags2 & P.StatusFlags2.COLLIDE
    info, i = idx(sim, "Earth")
    up = V.dist(s.pos, sim.body_pos(info, i)) - info.bodies[i].radius
    lead = (up - S.stop_distance(s.speed, sim._accel(s))) / s.speed
    assert S.COLLIDE_LEAD_S - 0.5 < lead <= S.COLLIDE_LEAD_S       # seconds left to brake
    s.set_speed = 0.0                                               # the pilot brakes
    run(sim, ticks(30))
    assert not s.hull.dead and s.speed < 1.0 and not s.collide


def test_no_collision_warning_passing_by_or_drifting_down_slowly():
    sim, pid, s = sol()
    dive(sim, s, "Earth", 2_000e3, 50.0)                            # 50 m/s, 2000 km up
    run(sim, ticks(5))
    assert not s.collide and collisions(sim, pid) == []
    info, i = idx(sim, "Earth")
    at = sim.body_pos(info, i)
    r = info.bodies[i].radius
    place(s, (at[0] + 3 * r, at[1] - 10 * r, at[2]), fwd=(0.0, 1.0, 0.0))
    s.ref = sim.frame_at(s.sx, s.sy, s.pos)
    s.vel, s.set_speed = (0.0, 2e6, 0.0), 2e6                       # past it, 2 radii clear
    run(sim, ticks(3))
    assert not s.collide and collisions(sim, pid) == []


def test_the_collision_warning_repeats_while_it_lasts():
    sim, pid, s = sol()
    for m in s.hull.modules:                                        # no power: it can't brake
        if m.part in SH.GENERATORS:
            m.hp = 0.0
    s.capacitor = 0.0
    dive(sim, s, "Earth", 1_000e3, 30e3)                            # 33 s to impact, unpowered
    sim.drain(pid)
    run(sim, ticks(2))
    assert collisions(sim, pid) == [] and not s.collide          # 31 s out
    run(sim, ticks(2))
    assert len(collisions(sim, pid)) == 1 and s.collide          # under 30 s
    run(sim, ticks(9))
    assert collisions(sim, pid) == []
    run(sim, ticks(2))
    assert len(collisions(sim, pid)) == 1


# ---- the autopilot and the body it is going to (it flew into Mercury) --------------------

def lowest(sim, pid, s, body, seconds=600):
    """Fly the course set to its end; the lowest s came over `body`, in radii."""
    info = sim.galaxy.sector(*HOME)
    low = math.inf
    for _ in range(ticks(seconds)):
        sim.step()
        assert not s.destroyed, s.hull.cause
        low = min(low, V.dist(s.pos, sim.body_pos(info, body)) / info.bodies[body].radius)
        if s.course is None:
            return low
    raise AssertionError(f"never arrived ({low:.2f} radii at the lowest)")


@pytest.mark.parametrize("name", ["Mercury", "Moon", "Jupiter"])
@pytest.mark.parametrize("out,off", [(40.0, 0.0), (40.0, 0.5), (3.0, 0.0), (1.3, 0.0)])
@pytest.mark.parametrize("design", [PATROL, WARDEN], ids=["patrol", "warden"])
def test_the_autopilot_goes_round_the_body_it_is_going_to(name, out, off, design):
    """The arrival point is on the far side: not through the planet to it."""
    sim, pid, s = sol(design=design)
    info, i = idx(sim, name)
    c, r = sim.body_pos(info, i), info.bodies[i].radius
    away = V.norm(V.sub(c, sim.body_arrival(info, i)))
    side = V.norm(V.cross(away, (0.0, 0.0, 1.0)))
    place(s, V.add(c, V.add(V.mul(away, out * r), V.mul(side, off * r))), V.mul(away, -1.0))
    s.ref = sim.frame_at(s.sx, s.sy, s.pos)
    assert sim.set_course(pid, *HOME, i)
    low = lowest(sim, pid, s, i)
    assert low > min(out, S.AP_GOAL_CLEAR) - 0.3        # (3 out, nose on it: it dips a little)
    assert V.dist(s.pos, sim.body_arrival(info, i)) < S.AP_STOP_POINT + S.AP_DONE + 50


def test_the_autopilot_leaves_orbit_clear_of_the_planet_it_is_at():
    sim, pid, s = sol()
    info, i = idx(sim, "Mercury")
    _, j = idx(sim, "Earth")
    c, r = sim.body_pos(info, i), info.bodies[i].radius
    away = V.norm(V.sub(c, sim.body_pos(info, j)))         # Mercury between it and Earth
    place(s, V.add(c, V.mul(away, 3.0 * r)), V.mul(away, -1.0))
    s.ref = sim.frame_at(s.sx, s.sy, s.pos)
    assert sim.set_course(pid, *HOME, j)
    assert lowest(sim, pid, s, i) > S.AP_BODY_CLEAR - 0.2


@pytest.mark.parametrize("design", [PATROL, RACER], ids=["patrol", "racer"])
@pytest.mark.parametrize("at,fwd", [((-1, -1, -0.04), (-0.91, -0.39, 0.15)),
                                    ((1, 0.58, 0.33), (0.99, 0.07, 0.07)),
                                    ((-0.24, 0.92, 1), (-0.13, 0.47, 0.87)),
                                    ((1, -1, -0.16), (0.98, -0.13, -0.15))])
def test_a_course_set_at_the_rim_leads_back_in(design, at, fwd):
    """Turning round at the edge touched it again, which ended the course."""
    sim, pid, s = sol(design=design)
    info, i = idx(sim, "Earth")
    place(s, V.mul(tuple(map(float, at)), S.SECTOR_HALF), V.norm(tuple(map(float, fwd))))
    s.ref = -1
    s.vel = V.mul(s.frame.fwd, 0.2 * S.C)                      # still drifting out
    sim.step()
    assert any("Galactic rim" in t for t in texts(sim.drain(pid)))
    far = V.dist(s.pos, sim.body_pos(info, i))
    assert sim.set_course(pid, *HOME, i)
    run(sim, ticks(60))
    assert s.course is not None and s.warp
    assert V.dist(s.pos, sim.body_pos(info, i)) < far - 30 * LS
    assert not any("Galactic rim" in t for t in texts(sim.drain(pid)))


def test_max_set_speed_cannot_overpower_gravity():
    """Turning away and setting max sublight speed cannot beat a pull past drive tolerance."""
    g, at = black_hole_sector()
    sim = S.Sim(g, seed=1)
    clear_vex(sim)
    pid, s = pilot(sim, WARDEN)
    s.sx, s.sy = at
    start = 6.0 * LS
    place(s, (start, 0.0, 0.0), fwd=(1.0, 0.0, 0.0))           # facing away from the hole
    s.set_speed = sim.sublight_cap(s)
    run(sim, ticks(3))
    assert not s.destroyed
    assert V.length(s.pos) < start
    assert V.dot(s.vel, (1.0, 0.0, 0.0)) < 0.0


def test_falling_past_supermassive_horizon_takes_mass_fall_time():
    """Crossing a supermassive event horizon falls under g - hold down to the core."""
    from expance_server.galaxy import SINGULAR, SBody, SectorInfo
    m = 100_000 * PH.M_SUN
    rs = PH.schwarzschild(m)
    hole = SBody(BodyKind.BLACK_HOLE, (0.0, 0.0, 0.0), rs, mass=m, look="hole 00")
    g = Galaxy(7470)
    sx, sy = 128, 129
    orig = g.sector(sx, sy)
    info = SectorInfo(sx, sy, orig.seed16, (hole,), (), SINGULAR)
    g.sector = lambda x, y, _o=g.sector, _i=info: _i if (x, y) == (sx, sy) else _o(x, y)
    sim = S.Sim(g, seed=1)
    clear_vex(sim)
    pid, s = pilot(sim, WARDEN)
    s.sx, s.sy = sx, sy
    place(s, (0.95 * rs, 0.0, 0.0), fwd=(1.0, 0.0, 0.0))
    sim.step()
    assert not s.destroyed                                     # survived crossing inside Rs
    assert 0.0 < V.length(s.pos) < 0.95 * rs
    for _ in range(ticks(5)):
        sim.step()
        if s.destroyed:
            break
    assert s.destroyed and ("fell into" in s.hull.cause or "tides" in s.hull.cause)


def test_black_hole_view_lensing_and_horizon_window():
    """Facing away inside a black hole compresses stars into a blueshifted sky window."""
    from expance_server import defaults as D
    g, at = black_hole_sector()
    sim = S.Sim(g, seed=1)
    clear_vex(sim)
    pid, s = pilot(sim, WARDEN)
    s.sx, s.sy = at
    s.third_person = False
    info = g.sector(*at)
    b = info.bodies[info.holes[0]]
    r_vis = PH.disc_radius(b.radius) * D.HOLE_SHADOW

    # Facing away inside the visual shadow: blueshifted stars + horizon rim
    place(s, (0.3 * r_vis, 0.0, 0.0), fwd=(1.0, 0.0, 0.0))
    v_out = sim.view_msg(pid, 1)
    cols_out = [p.args[0] for p in v_out.prims if p.op == P.Op.DOT]
    assert len(P.encode(v_out)) - 2 <= P.MAX_FRAME
    assert any(c in (P.Color.CYAN, P.Color.LTBLUE, P.Color.BLUE) for c in cols_out)
    assert v_out.glow is not None and v_out.glow.r0 == 0 and v_out.glow.ambient == (0, 0, 10)

    # Facing inward inside the visual shadow: dark void, no exterior disc, redshifted rim
    place(s, (0.3 * r_vis, 0.0, 0.0), fwd=(-1.0, 0.0, 0.0))
    v_in = sim.view_msg(pid, 2)
    cols_in = [p.args[0] for p in v_in.prims if p.op == P.Op.DOT]
    assert not any(c in (P.Color.CYAN, P.Color.LTBLUE) for c in cols_in)


def test_rocketing_into_black_hole_accelerates_faster_than_free_fall():
    """Facing into gravity and burning adds full dive thrust on top of fall without escape drain."""
    g, at = black_hole_sector()
    r0 = 6.0 * LS
    sim_idle = S.Sim(g, seed=1)
    clear_vex(sim_idle)
    _, s_idle = pilot(sim_idle, WARDEN)
    s_idle.sx, s_idle.sy = at
    place(s_idle, (r0, 0.0, 0.0), fwd=(-1.0, 0.0, 0.0))
    run(sim_idle, ticks(2))

    sim_dive = S.Sim(g, seed=1)
    clear_vex(sim_dive)
    _, s_dive = pilot(sim_dive, WARDEN)
    s_dive.sx, s_dive.sy = at
    place(s_dive, (r0, 0.0, 0.0), fwd=(-1.0, 0.0, 0.0))
    s_dive.set_speed = sim_dive.sublight_cap(s_dive)
    run(sim_dive, ticks(2))

    assert not s_dive.blackout
    assert V.length(s_dive.pos) < V.length(s_idle.pos) - 1e6
    assert V.dot(s_dive.vel, (-1.0, 0.0, 0.0)) > V.dot(s_idle.vel, (-1.0, 0.0, 0.0)) + 1e6
    assert s_dive.req[S.System.ENGINES] == pytest.approx(sim_dive._drive_draw(s_dive))


def test_escaping_strong_gravity_scales_energy_by_speed_and_pull():
    """Trying to climb away past drive tolerance requires speed past v_esc/alpha and drains energy."""
    g, at = black_hole_sector()
    sim = S.Sim(g, seed=1)
    clear_vex(sim)
    _, s = pilot(sim, WARDEN)
    s.sx, s.sy = at

    # Below dilated escape speed at 15 ls: cannot out-climb the well
    place(s, (15.0 * LS, 0.0, 0.0), fwd=(1.0, 0.0, 0.0))
    v_esc, alpha = sim._gravity_well(s)
    s.set_speed = 0.5 * v_esc / alpha
    cap0 = s.capacitor
    sim.step()
    low_eng_req = s.req[S.System.ENGINES]
    assert V.dot(s.vel, (1.0, 0.0, 0.0)) < 0.0

    # Higher requested speed and stronger gravity both scale up engine power draw and capacitor drain
    place(s, (15.0 * LS, 0.0, 0.0), fwd=(1.0, 0.0, 0.0))
    s.capacitor = cap0
    s.set_speed = 0.5 * sim.sublight_cap(s)
    sim.step()
    mid_eng_req = s.req[S.System.ENGINES]
    assert mid_eng_req > low_eng_req

    place(s, (12.0 * LS, 0.0, 0.0), fwd=(1.0, 0.0, 0.0))
    s.capacitor = cap0
    s.set_speed = 0.5 * sim.sublight_cap(s)
    sim.step()
    deep_eng_req = s.req[S.System.ENGINES]
    assert deep_eng_req > mid_eng_req
    assert s.capacitor < cap0
