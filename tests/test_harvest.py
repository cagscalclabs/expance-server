"""Reactors that live off what is around them (harvest.py)."""
import pytest

from expance_server import gas as GA
from expance_server import harvest as HV
from expance_server import helptables as HT
from expance_server import panel as PN
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import stations as SN
from expance_server import vec as V
from expance_server.galaxy import HOME, LS, MAGNETAR, Galaxy
from expance_server.protocol import BodyKind
from expance_server.ships import FrameId, PartId as Pt, StatId

from tests.test_gas import body, pilot, run, texts

HEAT, FIELD, PULL = Pt.THERMAL_REACTOR, Pt.INDUCTION_CORE, Pt.GRAVITY_REACTOR
FISSION = next(t.design for t in SH.TEMPLATES if t.design.count(Pt.FISSION) and not t.design.count(Pt.FUSION_REACTOR))
FAR = (3.0e12, 3.0e12, 0.0)


@pytest.fixture(scope="module")
def galaxy():
    return Galaxy(7470, "alpha", rings=4)


@pytest.fixture
def sim(galaxy):
    return S.Sim(galaxy, seed=3)


def swap(design, old, new):
    return SH.Design(design.frame, tuple(tuple(new if p == old else p for p in row) for row in design.slots),
                     extra=design.extra)


def makes(sim, s, part):
    return HV.output(sim, s, SH.PARTS[part].tech)


def at(sim, s, sector, pred, k=3.0):
    b, where = body(sim, sector, pred)
    s.sx, s.sy = sector
    s.pos = V.add(where, (b.radius * k, 0.0, 0.0))
    return b


def named(name):
    return lambda b: b.name == name


def find(sim, pred):
    for dx in range(-4, 5):
        for dy in range(-4, 5):
            sec = (HOME[0] + dx, HOME[1] + dy)
            if pred(sim.galaxy.sector(*sec)):
                return sec
    raise AssertionError("no such sector")


def test_open_space_gives_a_quarter(sim):
    s = pilot(sim, pos=FAR)
    for part in SH.COLLECTORS:
        t = SH.PARTS[part].tech
        assert makes(sim, s, part) == pytest.approx(t.output / 4) and t.trickle > S.LIFE_DRAW


def test_heat_falls_with_the_distance_from_the_star(sim):
    s = pilot(sim)
    got = []
    for name in ("Mercury", "Venus", "Earth", "Mars", "Jupiter"):
        at(sim, s, HOME, named(name))
        got.append(makes(sim, s, HEAT))
    assert got == sorted(got, reverse=True)
    assert got[2] == pytest.approx(8.0, rel=0.05) and got[0] > 20.0 > 2.5 > got[4]
    s.pos = V.add(sim.where(*HOME)[0], (166 * LS, 0.0, 0.0))       # where the autopilot stops
    assert 22.0 < makes(sim, s, HEAT) < 27.0


def test_fields_magnetar_giant_nebula(sim):
    s = pilot(sim)
    at(sim, s, HOME, named("Jupiter"))
    assert makes(sim, s, FIELD) == pytest.approx(18.0)
    at(sim, s, HOME, named("Earth"))
    assert makes(sim, s, FIELD) == pytest.approx(6.0)
    at(sim, s, HOME, named("Moon"))
    assert makes(sim, s, FIELD) == pytest.approx(3.0)
    sec = find(sim, lambda i: not i.env and any(b.kind == BodyKind.NEBULA for b in i.bodies))
    at(sim, s, sec, lambda b: b.kind == BodyKind.NEBULA, 0.9)
    assert makes(sim, s, FIELD) == pytest.approx(12.0)
    s.sx, s.sy = find(sim, lambda i: i.env == MAGNETAR)
    out = []
    for ls in (60, 500, 2000):
        s.pos = V.add(sim.where(s.sx, s.sy)[0], (ls * LS, 0.0, 0.0))
        out.append(makes(sim, s, FIELD))
    assert out[0] == pytest.approx(48.0) and out[0] > out[1] > out[2] > 3.0


def test_gravity_planets_and_holes(sim):
    s = pilot(sim)
    at(sim, s, HOME, named("Earth"))
    earth = makes(sim, s, PULL)
    at(sim, s, HOME, named("Jupiter"))
    assert 13.0 < earth < 16.0 < makes(sim, s, PULL)
    sec = find(sim, lambda i: any(b.kind == BodyKind.BLACK_HOLE for b in i.bodies))
    at(sim, s, sec, lambda b: b.kind == BodyKind.BLACK_HOLE)
    assert makes(sim, s, PULL) == pytest.approx(70.0)


def test_a_ship_runs_on_it_and_the_power_screen_shows_what_is_there(sim):
    s = pilot(sim, swap(FISSION, Pt.FISSION, HEAT))
    at(sim, s, HOME, named("Mercury"))
    run(sim, 1)
    assert s.gen == pytest.approx(s.gen_full) and s.gen > 18.0
    m = s.hull.by_part[HEAT][0]
    m.hp = m.max_hp * 0.5
    run(sim, 1)
    assert s.gen < 0.7 * s.gen_full
    s.pos, s.ref, s.vel = FAR, -2, V.ZERO
    run(sim, 1)
    assert s.gen == pytest.approx(2.0)                             # the quarter, damaged or not


def test_it_comes_back_from_a_power_failure_in_open_space(sim):
    s = pilot(sim, swap(FISSION, Pt.FISSION, HEAT), pos=FAR)
    s.capacitor, s.blackout = 0.0, True
    run(sim, s.hull.stats.capacitor * S.BLACKOUT_RESTART / (2.0 - S.LIFE_DRAW) + 2)
    assert "Power restored" in texts(sim, s)


def test_docked_it_makes_its_rating_at_least(sim):
    s = pilot(sim, pos=FAR)
    s.docked = 1
    assert [makes(sim, s, p) for p in SH.COLLECTORS] == [8.0, 12.0, 14.0]


def test_it_saves_gas(sim):
    base = next(t.design for t in SH.TEMPLATES if t.design.count(Pt.FUSION_REACTOR) == 1 and t.design.count(Pt.ARMOR))
    a, b = pilot(sim, base, name="ann"), pilot(sim, swap(base, Pt.ARMOR, HEAT), name="bob")
    for s in (a, b):
        at(sim, s, HOME, named("Venus"))
        s.capacitor = s.hull.stats.capacitor
    run(sim, 2)
    assert a.gas_use > 0 and b.gas_use < a.gas_use
    assert GA.capacity(b) == GA.capacity(a)


def test_the_shipyard_counts_the_quarter_and_output_upgrades_count(sim):
    d = swap(FISSION, Pt.FISSION, HEAT)
    SH.validate(d)
    assert SH.derive(d).gen == pytest.approx(2.0)
    t = SH.PARTS[HEAT].tech
    assert t.upgrades == (StatId.OUTPUT,)
    assert t.upgraded({int(StatId.OUTPUT): 3}).output > t.output * 1.25


def test_rings_and_masses():
    assert HEAT not in SH.OUTER_PARTS
    assert (SH.OUTER_PARTS[FIELD], SH.OUTER_PARTS[PULL]) == (2, 4)
    fission, fusion = SH.PARTS[Pt.FISSION].mass, SH.PARTS[Pt.FUSION_REACTOR].mass
    assert SH.PARTS[HEAT].mass < fission < SH.PARTS[FIELD].mass < fusion < SH.PARTS[PULL].mass


def test_names_fit_the_calculator():
    assert len(SH.PARTS) - len(SH.BASE_PARTS) <= 48
    for p in SH.COLLECTORS:
        x = SH.PARTS[p]
        assert len(x.name) <= 16 and len(x.abbr) <= 4 and len(x.blurb) <= 30
        assert all(len(v) <= 16 for _, v in x.tech.lines())
        assert "flying-harvest" in HT.effect(x)


def test_a_station_offers_what_its_pilot_has_reached(sim):
    s = pilot(sim)
    stn = type("Stn", (), dict(slots=4, modules=[], credits=0, steel=0))()

    def offered():
        return {r.act[1] for r in PN._rows_add(sim, s.id, stn, 0) if r.act[:1] == ("fit",)}
    assert set(SH.COLLECTORS) <= set(SN.STATION_PARTS)
    sim.players[s.id].reach = 0
    assert offered() & set(SH.COLLECTORS) == {HEAT}
    sim.players[s.id].reach = 4
    assert set(SH.COLLECTORS) <= offered()
