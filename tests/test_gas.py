"""Reactor gas (gas.py): the tank, burning, collecting, running dry, trading."""
import json

import pytest

from expance_server import gas as GA
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import tech as T
from expance_server import vec as V
from expance_server.clock import ticks
from expance_server.galaxy import CLOUD, HOME, LS, Galaxy, ring_plan, void_sector
from expance_server.protocol import BodyKind, System
from expance_server.ships import ItemId, PartId as Pt

SEED = 7470
WARDEN = SH.TEMPLATES[3].design
FUSION = next(t.design for t in SH.TEMPLATES if t.design.count(Pt.FUSION_REACTOR) == 1)
FISSION = next(t.design for t in SH.TEMPLATES if t.design.count(Pt.FISSION) and not t.design.count(Pt.FUSION_REACTOR))
HOLD = next(t.design for t in SH.TEMPLATES if t.design.count(Pt.CARGO_HOLD) and t.design.count(Pt.FUSION_REACTOR))


@pytest.fixture
def sim():
    return S.Sim(Galaxy(SEED, "alpha", rings=1), seed=3)


def pilot(sim, design=FUSION, sector=HOME, pos=(3.0e12, 3.0e12, 0.0), name="ann"):
    pid = sim.add_player(name, credits=100_000)
    s = sim.launch(pid, design)
    s.sx, s.sy = sector
    s.docked, s.pos, s.ref, s.vel = None, pos, -2, V.ZERO
    sim.drain(pid)
    return s


def run(sim, sec):
    for _ in range(int(sec * P.TICK_RATE)):
        sim.step()


def texts(sim, s):
    return " / ".join(m.text for m in sim.drain(s.id) if isinstance(m, P.Msg))


def body(sim, sector, pred):
    info = sim.galaxy.sector(*sector)
    i = next(i for i, b in enumerate(info.bodies) if pred(b))
    return info.bodies[i], sim.where(*sector)[i]


def economy(design, level):
    s, i = next((s, i) for s, i, p in design.parts() if p.id == Pt.FUSION_REACTOR)
    return design.with_level(s, i, T.StatId.ECONOMY, level)


# ---- burning

def test_a_new_ship_has_a_full_tank_and_a_kilogram_lasts_minutes(sim):
    s = pilot(sim)
    assert s.gas == {ItemId.HYDROGEN: 100.0}
    s.capacitor = s.hull.stats.capacitor
    GA.burn(sim, s, 20.0 * 300, 1.0)                        # full output for 5 minutes
    assert s.gas[ItemId.HYDROGEN] == pytest.approx(99.0)
    before = GA.in_tank(s)
    run(sim, 60)
    used = before - GA.in_tank(s)
    assert 0 < used < 0.2                                   # what it draws at rest, not all it could
    assert used * 6000 == pytest.approx(sum(s.req) * 60, rel=0.05)


def test_poorest_gas_first_then_the_hold(sim):
    s = pilot(sim, HOLD)
    s.gas = {ItemId.HELIUM3: 50.0, ItemId.HYDROGEN: 1.0}
    s.cargo[ItemId.DEUTERIUM] = 500
    GA.burn(sim, s, GA.KINDS[ItemId.HYDROGEN].energy + GA.KINDS[ItemId.HELIUM3].energy, 1.0)
    assert s.gas == {ItemId.HELIUM3: pytest.approx(49.0)}
    GA.step(sim, s)
    assert s.gas[ItemId.DEUTERIUM] == int(GA.capacity(s) - 49.0) and GA.room(s) < 1


def test_fission_needs_none_and_carries_the_load_first(sim):
    s = pilot(sim, FISSION)
    assert GA.status(s) == GA.NONE and GA.report(s) == (0xFFFF, 0xFFFF) and not s.gas
    run(sim, 5)
    assert s.gen == 12.0 and "gas" not in texts(sim, s).lower()


def test_docked_ships_practice_and_the_servers_ships_burn_none(sim):
    s = pilot(sim)
    s.docked = 4
    run(sim, 5)
    assert GA.in_tank(s) == 100.0
    v = sim.spawn_vex(*HOME, V.ZERO)
    assert v.gas is None and not GA.dry(v)
    s.gas.clear()
    assert not GA.dry(s)


# ---- running dry

def test_out_of_gas_there_is_a_trickle_and_efficiency_raises_it(sim):
    s = pilot(sim, economy(FUSION, 3))
    plain = pilot(sim, FUSION, name="bob", pos=(3.1e12, 3.0e12, 0.0))
    for x in (s, plain):
        x.gas.clear()
    run(sim, 1.1)
    assert plain.gen == pytest.approx(7.0) and s.gen == pytest.approx(11.2)
    assert "background radiation" in texts(sim, plain) and GA.status(plain) == 0
    plain.set_speed = sim.sublight_cap(plain)               # everything on: the power fails ...
    run(sim, 60)
    assert "Power failure" in texts(sim, plain)
    for sys in (System.SHIELDS, System.SENSORS, System.WEAPONS, System.COOLING, System.RCS):
        plain.levels[sys] = 0
    plain.set_speed = 0.4 * sim.sublight_rating(plain)       # ... and with systems cut it holds
    run(sim, 90)
    texts(sim, plain)
    run(sim, 60)
    assert not plain.blackout and "Power failure" not in texts(sim, plain)


def test_efficiency_stretches_a_kilogram(sim):
    a, b = pilot(sim), pilot(sim, economy(FUSION, 3), name="bob", pos=(3.1e12, 3.0e12, 0.0))
    run(sim, 30)
    assert (100 - GA.in_tank(a)) / (100 - GA.in_tank(b)) == pytest.approx(1.3, rel=0.02)
    fission, fusion = SH.PARTS[Pt.FISSION].tech, SH.PARTS[Pt.FUSION_REACTOR].tech
    assert T.StatId.ECONOMY in fusion.upgrades and T.StatId.ECONOMY not in fission.upgrades
    assert T.StatId.ECONOMY not in fusion.base_upgrades      # stations burn none


def test_warnings_come_once_each(sim):
    s = pilot(sim)
    s.gas = {ItemId.HYDROGEN: 24.0}
    run(sim, 3)
    assert texts(sim, s).count("Gas low") == 1
    s.gas = {ItemId.HYDROGEN: 9.0}
    run(sim, 3)
    assert texts(sim, s).count("Gas low") == 1


def test_a_course_beyond_the_gas_aboard_is_flagged(sim):
    s = pilot(sim)
    s.gas = {ItemId.HYDROGEN: 0.5}
    sim.set_course(s.id, HOME[0] + 1, HOME[1], 0xFF)
    assert "Not enough gas" in texts(sim, s)
    s.gas = {ItemId.HYDROGEN: 100.0}
    sim.set_course(s.id, *HOME, 4)
    assert "Not enough gas" not in texts(sim, s)


# ---- collecting

def test_each_cloud_and_giant_gives_its_gas(sim):
    cloud = next(c for c, k in ring_plan(SEED, 1).items() if k == CLOUD) \
        if CLOUD in ring_plan(SEED, 1).values() else None
    cases = [(HOME, lambda b: b.name == "L4 cloud", 0.5, ItemId.HYDROGEN),
             (HOME, lambda b: b.name == "Jupiter", 3.0, ItemId.HELIUM3),
             (HOME, lambda b: b.name == "Neptune", 3.0, ItemId.HELIUM3),
             (void_sector(SEED, 1), lambda b: b.kind == BodyKind.NEBULA, 0.5, ItemId.EXOTIC_GAS)]
    if cloud:
        cases.append((cloud, lambda b: b.kind == BodyKind.NEBULA, 1.0, ItemId.DEUTERIUM))
    s = pilot(sim)
    for sector, pred, r, gas in cases:
        b, at = body(sim, sector, pred)
        s.sx, s.sy = sector
        s.pos = V.add(at, (r * b.radius, 0.0, 0.0))
        assert GA.source(sim, s)[0] == gas
        s.pos = V.add(at, (6.0 * b.radius, 0.0, 0.0))
        assert GA.source(sim, s) is None
    for name in ("Earth", "Mars", "Main belt"):
        b, at = body(sim, HOME, lambda b, n=name: b.name == n)
        s.sx, s.sy = HOME
        s.pos = V.add(at, (min(1.5 * b.radius, 0.3 * LS + b.radius), 0.0, 0.0))
        assert GA.source(sim, s) is None, name


def test_collecting_fills_the_tank_then_the_hold(sim):
    s = pilot(sim, HOLD)
    b, at = body(sim, HOME, lambda b: b.name == "L4 cloud")
    s.pos, s.ref = at, -2
    cap = GA.capacity(s)
    s.gas = {ItemId.HYDROGEN: cap - 3.0}
    for _ in range(50):
        GA.step(sim, s)
    assert s.gas[ItemId.HYDROGEN] == cap and s.cargo[ItemId.HYDROGEN] == 7
    assert GA.status(s) == 100 | GA.INTAKE and "Collecting hydrogen: L4 cloud." in texts(sim, s)
    s.warp = True
    GA.step(sim, s)
    assert "Collected 10 kg of hydrogen." in texts(sim, s) and GA.status(s) == 100
    s.warp = False
    s.cargo[ItemId.HYDROGEN] = sim.hold_capacity(s)
    for _ in range(20):
        GA.step(sim, s)
    assert texts(sim, s).count("No more room for gas.") == 1 and s.cargo[ItemId.HYDROGEN] == sim.hold_capacity(s)


# ---- trade, saving, refits

def test_hydrogen_is_sold_and_every_gas_is_bought(sim):
    s = pilot(sim, HOLD)
    s.docked, st = 4, sim.players[s.id]
    s.gas = {}
    cap, cr = int(GA.capacity(s)), st.credits
    assert "kg of hydrogen" in sim.trade(s.id, ItemId.HYDROGEN, cap + 50).text
    assert s.gas == {ItemId.HYDROGEN: cap} and s.cargo[ItemId.HYDROGEN] == 50
    assert st.credits == cr - 2 * (cap + 50)
    for gas, pays in ((ItemId.HYDROGEN, 1), (ItemId.DEUTERIUM, 3), (ItemId.HELIUM3, 6), (ItemId.EXOTIC_GAS, 20)):
        s.cargo[gas], cr = 10, st.credits
        assert sim.trade(s.id, gas, -10).text.startswith("Sold 10 kg of")
        assert st.credits == cr + 10 * pays
        if gas != ItemId.HYDROGEN:
            assert "collect it" in sim.trade(s.id, gas, 1).text


def test_without_a_hold_the_tank_can_still_be_filled(sim):
    s = pilot(sim)
    assert not sim.hold_capacity(s)
    s.docked, s.gas = 4, {ItemId.HYDROGEN: 40.0}
    sim.trade(s.id, ItemId.HYDROGEN, 500)
    assert s.gas == {ItemId.HYDROGEN: 100.0} and not s.cargo
    assert sim.trade(s.id, ItemId.HYDROGEN, 1).text == "The tank is full."


def test_the_buy_tab_takes_ten_at_a_time_up_to_the_tank(sim):
    from expance_server import panel as PN
    s = pilot(sim)
    s.docked, s.gas = 4, {ItemId.HYDROGEN: 75.0}
    sim.drain(s.id)

    def tab(name):
        p = PN.op(sim, s.id, P.PanelOp(P.PanelId.STATION, 0, 0, 0, ""))
        return next(i for i, t in enumerate(p.tabs) if t == name)
    buy = tab("Buy")
    ui = PN.ui_of(sim, s.id) if hasattr(PN, "ui_of") else None
    rows = PN._rows_buy(sim, s.id, s, ui or type("U", (), {"cart": {}, "sell": {}})())
    row = next(i for i, r in enumerate(rows) if r.act == ("item", ItemId.HYDROGEN))
    for _ in range(5):
        PN.op(sim, s.id, P.PanelOp(P.PanelId.STATION, buy, row, P.PanelKey.ADD, ""))
    PN.op(sim, s.id, P.PanelOp(P.PanelId.STATION, buy, row, P.PanelKey.ENTER, ""))
    assert s.gas == {ItemId.HYDROGEN: 100.0} and not s.cargo


def test_the_tank_is_saved_and_old_ships_get_a_full_one(sim):
    s = pilot(sim)
    s.gas = {ItemId.HELIUM3: 12.5, ItemId.HYDROGEN: 3.25}
    state = json.loads(json.dumps(sim.ship_state(s.id)))
    t = sim._make_ship(99, S.PLAYER, "x", *HOME, V.ZERO, s.design)
    assert sim._restore_ship(t, state) and t.gas == s.gas
    del state["gas"]
    assert sim._restore_ship(t, state) and t.gas == {ItemId.HYDROGEN: 100.0}
    for bad in ({"13": 1e9}, {"13": "x", "99": 5}, {"13": float("nan")}, [1]):
        GA.restore(t, bad)
        assert GA.in_tank(t) <= 100.0


def test_a_refit_keeps_the_gas(sim):
    s = pilot(sim, HOLD)
    s.docked = 4
    s.gas = {ItemId.HELIUM3: 30.0}
    assert sim.refit(s.id, HOLD).gas == {ItemId.HELIUM3: 30.0}
    bare = pilot(sim, FISSION, name="bob")
    bare.docked = 4
    assert sim.refit(bare.id, FUSION).gas == {ItemId.HYDROGEN: 100.0}


def test_the_wire(sim):
    s = pilot(sim)
    run(sim, 2)
    for m in (sim.status_msg(s.id), sim.power_msg(s.id)):
        (t, p), = P.FrameDecoder().feed(P.encode(m))
        assert P.decode(t, p) == m
    m = sim.power_msg(s.id)
    assert m.gas == 100 and 60 * 8 < m.gas_minutes < 0xFFFF and sim.status_msg(s.id).gas == 100


def test_every_gas_weighs_what_a_kilogram_does_and_the_tank_counts(sim):
    assert all(SH.ITEMS[i].mass_kg == 1 for i in GA.KINDS)
    s = pilot(sim)
    full = sim._mass_factor(s)
    s.gas.clear()
    assert full < sim._mass_factor(s) == 1.0


# ---- the Antimatter core

def antimatter(design=FUSION):
    s, i = next((s, i) for s, i, p in design.parts() if p.id == Pt.FUSION_REACTOR)
    rows = [list(r) for r in design.slots]
    rows[s][i] = int(Pt.ANTIMATTER_CORE)
    return SH.Design(design.frame, tuple(map(tuple, rows)))


def test_an_antimatter_core_makes_more_and_takes_twice_the_gas(sim):
    assert SH.derive(antimatter()).gen == 32.0
    a, b = pilot(sim), pilot(sim, antimatter(), name="bob", pos=(3.1e12, 3.0e12, 0.0))
    assert GA.capacity(a) == GA.capacity(b) == GA.in_tank(b) == 100.0
    run(sim, 30)
    assert (100 - GA.in_tank(b)) / (100 - GA.in_tank(a)) == pytest.approx(2.0, rel=0.02)     # (the same load)
    assert GA.report(b)[1] == pytest.approx(GA.report(a)[1] / 2, rel=0.02)
    lines = dict(SH.PARTS[Pt.ANTIMATTER_CORE].tech.lines())
    assert lines["Gas use"] == "200%" and lines["Destroyed"] == "explodes"


def test_out_of_gas_an_antimatter_core_has_the_same_trickle(sim):
    s = pilot(sim, antimatter())
    s.gas = {}
    sim.step()
    assert GA.dry(s) and s.gen == pytest.approx(7.0) and not s.blackout
    tech = SH.PARTS[Pt.ANTIMATTER_CORE].tech
    assert tech.upgraded({T.StatId.ECONOMY: 3}).dry_output == pytest.approx(11.2)
    assert tech.upgraded({T.StatId.OUTPUT: 3}).output == pytest.approx(41.6)


def test_an_antimatter_core_is_sold_from_ring_1_and_not_to_starbases():
    from expance_server.stations import STATION_PARTS
    assert SH.sold_further_out(FUSION, antimatter(), 0) == Pt.ANTIMATTER_CORE
    assert SH.sold_further_out(FUSION, antimatter(), 1) is None
    assert Pt.ANTIMATTER_CORE not in STATION_PARTS
