"""Electric damage (combat.py), magnetar sectors, their flares and hunters (magnetar.py),
and the arc cannon."""
import json

import pytest

from expance_server import actions as A
from expance_server import combat as C
from expance_server import galaxy as G
from expance_server import magnetar as MG
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import stations as SN
from expance_server import tech as T
from expance_server import vec as V
from expance_server.galaxy import HOME, LS, MAGNETAR, Galaxy, magnetar_sector
from expance_server.growth import World
from expance_server.ships import Alloy, PartId as Pt

from tests.test_outer import SEED, WARDEN, pilot, run, texts

AT = magnetar_sector(SEED, 1)


@pytest.fixture
def sim():
    return S.Sim(Galaxy(SEED, "alpha", rings=1), seed=3)


def near_star(sim, ls=400.0, name="ann", design=WARDEN):
    """Out of warp, clear of every planet's shadow (straight above the star)."""
    s = pilot(sim, name, design, sector=AT)
    s.pos = (0.0, 0.0, ls * LS)
    return s


def flare(sim):
    """The next one, now."""
    sim.ticks = (sim.magnetars.flares + 1) * MG.FLARE_TICKS
    sim.magnetars.step()


# ---- the damage

def test_a_scrambled_cargo_hold_loses_no_cargo(sim):
    s = near_star(sim)
    holds = s.hull.by_part[Pt.CARGO_HOLD]
    cap = sim.hold_capacity(s)
    item = min((i for i in S.ITEMS.values() if i.price), key=lambda i: i.mass_kg)
    s.cargo = {item.id: cap // item.mass_kg}
    had = dict(s.cargo)
    for m in holds:
        m.scrambled = 5.0
    sim._fit_cargo(s)
    assert cap > 0 and s.cargo == had and sim.hold_capacity(s) == cap
    for m in holds:
        m.hp = 0
    sim._fit_cargo(s)
    assert not s.cargo                          # (destroyed: it is lost, as ever)


def test_a_charge_past_what_a_module_holds_scrambles_it_and_harms_nothing():
    h = C.Hull(WARDEN)
    m = h.by_part[Pt.BRIDGE][0]
    before = ([x.structure for x in h.sections], [x.armor for x in h.sections], h.keel, [x.hp for x in h.modules])
    rep = h.apply(m.section, C.Damage(electric=0.9 * min(x.holds for x in h.in_section(m.section))))
    assert not rep.scrambled and rep.flags == C.DK_ELECTRIC and h.charged
    rep = h.apply(m.section, C.Damage(electric=1000.0))
    assert m in rep.scrambled and not m.online and m.efficiency == 0.0 and not h.working(Pt.BRIDGE)
    assert m.scrambled == C.SCRAMBLE_MAX and not rep.destroyed and not h.dead     # (alive: the ship is not lost)
    assert before == ([x.structure for x in h.sections], [x.armor for x in h.sections], h.keel, [x.hp for x in h.modules])
    for _ in range(int(C.SCRAMBLE_MAX / C.TICK) + 1):
        h.step_charge()
    assert m.online and m.guard > 0
    assert not h.apply(m.section, C.Damage(electric=1000.0)).scrambled            # just back: it holds
    for _ in range(int(C.REBOOT_GUARD / C.TICK) + 1):
        h.step_charge()
    assert not h.charged and h.apply(m.section, C.Damage(electric=1000.0)).scrambled


def test_charge_leaks_away():
    h = C.Hull(WARDEN)
    sec = h.by_part[Pt.BRIDGE][0].section
    for _ in range(20):                                       # 0.5 a hit, 5 s apart: gone by the next
        assert not h.apply(sec, C.Damage(electric=0.45 * min(m.holds for m in h.in_section(sec)))).scrambled
        for _ in range(int(5 / C.TICK)):
            h.step_charge()


def test_alloys_resist_it_each_in_its_way():
    assert SH.resist(Alloy.TITANIUM, "electric") < SH.resist(Alloy.STEEL, "electric") == 1.0
    assert SH.resist(Alloy.DURASTEEL, "electric") > 1.0
    takes = {}
    for a in Alloy:
        d = SH.Design(WARDEN.frame, WARDEN.slots, tuple(tuple(int(a) for _ in r) for r in WARDEN.slots))
        h = C.Hull(d)
        m = h.by_part[Pt.BRIDGE][0]
        takes[a] = m.holds / SH.resist(m.alloy, "electric")
    assert takes[Alloy.STEEL] < takes[Alloy.DURASTEEL] < takes[Alloy.TITANIUM]


def test_a_part_shows_its_resistance_and_when_it_is_back(sim):
    from expance_server import workshop as WS
    s = near_star(sim)
    m = s.hull.by_part[Pt.BRIDGE][0]
    lines = dict(WS.part_msg(sim, s.id, 4, m.section, m.slot, 0).lines)
    assert lines["EMP limit"] == "30, takes 100%"
    m.scrambled = 4.0
    assert dict(WS.part_msg(sim, s.id, 4, m.section, m.slot, 0).lines)["EMP limit"] == "offline 4 s"
    for part in SH.PARTS.values():                            # it fits the page beside the rest
        most = max([len(x.lines()) - 1 for x in SH.MUNITIONS.values()
                    if part.is_weapon and x.family == part.tech.family] + [0])
        assert 3 + len(part.tech.lines()) + most <= P.MAX_PART_LINES, part.name


# ---- where it is

def test_each_ring_has_one_and_it_keeps_the_rest_as_it_was(tmp_path):
    g = Galaxy(SEED, "alpha", rings=G.MAX_RINGS)
    for r in range(1, G.MAX_RINGS + 1):
        cells = G.ring_cells(r)
        assert [c for c in cells if g.sector(*c).env == MAGNETAR] == [magnetar_sector(SEED, r)]
        old, new = G.ring_plan(SEED, r, False, False), G.ring_plan(SEED, r, True, False)
        assert [c for c in cells if old[c] != new[c]] == [magnetar_sector(SEED, r)]
        assert old[magnetar_sector(SEED, r)] not in (G.VOID, G.WAYPOINT, G.RELIC)
        star = g.sector(*magnetar_sector(SEED, r)).bodies[0]
        assert star.look == "magnetar" and star.radius < 20e3 and star.lum > 0
    # a map from before there were any keeps its rings; those that open later have one
    path = tmp_path / "world.json"
    path.write_text(json.dumps({"v": 1, "born": 0.0, "rings": 2, "seeds": [1, 2], "asked": 3, "odd_from": 1}))
    w = World(str(path))
    assert (w.rings, w.magnetar_from) == (3, 3) and World(str(path)).magnetar_from == 3
    g = Galaxy(SEED, "alpha", rings=3, seeds=tuple(w.seeds), magnetar_from=3)
    assert [sum(g.sector(*c).env == MAGNETAR for c in G.ring_cells(r)) for r in (1, 2, 3)] == [0, 0, 1]
    assert World(str(tmp_path / "new.json")).magnetar_from == 1


# ---- the flares

def test_a_flare_weakens_with_distance():
    a = [MG.surge(ls * LS) for ls in (10, 60, 240, 960, 3840, 30000)]
    assert a[:4] == pytest.approx([90, 90, 45, 22.5]) and a[4] > MG.LEAST and a[5] == 0


def test_shields_then_modules_take_a_flare_and_a_planet_keeps_it_off(sim):
    s = near_star(sim, 200.0)
    s.shield = 0.0
    hp = [m.hp for m in s.hull.modules]
    flare(sim)
    down = [m for m in s.hull.modules if not m.online]
    assert down and [m.hp for m in s.hull.modules] == hp and s.hull.integrity == 1.0
    assert any(t.startswith("Scrambled: ") for t in texts(sim, s))
    # shields enough: nothing
    t = near_star(sim, 5000.0, "bob")
    t.shield = sim.shield_max(t)
    had = t.shield
    flare(sim)
    assert t.shield == pytest.approx(had - MG.surge(5000 * LS)) and all(m.online for m in t.hull.modules)
    # behind a planet: not even the shields feel it
    info = sim.galaxy.sector(*AT)
    i = next(i for i, b in enumerate(info.bodies) if b.kind == P.BodyKind.PLANET)
    at = sim.where(*AT)[i]
    c = near_star(sim, name="cat")
    c.pos = V.add(at, V.mul(V.norm(at), 3 * info.bodies[i].radius))
    flare(sim)
    assert all(m.online for m in c.hull.modules)
    c.pos = V.add(at, V.mul(V.norm(at), -3 * info.bodies[i].radius))
    c.shield = 0.0
    flare(sim)
    assert not all(m.online for m in c.hull.modules)


def test_warned_before_and_spared_at_warp_or_elsewhere(sim):
    s, far = near_star(sim, 200.0), pilot(sim, "far", sector=HOME)
    s.shield = 0.0
    sim.magnetars.at.clear()
    sim.ticks = MG.FLARE_TICKS - (MG.WARN_S - 1) * P.TICK_RATE
    sim.magnetars.step()
    assert any(f"flare in {MG.WARN_S} seconds" in t for t in texts(sim, s)) and not any("flare" in t for t in texts(sim, far))
    s.warp = True
    flare(sim)
    assert all(m.online for x in (s, far) for m in x.hull.modules)


def test_it_is_over_in_seconds_and_the_ship_flies_on(sim):
    s = near_star(sim, 160.0)
    s.shield = 0.0
    flare(sim)
    assert not all(m.online for m in s.hull.modules)
    sim.magnetars._run = lambda *a: None
    run(sim, C.SCRAMBLE_MAX + 1)
    assert all(m.online for m in s.hull.modules) and not s.destroyed


# ---- who lives there

def test_waves_of_magnars_then_the_dynamo_and_its_blueprint(sim):
    s = near_star(sim, 3000.0)
    mg = sim.magnetars
    sim.ticks = 16
    for wave in range(len(mg.WAVES) + 1):
        for _ in range(200):
            sim.ticks += P.TICK_RATE
            mg.step()
            s.hull.repair_all()
            if mg.at[AT].ids:
                break
        them = [sim.ships[i] for i in mg.at[AT].ids]
        assert them and all(o.clan == MG.MAGNAR and not o.cloaked for o in them if o.boss is None)
        assert all(s.id in o.hostile for o in them)
        for o in them:
            if o.boss is None:
                sim.discard(o.id)
        boss = [o for o in them if o.boss is not None]
        assert len(boss) == (wave == len(mg.WAVES))
    v = boss[0]
    assert v.boss.name == MG.DYNAMO and v.boss.surge > 1
    # flares feed it
    v.shield = 0.0
    flare(sim)
    assert v.shield > 0 and all(m.online for m in v.hull.modules)
    sim._destroy(v, s.id)
    assert sim.players[s.id].blueprints == {Pt.ARC_CANNON, Pt.FABRICATOR}
    mg.step()
    assert mg.beaten(*AT)


def hit(sim, by, s, amount=30.0):
    e = SH.PARTS[Pt.ARC_CANNON].tech
    return e.hit(sim, s, (1.0, 0.0, 0.0), e, amount, by.id, "Arc cannon")


def test_the_dynamos_arcs_put_a_ship_out_where_a_pilots_do_not(sim):
    s, by = near_star(sim), near_star(sim, name="bob")
    s.shield = 0.0
    hit(sim, by, s)
    few = sum(not m.online for m in s.hull.modules)
    s.hull.repair_all()
    b, might = MG.dynamo(*AT)
    v = sim.spawn_boss(b, *AT, s.pos)
    s.shield = 0.0
    hit(sim, v, s)
    many = [m for m in s.hull.modules if not m.online]
    assert len(many) > max(3, few) and len({m.section for m in many}) > 2
    # and past some of a shield
    s.hull.repair_all()
    s.shield = sim.shield_max(s)
    if s.shield:
        hit(sim, v, s)
        assert not all(m.online for m in s.hull.modules)


def test_the_arc_cannon_is_a_weapon_like_the_others():
    p = SH.PARTS[Pt.ARC_CANNON]
    assert p.is_weapon and p.tech.energy_weapon and p.tech.BRANCH == T.COMBAT and Pt.ARC_CANNON in SH.BLUEPRINTS
    assert SH.PARTS[Pt.BEAM_LASER].mass <= p.mass <= SH.PARTS[Pt.SOLAR_PULSE].mass
    assert p.tech.hit is A.hit_arc
    for d in (SH.MAGNAR_DESIGN, SH.DYNAMO_DESIGN):
        SH.validate(d, allow_ai=True)


# ---- stations

def test_a_station_there_needs_capacitor_banks(sim):
    needs = SN.site_needs(sim, *AT, (0.0, 0.0, 1500.0 * LS))
    assert needs[Pt.CAPACITOR] == MG.SURGE_BANKS
    s = near_star(sim, 1500.0)
    st = sim.book.found("Rock", "ann", *AT, s.pos)
    st.built, st.done_at = SN.STATION_STEEL, sim.book.now() - 5
    SN.fit_kit(st, needs)
    SN.spawn(sim, st)
    SN.tick(sim)
    o = sim.ships[st.ship]
    o.shield = 0.0
    flare(sim)
    assert all(m.online for m in o.hull.modules)
    for m in o.hull.by_part[Pt.CAPACITOR]:
        m.hp = 0.0
    MG_PEAK = MG.PEAK
    try:
        MG.PEAK = 10_000.0
        flare(sim)
    finally:
        MG.PEAK = MG_PEAK
    assert not any(m.online for m in o.hull.modules)
