"""Black hole sectors: where and how big they are, what the hole does, who hunts there
(singularity.py), and the grav torpedo and its blueprint."""
import dataclasses
import json

import pytest

from expance_server import actions as A
from expance_server import advanced as AD
from expance_server import defaults as D
from expance_server import electrum as EL
from expance_server import galaxy as G
from expance_server import glow as GL
from expance_server import physics as PH
from expance_server import protocol as P
from expance_server import sensors as SE
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import singularity as SG
from expance_server import stations as SN
from expance_server import vec as V
from expance_server.galaxy import HOME, LS, SINGULAR, Galaxy, singular_sector
from expance_server.growth import World
from expance_server.ships import ItemId, PartId as Pt
from expance_server.void import Void

from tests.test_outer import SEED, WARDEN, pilot, run, texts

AT = singular_sector(SEED, 1)
PRINT = SH.ITEM_PRINTS[ItemId.GRAV_TORPEDO]


@pytest.fixture
def sim():
    return S.Sim(Galaxy(SEED, "alpha", rings=1), seed=3)


def near_hole(sim, wells=0.98, name="ann", design=WARDEN):
    """Out of warp, straight above the hole, so many radii of its gravity well out."""
    s = pilot(sim, name, design, sector=AT)
    s.pos = (0.0, 0.0, wells * sim.galaxy.sector(*AT).wells[0])
    return s


def burst(sim):
    """The next one, now."""
    sim.ticks = SG.burst_at(sim.singulars.burst + 1)
    sim.singulars.step()


def sectors(seeds=30):
    return [G.generate_outer(seed, *singular_sector(seed, r)) for seed in range(seeds) for r in (1, 4, 9)]


# ---- where it is

def test_each_ring_has_one_and_it_keeps_the_rest_as_it_was(tmp_path):
    g = Galaxy(SEED, "alpha", rings=G.MAX_RINGS)
    for r in range(1, G.MAX_RINGS + 1):
        cells, at = G.ring_cells(r), singular_sector(SEED, r)
        assert [c for c in cells if g.sector(*c).env == SINGULAR] == [at]
        old, new = G.ring_plan(SEED, r, True, False), G.ring_plan(SEED, r)
        assert [c for c in cells if old[c] != new[c]] == [at]
        assert old[at] not in (G.VOID, G.WAYPOINT, G.RELIC, G.MAGNETAR)
    # a map from before there were any keeps its rings; those that open later have one
    path = tmp_path / "world.json"
    path.write_text(json.dumps({"v": 1, "born": 0.0, "rings": 2, "seeds": [1, 2], "asked": 3, "odd_from": 1,
                                "magnetar_from": 1}))
    w = World(str(path))
    assert (w.rings, w.singular_from) == (3, 3) and World(str(path)).singular_from == 3
    g = Galaxy(SEED, "alpha", rings=3, seeds=tuple(w.seeds), singular_from=3)
    assert [sum(g.sector(*c).env == SINGULAR for c in G.ring_cells(r)) for r in (1, 2, 3)] == [0, 0, 1]
    assert World(str(tmp_path / "new.json")).singular_from == 1


def test_holes_of_every_size_and_every_look_leave_room_in_the_sector():
    size, looks = set(), set()
    for info in sectors():
        hole, m = info.bodies[0], SG.suns(info)
        assert hole.kind == P.BodyKind.BLACK_HOLE and hole.radius == pytest.approx(PH.schwarzschild(hole.mass))
        size.add("small" if m <= 50 else "middling" if m < G.SUPERMASSIVE else "super")
        looks.add(hole.look)
        assert info.safe[0] < 0.75 * G.SECTOR_HALF               # ships come in at warp
        for b in info.bodies[1:]:
            assert max(abs(x) for x in b.pos) < G.SECTOR_HALF
            if b.kind == P.BodyKind.PLANET:
                assert V.length(b.pos) > info.safe[0]            # and can hide behind a planet at warp speed's edge
        assert (hole.lum > 0) == (hole.look[-1] != "0")
        clouds = sum(b.kind == P.BodyKind.NEBULA for b in info.bodies)
        # (what falls in comes from a cloud, or off a star close by)
        assert int(hole.look[-2]) in (clouds, clouds + 1)
        assert int(hole.look[-2]) == clouds or info.count(P.BodyKind.STAR)
    assert size == {"small", "middling", "super"} and len(looks) >= 8


def test_what_falls_in_decides_how_it_looks():
    bare, full = D.hole_kind("hole 00"), D.hole_kind("hole 32")
    assert bare.gas == 0 and full.gas == 1 and full.rgb != D.hole_kind("hole 30").rgb
    light = [float((D.hole(f"hole {g}0").rgb.sum(-1) * D.hole(f"hole {g}0").alpha).sum()) for g in range(4)]
    assert light == sorted(light) and light[0] < 0.15 * light[3]
    hole = G.generate_outer(1, *singular_sector(1, 1)).bodies[0]
    d = 2 * PH.disc_radius(hole.radius)
    level = [GL.SOURCES[hole.kind](dataclasses.replace(hole, look=x), 0, d)[0] for x in ("hole 00", "hole 10", "hole 30")]
    assert level[0] == 0 < level[1] < level[2]


def test_command_warns_only_of_a_supermassive_one(sim):
    s = near_hole(sim)
    info = sim.galaxy.sector(*AT)
    for m, warned in ((20, False), (5_000, False), (G.SUPERMASSIVE, True)):
        sim.galaxy.sectors[AT] = dataclasses.replace(
            info, bodies=(dataclasses.replace(info.bodies[0], mass=m * PH.M_SUN), *info.bodies[1:]))
        SE.enter(sim, s)
        got = texts(sim, s)
        assert (list(SG.CAUTION) == [t for t in got if t in SG.CAUTION]) == warned
    assert all(len(t) <= 96 for t in SG.CAUTION)


def test_the_autopilot_stops_where_a_ship_can_wait_and_electrum_gathers(sim):
    for info in sectors(12):
        stop = sim.star_stop(info.bodies[0])
        assert stop > info.bodies[0].radius * 2 and stop < info.wells[0]
        assert SG.suns(info) < 100 or info.wells[0] - stop <= S.AP_WELL_LS * LS * 1.001 or info.bodies[0].lum > 0
        assert stop >= PH.hot_radius(info.bodies[0].lum)
        assert EL.magnetic(info, 0)


# ---- what it does

def test_radiation_burns_close_in_if_there_is_a_hot_disc():
    hot = next(i for i in sectors() if i.bodies[0].look[-1] == "2" and SG.suns(i) < 50)
    g = Galaxy(0, "alpha", rings=1)
    sim = S.Sim(g, seed=3)
    s = pilot(sim, "ann", sector=singular_sector(0, 1))
    g.sectors[(s.sx, s.sy)] = hot
    sim.singulars._run = lambda *a: None
    s.pos = (0.0, 0.0, 0.2 * hot.wells[0])
    s.shield = 0.0
    sim._hazards(s)
    assert max(x.heat for x in s.hull.sections) > 0
    b = sim.spawn_boss(SG.maw(s.sx, s.sy)[0], s.sx, s.sy, s.pos)
    sim._hazards(b)
    assert max(x.heat for x in b.hull.sections) == 0             # (its own live there)


def test_bursts_come_at_odd_times_and_the_same_for_all():
    at = [SG.burst_at(n) for n in range(1, 60)]
    gaps = {b - a for a, b in zip(at, at[1:])}
    assert at == sorted(at) and len(gaps) > 20 and min(gaps) > SG.WARN_S * P.TICK_RATE
    for n in (1, 7, 30):
        assert (SG.bursts(SG.burst_at(n) - 1), SG.bursts(SG.burst_at(n))) == (n - 1, n)


def test_a_burst_is_heat_the_shields_or_a_planet_keep_off(sim):
    sim.singulars._run = lambda *a: None
    s = near_hole(sim)
    felt = sim.singulars._felt(s)
    assert 0 < felt < SG.PEAK
    s.shield = 0.0
    burst(sim)
    assert max(x.heat for x in s.hull.sections) > 0 and not s.hull.dead
    assert any("Gamma-ray burst!" in t for t in texts(sim, s))
    # behind a planet, at warp and elsewhere: nothing
    sim.ticks = SG.burst_at(sim.singulars.burst + 1)               # (where the planets are then)
    info, where = sim.galaxy.sector(*AT), sim.where(*AT)
    i = next(i for i, b in enumerate(info.bodies) if b.kind == P.BodyKind.PLANET)
    c, far, fast = near_hole(sim, name="cat"), pilot(sim, "far", sector=HOME), near_hole(sim, name="fay")
    c.pos = V.add(where[i], V.mul(V.norm(where[i]), 3 * info.bodies[i].radius))
    fast.warp = True
    for x in (c, far, fast):
        x.shield = 0.0
    burst(sim)
    assert not any(y.heat for x in (c, far, fast) for y in x.hull.sections)
    # (the glow shows it)
    sim.ticks = SG.burst_at(5)
    assert SG.flash(sim, SINGULAR) == 1.0 and SG.flash(sim, "") == 0.0


def test_pilots_are_warned_of_a_burst(sim):
    sim.singulars._run = lambda *a: None
    s = near_hole(sim)
    sim.singulars.burst = sim.singulars.warned = 2
    sim.ticks = SG.burst_at(3) - (SG.WARN_S - 1) * P.TICK_RATE
    sim.singulars.step()
    assert "Gamma-ray burst in 10 seconds!" in texts(sim, s)


# ---- who lives there

def test_waves_of_baryx_then_the_maw_and_its_blueprint(sim):
    s = near_hole(sim)
    sg = sim.singulars
    sim.ticks = 16
    for wave in range(len(sg.WAVES) + 1):
        for _ in range(200):
            sim.ticks += P.TICK_RATE
            sg.step()
            s.hull.repair_all()
            if sg.at[AT].ids:
                break
        them = [sim.ships[i] for i in sg.at[AT].ids]
        few = [o for o in them if o.boss is None]
        assert them and all(o.clan == SG.BARYX and s.id in o.hostile for o in few)
        assert all(w.munition == ItemId.GRAV_TORPEDO and w.mag == 1 for o in few for w in o.weapons if w.ammo is not None)
        for o in few:
            sim.discard(o.id)
        boss = [o for o in them if o.boss is not None]
        assert len(boss) == (wave == len(sg.WAVES))
    v = boss[0]
    assert v.boss.name == SG.MAW and v.cargo == {ItemId.GRAV_TORPEDO: 3}
    assert SE.threat(sim, sim.galaxy.sector(*AT)) > 0
    sim._destroy(v, s.id)
    assert sim.players[s.id].blueprints == {PRINT}
    sg.step()
    assert sg.beaten(*AT) and SE.threat(sim, sim.galaxy.sector(*AT)) == 0


def meet_maw(sim, s):
    v = sim.spawn_boss(SG.maw(*AT)[0], *AT, V.add(s.pos, (3000.0, 0.0, 0.0)))
    v.hostile.add(s.id)
    sim.singulars.at[AT] = Void(ids={v.id})
    sim.singulars._run = lambda *a: None
    return v


def wreck(s, parts):
    for m in s.hull.modules:
        if m.part in parts:
            m.hp = 0.0


def test_the_maw_goes_for_drives_and_reactors(sim):
    s = near_hole(sim)
    v = meet_maw(sim, s)
    aft = s.frame.to_body(V.mul(s.frame.fwd, -1.0))
    sec, parts, spare = sim.tempers.aimed(v, s, aft, 1)
    assert Pt.FUSION_DRIVE in parts and Pt.FUSION_REACTOR in parts and spare      # (not the bridge)
    assert any(m.part in parts for m in s.hull.in_section(sec))
    for d in (SH.BARYX_DESIGN, SH.MAW_DESIGN):
        SH.validate(d, allow_ai=True)


def test_a_crippled_ship_is_left_to_fall_in(sim):
    info = sim.galaxy.sector(*AT)                                 # (a cold one: a hot disc has it sooner)
    sim.galaxy.sectors[AT] = dataclasses.replace(info, bodies=(dataclasses.replace(
        info.bodies[0], look="hole 10", lum=0.0), *info.bodies[1:]))
    s = near_hole(sim)
    v = meet_maw(sim, s)
    sim.singulars._leave_to_it(v)
    assert not sim.singulars.falls                                # (whole: it fights on)
    wreck(s, SH.ENGINES)
    sim.singulars._leave_to_it(v)
    assert s.id in sim.singulars.falls and s.id not in v.hostile
    assert any("leaves you to the black hole" in t for t in texts(sim, s))
    far = V.length(s.pos)
    run(sim, SG.FALL_S / 2)
    assert V.length(s.pos) < 0.35 * far and s.id not in v.hostile and not s.destroyed
    run(sim, SG.FALL_S / 2 + 1)
    assert s.destroyed and not sim.singulars.falls


@pytest.mark.parametrize("how", ["mended", "maw destroyed"])
def test_there_is_a_way_out_of_the_fall(sim, how):
    s, friend = near_hole(sim), near_hole(sim, name="bob")
    v = meet_maw(sim, s)
    wreck(s, SH.ENGINES)
    sim.singulars._leave_to_it(v)
    run(sim, 5)
    if how == "mended":
        s.hull.repair_all()
    else:
        sim._destroy(v, friend.id)
    sim.singulars.pull()
    assert not sim.singulars.falls
    at = V.length(s.pos)
    sim.singulars.pull()
    assert V.length(s.pos) == at
    assert any("break free" in t or "grip is gone" in t for t in texts(sim, s))


# ---- the grav torpedo

def test_part_of_a_grav_torpedo_goes_straight_to_the_ship(sim):
    def hit(item, name):
        s = near_hole(sim, name=name)
        s.shield = 0.0
        for sec in s.facet_max():
            s.facets[sec] = 1e6                                    # shields nothing gets through
        mun = SH.MUNITIONS[item]
        mun.hit(sim, s, (1.0, 0.0, 0.0), mun, 1.0, 0, "Torpedo")
        return [x.max_structure - x.structure for x in s.hull.sections]
    assert not any(hit(ItemId.HEAVY_TORPEDO, "a1"))
    got = hit(ItemId.GRAV_TORPEDO, "a2")
    assert all(x > 0 for x in got)
    heavy, grav = SH.MUNITIONS[ItemId.HEAVY_TORPEDO], SH.MUNITIONS[ItemId.GRAV_TORPEDO]
    assert (heavy.kinetic, heavy.explosive) == (grav.kinetic, grav.explosive) and 0 < A.GRAV_SHARE < 0.5
    assert SH.ITEMS[ItemId.HEAVY_TORPEDO].mass_kg < SH.ITEMS[ItemId.GRAV_TORPEDO].mass_kg < 1676


def test_it_is_sold_to_who_has_the_blueprint(sim):
    a, b = sim.add_player("Ann"), sim.add_player("Bee")
    it = SH.ITEMS[ItemId.GRAV_TORPEDO]
    pa, pb = sim.players[a], sim.players[b]
    assert not AD.sold(pa, it) and not AD.sold(None, it)
    pa.unlocked.add(PRINT)
    assert AD.sold(pa, it) and not AD.sold(pb, it)
    sim.shared.share(PRINT, "Ann")
    assert AD.sold(pb, it)
    sim.shared.rename("Ann", "Zed")
    assert AD.sold(pb, it)
    assert SH.print_name(PRINT) == "Grav torpedo" and PRINT not in SH.PARTS


# ---- stations

def test_a_station_there_needs_radiators(sim):
    s = near_hole(sim, 1.3)
    needs = SN.site_needs(sim, *AT, s.pos)
    assert needs[Pt.RADIATOR] >= SG.BURST_RADIATORS
    st = sim.book.found("Edge", "ann", *AT, s.pos)
    st.built, st.done_at = SN.STATION_STEEL, sim.book.now() - 5
    SN.fit_kit(st, needs)
    SN.spawn(sim, st)
    SN.tick(sim)
    o = sim.ships[st.ship]
    o.shield = 0.0
    burst(sim)
    assert not any(x.heat for x in o.hull.sections)
    for m in o.hull.by_part[Pt.RADIATOR]:
        m.hp = 0.0
    burst(sim)
    assert any(x.heat for x in o.hull.sections)
