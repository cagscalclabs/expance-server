"""Star systems beyond Home (systems.py): what there is, how often, and that a ship can live there."""
import dataclasses
import json
import math
from collections import Counter

import pytest

from expance_server import galaxy as G
from expance_server import physics as PH
from expance_server import protocol as P
from expance_server import sim as S
from expance_server import systems as Y
from expance_server import vec as V
from expance_server.growth import World
from expance_server.protocol import BodyKind

from tests.test_outer import pilot, texts

HOME, LS = G.HOME, G.LS
DAY = 86400.0


@pytest.fixture(scope="module")
def lot():
    """Every ordinary and Waypoint sector of some maps."""
    out = []
    for seed in range(1, 15):
        for ring in range(1, G.MAX_RINGS + 1):
            for (x, y), kind in G.ring_plan(seed, ring).items():
                if kind in ("", G.WAYPOINT):
                    out.append((kind, Y.generate_system(seed, x, y, 30 * DAY, kind == G.WAYPOINT)))
    return out


def suns(info):
    return [i for i, b in enumerate(info.bodies) if b.kind == BodyKind.STAR]


def planets(info):
    return [b for b in info.bodies if b.kind == BodyKind.PLANET
            and (b.parent < 0 or info.bodies[b.parent].kind != BodyKind.PLANET)]


def moons(info):
    return [b for b in info.bodies if b.kind == BodyKind.PLANET
            and b.parent >= 0 and info.bodies[b.parent].kind == BodyKind.PLANET]


def test_most_stars_are_red_dwarfs_and_have_few_planets(lot):
    assert sum(k.census for k in Y.KINDS.values()) == 1000
    assert all(sum(k.planets) == 100 for k in Y.KINDS.values())
    looks = Counter(i.bodies[s].look for _, i in lot for s in suns(i))
    n = sum(looks.values())
    assert 0.65 < looks["red"] / n < 0.85
    assert looks["red"] > looks["orange"] > looks["yellow"] > looks["white"]
    assert (looks["red giant"] + looks["blue giant"]) / n < 0.02
    count = Counter(len(planets(i)) for _, i in lot if suns(i))
    n = sum(count.values())
    assert sum(count[k] for k in range(5)) / n > 0.88
    assert 0 < sum(v for k, v in count.items() if k >= 6) / n < 0.08         # like Home: there are some


def test_some_have_two_stars_and_a_few_are_clusters(lot):
    many = Counter(len(suns(i)) for _, i in lot if suns(i))
    n = sum(many.values())
    assert 0.6 < many[1] / n < 0.8 and 0.15 < many[2] / n < 0.32
    assert 0 < sum(many[k] for k in (4, 5, 6)) / n < 0.04
    for _, i in lot:
        s = suns(i)
        if len(s) > 1:
            assert i.bodies[s[0]].pos == (0.0, 0.0, 0.0)
            assert i.bodies[s[0]].mass == max(i.bodies[k].mass for k in s)
        if len(s) > 3:
            assert i.count(BodyKind.NEBULA) == 2


def test_what_is_there_goes_with_the_star(lot):
    def alone(look):
        return [i for _, i in lot if len(suns(i)) == 1 and i.bodies[0].look == look]

    def giants(infos):
        return sum(any(b.radius > 40_000e3 for b in planets(i)) for i in infos) / len(infos)
    red, sunlike = alone("red"), alone("yellow") + alone("orange")
    assert giants(red) < 0.08 < giants(sunlike)
    # rock inside, gas outside the snow line (but for the odd one that came in)
    out = inner = 0
    for i in red + sunlike:
        snow = Y.SNOW_LS * math.sqrt(i.bodies[0].lum / PH.L_SUN)
        for b in planets(i):
            if b.radius > PH.GAS_GIANT_R:
                inner, out = inner + (b.dist < 0.99 * snow * LS), out + 1
    assert inner < 0.12 * out
    for i in alone("white dwarf"):                      # nothing near lived through the red giant
        assert all(b.dist > 700 * LS and b.look not in ("terran", "verdant") for b in planets(i))
    for _, i in lot:
        for b in planets(i):
            if b.look in ("terran", "verdant"):         # seas: enough light, not too much, and some weight
                k = i.suns[i.bodies.index(b)]
                assert b.radius >= Y.AIR_R and i.bodies[k].lum > 0


def test_nothing_is_in_the_fire_or_in_the_way(lot):
    for kind, i in lot:
        assert len(i.bodies) <= P.MAX_BODIES - 4
        assert len(i.stations()) == (kind == G.WAYPOINT)
        names = [b.name for b in i.bodies if b.name]
        assert len(set(names)) == len(names) and all(len(n) <= Y.CHART_MAX or n in G.STAR_NAMES.values() for n in names)
        for t in (0.0, 9 * DAY, 200 * DAY):
            at = i.positions(t)
            for k, b in enumerate(i.bodies):
                assert max(map(abs, at[k])) < 25_000 * LS and b.parent < k
                if b.kind not in (BodyKind.PLANET, BodyKind.STATION, BodyKind.ASTEROIDS):
                    continue
                assert all(V.dist(at[k], at[h]) > i.safe[h] for h in (*suns(i), *i.holes))
                assert all(V.dist(at[k], at[m]) > b.radius + i.bodies[m].radius for m in range(k)
                           if i.bodies[m].kind != BodyKind.NEBULA)


def test_moons_stay_with_their_planets(lot):
    crowd = 0
    for _, i in lot:
        crowd = max([crowd, *Counter(b.parent for b in moons(i)).values()])
        for b in moons(i):
            p = i.bodies[b.parent]
            assert b.radius < 0.5 * p.radius and b.name.startswith(p.name) and len(b.name) <= len(p.name) + 2
            if p.parent >= 0:
                assert b.dist < 0.5 * p.dist * (p.mass / (3 * i.bodies[p.parent].mass)) ** (1 / 3)
    assert crowd >= 5


def test_vex_hold_some_worlds_never_one_by_a_waypoint(lot):
    held = [i for _, i in lot if i.garrisons]
    assert 0.15 < len(held) / len(lot) < 0.45
    for i in held:
        for g in i.garrisons:
            b = i.bodies[g.body]
            assert b.kind in (BodyKind.PLANET, BodyKind.ASTEROIDS) and g.pos == b.arrival
            assert (g.level, g.might) == G.danger(i.sx, i.sy, g.pos) and 1 <= g.count <= 3
            for _, st in i.stations():
                for t in (0.0, 50 * DAY, 300 * DAY):
                    at = i.positions(t)
                    assert V.dist(at[g.body], at[i.bodies.index(st)]) > 0.9 * G.GARRISON_MIN_LS * LS
    c = G.ring_cells(G.FINAL_RING)[0]
    assert not any(Y.generate_system(s, *c).garrisons for s in range(40))


def test_open_rings_stay_as_they_are(tmp_path):
    path = tmp_path / "world.json"
    path.write_text(json.dumps({"v": 1, "born": 0, "rings": 2, "seeds": [1, 2], "asked": 3, "odd_from": 1,
                                "magnetar_from": 1, "singular_from": 1}))
    for _ in range(2):                                   # (and after a restart)
        w = World(str(path))
        assert (w.rings, w.systems_from) == (3, 3)
    assert World(str(tmp_path / "new.json")).systems_from == 1
    old = G.Galaxy(5, "alpha", rings=3, seeds=(1, 2, 3), systems_from=10)
    new = G.Galaxy(5, "alpha", rings=3, seeds=(1, 2, 3), systems_from=3)
    assert all(old.sector(*c) == new.sector(*c) for r in (1, 2) for c in G.ring_cells(r))
    assert any(old.sector(*c) != new.sector(*c) for c in G.ring_cells(3))
    plan = G.ring_plan(3, 3)                             # and there only what has a core changed
    assert all(old.sector(*c) == new.sector(*c) for c in G.ring_cells(3) if plan[c] not in ("", G.WAYPOINT, G.MAGNETAR, G.SINGULAR))


@pytest.fixture(scope="module")
def cores():
    return [G.generate_outer(seed, *f(seed, r), 9 * DAY) for seed in range(60) for r in (1, 5, 9)
            for f in (G.magnetar_sector, G.singular_sector)]


def test_magnetars_and_black_holes_have_what_such_a_thing_leaves(cores):
    seen = {}
    for i in cores:
        core, stars = i.bodies[0], [k for k in suns(i) if k]
        m = core.mass / PH.M_SUN
        kind = i.env if i.env == G.MAGNETAR else "small" if m <= 50 else "mid" if m < G.SUPERMASSIVE else "super"
        seen.setdefault(kind, []).append(len(stars))
        assert core.pos == (0.0, 0.0, 0.0) and core.parent < 0 and not i.garrisons
        assert planets(i) and len(i.bodies) <= P.MAX_BODIES - 4               # (somewhere to hide)
        for t in (0.0, 40 * DAY, 700 * DAY):
            at = i.positions(t)
            for k, b in enumerate(i.bodies):
                if b.kind in (BodyKind.PLANET, BodyKind.ASTEROIDS):
                    assert max(map(abs, at[k])) < 30_000 * LS
                    assert all(V.dist(at[k], at[h]) > i.safe[h] for h in (0, *stars))
                elif k in stars:                                              # a ship can get to it, and away
                    assert V.dist(at[k], at[0]) > i.wells[0]
    n = {k: sum(map(bool, v)) / len(v) for k, v in seen.items()}
    assert n[G.MAGNETAR] < 0.25 < n["small"] < 0.7 and n["mid"] > 0.9 and n["super"] > 0.9
    assert max(seen["mid"]) >= 3


def test_a_black_hole_with_a_star_close_by_feeds_on_it(cores):
    pairs = [i for i in cores if i.env == G.SINGULAR and i.bodies[0].mass <= 50 * PH.M_SUN and len(suns(i)) == 1]
    assert pairs and all(i.bodies[0].look[-2] != "0" for i in pairs)


def test_a_pulsar_is_small_dead_and_burnt(lot):
    got = [i for _, i in lot if i.bodies[0].look == "pulsar"]
    assert 0 < len(got) < 0.03 * len(lot)
    for i in got:
        assert i.bodies[0].radius < 20e3 and i.bodies[0].name == "Pulsar"
        assert all(b.look == "barren" for b in planets(i) if b.parent == 0 and b.radius < PH.GAS_GIANT_R)


def test_a_star_in_between_keeps_a_flare_off(cores):
    from expance_server import magnetar as MG
    info = next(i for i in cores if i.env == G.MAGNETAR and len(suns(i)) == 2)
    sim, at = _sim_with([("", info)], lambda i: True)
    k = suns(info)[1]
    s = pilot(sim, "Ace", sector=at)
    star = sim.where(*at)[k]
    s.pos = V.mul(star, 1.0 + 5 * info.bodies[k].radius / V.length(star))
    assert MG.way_to(sim, s) is None
    s.pos = V.mul(star, 0.8)
    assert MG.way_to(sim, s) is not None or any(b.kind == BodyKind.PLANET for b in info.bodies)


def _sim_with(lot, want):
    """A game where the sector east of Home is the first of `lot` that is as wanted."""
    info = next(i for _, i in lot if want(i))
    g = G.Galaxy(5, "alpha", rings=2)
    at = (HOME[0] + 1, HOME[1])
    g.sectors[at] = dataclasses.replace(info, sx=at[0], sy=at[1])
    return S.Sim(g, seed=3), at


def test_a_planet_is_lit_by_the_star_it_circles(lot):
    def wide(i):
        s = suns(i)
        return len(s) == 2 and any(b.parent == s[1] for b in planets(i)) and i.bodies[s[1]].dist > 4000 * LS
    info = next(i for _, i in lot if wide(i))
    second = suns(info)[1]
    k = next(k for k, b in enumerate(info.bodies) if b.parent == second and b.kind == BodyKind.PLANET)
    assert info.suns[k] == second
    assert G.Galaxy(5, "alpha").sector(*HOME).suns[3] == 0


def test_both_stars_burn_and_both_are_named(lot):
    sim, at = _sim_with(lot, lambda i: [i.bodies[s].look for s in suns(i)] in (["yellow"] * 2, ["orange"] * 2))
    info = sim.galaxy.sector(*at)
    for i in suns(info):
        s = pilot(sim, f"P{i}", sector=at)
        s.pos = V.add(sim.where(*at)[i], (PH.hot_radius(info.bodies[i].lum) * 0.2, 0.0, 0.0))
        sim._starlight(s, info)
        assert any(info.bodies[i].name in t for t in texts(sim, s))
        sim._crash(s, i)
        assert s.hull.cause in ("burned up in the yellow star", "burned up in the orange star")


def test_vex_wake_out_there_and_patrols_go_only_where_the_chart_does(lot):
    sim, at = _sim_with(lot, lambda i: len(i.garrisons) == 1 and not i.stations())
    info = sim.galaxy.sector(*at)
    g = info.garrisons[0]
    for c in [c for r in (1, 2) for c in G.ring_cells(r)]:            # (no other posts but this one)
        if c != at:
            sim.galaxy.sectors[c] = dataclasses.replace(sim.galaxy.sector(*c), garrisons=())
    here = next(c for c in G.ring_cells(1) if c != at and max(abs(c[0] - at[0]), abs(c[1] - at[1])) == 1)
    s = pilot(sim, "Ace", sector=here)
    st = sim.players[s.id]
    st.charted = {here}
    # Home is within reach too: its posts do not count here
    sim.galaxy.sectors[HOME] = dataclasses.replace(sim.galaxy.sector(*HOME), garrisons=())
    sim.assign_mission(s.id)
    assert st.mission is None
    st.charted.add(at)
    sim.assign_mission(s.id)
    assert st.mission.sector == at and st.mission.body == g.body
    s.sx, s.sy = at
    s.pos = V.add(sim.garrison_pos(info, g), (20_000.0, 0.0, 0.0))
    sim._spawn_posts()
    vex = [v for v in sim.ships.values() if v.garrison == (*at, g.body)]
    assert len(vex) == 1
