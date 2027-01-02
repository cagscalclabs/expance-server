"""Electrum (electrum.py), the Fabricator (fabricator.py), what a pilot's furthest ring
opens everywhere (advanced.reached) and moving a starbase (stations.move)."""
import json

import pytest

from expance_server import advanced as AD
from expance_server import electrum as EL
from expance_server import fabricator as FB
from expance_server import panel as PN
from expance_server import protocol as P
from expance_server import session as SS
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import stations as SN
from expance_server import vec as V
from expance_server.galaxy import HOME, LS, MAGNETAR, Galaxy, magnetar_sector, ring_cells
from expance_server.protocol import BodyKind, PanelId, PanelKey
from expance_server.ships import ItemId as I, PartId as Pt
from expance_server.store import PilotStore

from tests.test_stations import (WARDEN, Clock, dock_at, key, open_station, out_in_space, owned_station, pilot, place,
                                 row_of, waypoint)

SEED = 7470


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def world(clock):
    return S.Sim(Galaxy(SEED, "alpha", rings=6), stations=SN.StationBook(None, clock))


def texts(sim, pid):
    return [m.text for m in sim.drain(pid) if isinstance(m, P.Msg)]


def factory(sim, clock, n=1, **levels):
    """Docked at their own station, with fabricators."""
    pid, s, st = owned_station(sim, clock)
    st.credits, st.steel, st.slots = 10_000_000, 5000, 12
    for _ in range(n):
        st.add_module(Pt.FABRICATOR)
        st.modules[-1][1].update(levels)
    SN.refit(sim, st)
    sim.ships[st.ship].capacitor = sim.ships[st.ship].hull.stats.capacitor
    return pid, s, st


def work(sim, st, seconds):
    """Only its fabricators, on full power."""
    for _ in range(int(seconds)):
        o = sim.ships[st.ship]
        o.capacitor = o.hull.stats.capacitor
        FB.step(sim, st)


# ---- electrum

@pytest.mark.parametrize("hole", [False, True])
def test_electrum_gathers_by_itself_near_strong_magnetic_fields_only(world, hole):
    sim = world
    pid, s = pilot(sim, design=WARDEN)
    if hole:
        at, i = next((c, k) for r in range(1, 7) for c in ring_cells(r)
                     for k, b in enumerate(sim.galaxy.sector(*c).bodies) if b.kind == BodyKind.BLACK_HOLE)
    else:
        at, i = magnetar_sector(SEED, 1), 0
        assert sim.galaxy.sector(*at).env == MAGNETAR
    s.sx, s.sy = at
    s.docked, s.warp, s.vel = None, False, V.ZERO
    stop = sim.star_stop(sim.galaxy.sector(*at).bodies[i])
    s.pos = V.add(sim.where(*at)[i], (0.0, 0.0, stop * 1.01))              # (where the autopilot leaves a ship)
    texts(sim, pid)
    for _ in range(EL.PIECE_S * 3):
        EL.step(sim, s)
    said = texts(sim, pid)
    assert s.cargo[I.ELECTRUM] == 3 and any(t.startswith("Collecting electrum") for t in said)
    assert any(t.startswith("First electrum!") for t in said)
    s.pos = V.add(s.pos, (0.0, 0.0, stop))                                 # further out: none
    for _ in range(EL.PIECE_S * 3):
        EL.step(sim, s)
    assert s.cargo[I.ELECTRUM] == 3 and texts(sim, pid) == ["Collected 3 electrum."]


def test_there_is_none_at_home_and_none_past_a_full_hold(world):
    sim = world
    pid, s = pilot(sim, design=WARDEN)
    s.docked = None
    assert EL.source(sim, s) is None
    s.sx, s.sy = magnetar_sector(SEED, 1)
    s.pos = (0.0, 0.0, 200 * LS)
    s.cargo[I.STEEL] = sim.hold_capacity(s) // 98
    s.cargo[I.DART] = (sim.hold_capacity(s) - SH.cargo_kg(s.cargo)) // 15
    for _ in range(EL.PIECE_S * 4):
        EL.step(sim, s)
    assert I.ELECTRUM not in s.cargo and texts(sim, pid).count("No room in the hold for electrum.") == 1


def test_electrum_is_the_best_alloy_against_charge_and_a_part_rebuilds_in_it():
    e = SH.ALLOYS[SH.Alloy.ELECTRUM]
    for a in SH.ALLOYS.values():
        assert e.electric <= a.electric
    for base in (SH.Alloy.STEEL, SH.Alloy.TITANIUM, SH.Alloy.DURASTEEL):
        a = SH.ALLOYS[base]
        assert e.strength >= a.strength and all(getattr(e, k) <= getattr(a, k)
                                                for k in ("thermal", "kinetic", "explosive", "electric"))
    r = FB.RECIPES[I.ELECTRUM_PLATE]
    assert r.needs == {I.TITANIUM: 2, I.ELECTRUM: 4}


# ---- a ring reached

def test_what_a_ring_opens_is_open_everywhere_once_the_pilot_has_docked_there(world):
    sim = world
    pid, s = waypoint(sim, credits=1_000_000)
    st = sim.players[pid]
    s.sx, s.sy = HOME
    open_station(sim, pid)
    assert st.reach == 0 and not any("lectrum" in r.cells for r in PN._rows(sim, pid))
    assert "ring 6" in sim.trade(pid, I.ELECTRUM_PLATE, 1).text
    home = (s.sx, s.sy, s.docked, s.pos)
    far = next(c for c in ring_cells(6) if sim.galaxy.sector(*c).stations())
    s.sx, s.sy = far
    texts(sim, pid)
    sim._dock(s, sim.galaxy.sector(*far).stations()[0][0])
    said = " ".join(texts(sim, pid))
    assert st.reach == 6 and "Electrum plate" in said and "Auto-repair" in said and "Advanced training II" in said
    s.sx, s.sy, s.docked, s.pos = home                                      # back home: still so
    assert "Bought 2 electrum plates" in sim.trade(pid, I.ELECTRUM_PLATE, 2).text
    st.points["diplomacy"] = 6
    assert not AD.unlock(sim, pid, "defense").startswith("!") and not AD.unlock(sim, pid, "defense").startswith("!")
    other = sim.add_player("Bee")
    assert sim.players[other].reach == 0                                    # each for themself


def test_a_starbase_out_there_counts_as_getting_there_and_sells_the_new_goods(world, clock):
    sim = world
    pid, s, st = owned_station(sim, clock, credits=1_000_000)
    p = sim.players[pid]
    assert p.reach == 0 and [k for k, _ in PN._tabs(sim, s)] == ["vault", "refit", "inv", "build"]
    st.sx, st.sy = next(iter(ring_cells(6)))
    sim.ships[st.ship].sx, sim.ships[st.ship].sy = st.sx, st.sy
    st.opened = False                                                       # (finished just now)
    SN.tick(sim)
    assert p.reach == 6
    p.reach = 6
    st.sx, st.sy = sim.ships[st.ship].sx, sim.ships[st.ship].sy = s.sx, s.sy
    assert [k for k, _ in PN._tabs(sim, s)] == ["vault", "refit", "buy", "inv", "build"]
    m = open_station(sim, pid, 2)
    assert m.rows and all("lectrum" in r.cells or r.flags & P.PANEL_ROW_HEAD for r in m.rows)


def test_reach_and_known_goods_are_saved(tmp_path):
    a = PilotStore(tmp_path / "p.json")
    a.put("Kai", reach=4, known={I.DURASTEEL, I.ELECTRUM})
    b = PilotStore(tmp_path / "p.json")
    assert b.reach("kai") == 4 and b.known("kai") == {I.DURASTEEL, I.ELECTRUM}
    b.data["kai"].update(reach="x", known=[999, "y", True])
    assert b.reach("kai") == 0 and b.known("kai") == set() and b.reach("nobody") == 0


# ---- the fabricator

def test_no_ship_can_carry_a_fabricator_and_no_shipyard_shows_it():
    assert Pt.FABRICATOR in SH.BLUEPRINTS and Pt.FABRICATOR in SN.STATION_PARTS
    assert Pt.FABRICATOR not in {p.id for m in SS.parts_msgs(SH.BLUEPRINTS) for p in m.parts}
    for s, row in enumerate(WARDEN.slots):
        for i, was in enumerate(row):
            if was != Pt.BRIDGE:
                rows = [list(r) for r in WARDEN.slots]
                rows[s][i] = Pt.FABRICATOR
                with pytest.raises(SH.DesignError):
                    SH.validate(SH.Design(WARDEN.frame, tuple(map(tuple, rows))))


def test_only_who_has_the_blueprint_fits_one(world, clock):
    sim = world
    pid, s, st = owned_station(sim, clock)
    open_station(sim, pid, 2)
    key(sim, pid, PanelId.STATION, PanelKey.ENTER, row_of(sim, pid, "Add a module"), 2)
    assert not any(r.act[:2] == ("fit", Pt.FABRICATOR) for r in PN._rows(sim, pid))
    assert any(r.act[:1] == ("fit",) for r in PN._rows(sim, pid))
    sim.players[pid].unlocked.add(Pt.FABRICATOR)
    assert any(r.act[:2] == ("fit", Pt.FABRICATOR) for r in PN._rows(sim, pid))


def test_recipes_make_no_credits_out_of_steel_and_no_mass_out_of_nothing():
    steel = SH.ITEMS[I.STEEL].price
    raw_minerals = {I.ELECTRUM, I.EXOTIC_PARTICLE}
    for item, r in FB.RECIPES.items():
        def cost(k):                                       # bought as steel, all the way down
            return steel if k == I.STEEL else sum(n * cost(j) for j, n in FB.RECIPES[k].needs.items()) \
                / FB.RECIPES[k].makes if k not in raw_minerals else SH.ITEMS[k].price * SH.SELL_RATE
        assert sum(n * SH.ITEMS[k].mass_kg for k, n in r.needs.items()) >= SH.ITEMS[item].mass_kg * r.makes
        if item not in (I.ELECTRUM_PLATE, I.NEUTRONIUM_PLATE, I.VOIDSTEEL_PLATE, I.TEMPORAL):
            assert sum(n * cost(k) for k, n in r.needs.items()) >= int(SH.ITEMS[item].price * SH.SELL_RATE) * r.makes
    goods = {i.id for i in SH.ITEMS.values()} - {I.STEEL, I.ELECTRUM, I.EXOTIC_PARTICLE, I.FREIGHT}
    assert set(FB.RECIPES) == goods


def test_it_makes_what_its_owner_has_access_to(world, clock):
    sim = world
    pid, s, st = factory(sim, clock)
    p = sim.players[pid]
    p.known.clear()
    assert I.TITANIUM in FB.choices(p) and I.TORPEDO in FB.choices(p)
    assert not {I.DURASTEEL, I.ELECTRUM_PLATE, I.TEMPORAL, I.HELIUM3} & set(FB.choices(p))
    s.cargo[I.DURASTEEL] = 1                               # had one once: for good
    sim._cargo_changed(s)
    del s.cargo[I.DURASTEEL]
    sim._cargo_changed(s)
    assert I.DURASTEEL in FB.choices(p) and I.ELECTRUM_PLATE not in FB.choices(p)
    s.cargo[I.ELECTRUM] = 1                                # the first piece teaches the plate
    sim._cargo_changed(s)
    assert I.ELECTRUM_PLATE in FB.choices(p)
    p.known.clear()
    p.reach = 6                                            # (or a Waypoint sells it to them)
    assert I.ELECTRUM_PLATE in FB.choices(p)


def test_steel_becomes_titanium_and_titanium_torpedoes(world, clock):
    sim = world
    pid, s, st = factory(sim, clock)
    f = st.fabs[0]
    f["make"], f["keep"], st.steel, st.stock = int(I.TORPEDO), 1, 100, {}
    work(sim, st, 1)
    assert f["now"] == I.TITANIUM and st.steel == 97
    work(sim, st, 2 * 300 + 800 + 10)
    assert st.stock == {I.TORPEDO: 1} and st.steel == 100 - 2 * 3 - 4
    work(sim, st, 50)
    assert st.steel == 90 and FB.says(f).startswith("Done")                # as many as it was told to keep
    f["keep"], st.steel = 5, 2
    texts(sim, pid)
    other = sim.add_player("Passer")
    sim.drain(other)
    work(sim, st, 5)
    assert FB.says(f) == "Needs steel plate." and st.steel == 2
    got = [m for m in sim.drain(pid) if isinstance(m, P.Msg) and "fabricator stopped" in m.text]
    assert [m.channel for m in got] == [P.Channel.SYSTEM]                  # told once, a line and no banner
    assert not any("fabricator" in t for t in texts(sim, other))           # and nobody else


def test_an_electrum_plate_takes_titanium_and_four_pieces(world, clock):
    sim = world
    pid, s, st = factory(sim, clock)
    f = st.fabs[0]
    f["make"], st.steel, st.stock = int(I.ELECTRUM_PLATE), 100, {int(I.ELECTRUM): 5}
    work(sim, st, 2 * 300 + 1200 + 10)
    assert st.stock[I.ELECTRUM_PLATE] == 1 and st.stock[I.ELECTRUM] == 1 and st.steel <= 94
    work(sim, st, 2000)
    assert st.stock[I.ELECTRUM_PLATE] == 1 and FB.says(f) == "Needs electrum."


def test_upgrades_make_it_faster_and_thriftier(world, clock):
    sim = world
    pid, s, st = factory(sim, clock, 2)
    st.modules[-1][1].update({int(SH.StatId.THRIFT): 10, int(SH.StatId.HASTE): 10})
    SN.refit(sim, st)
    slow, fast = [m.tech for m in FB.units(sim, st)]
    assert fast.rate == pytest.approx(3 * slow.rate) and fast.material == pytest.approx(0.6)
    st.fabs[1].update(make=int(I.DURASTEEL), keep=1000)
    st.steel = 1000
    work(sim, st, 20 * 800 / 3 + 5)
    n = st.stock[I.DURASTEEL]
    assert n >= 20 and 1000 - st.steel == pytest.approx((n + 1) * 8 * 0.6, abs=1.01)   # (one more begun)


def test_it_leaves_the_guns_their_power(world, clock):
    sim = world
    pid, s, st = factory(sim, clock)
    f, o = st.fabs[0], sim.ships[st.ship]
    f.update(make=int(I.TITANIUM))
    o.capacitor = FB.RESERVE * o.hull.stats.capacitor
    FB.step(sim, st)
    assert FB.says(f) == "Waiting for power." and o.capacitor == FB.RESERVE * o.hull.stats.capacitor


def test_the_panel_sets_it_and_feeds_the_stock(world, clock):
    sim = world
    pid, s, st = factory(sim, clock)
    st.steel = 100                           # (plates take room: 5000 would be more than it holds)
    p = sim.players[pid]
    p.known |= {I.ELECTRUM}
    s.cargo = p.cargo = {I.ELECTRUM: 9}
    st.stock = {}
    open_station(sim, pid, 2)
    key(sim, pid, PanelId.STATION, PanelKey.STAT, row_of(sim, pid, "Fabricator"), 2)
    for _ in range(3):
        key(sim, pid, PanelId.STATION, PanelKey.ADD, row_of(sim, pid, "Makes"), 2)
    assert st.fabs[0]["make"] == FB.choices(p)[2] != 0
    key(sim, pid, PanelId.STATION, PanelKey.ADD, row_of(sim, pid, "Keep"), 2)
    assert st.fabs[0]["keep"] == FB.KEEP + FB.KEEP_STEP
    key(sim, pid, PanelId.STATION, PanelKey.STAT, 0, 2)
    row_of(sim, pid, "Inventory")
    rows = PN._rows(sim, pid)
    at = next(i for i, r in enumerate(rows) if r.act == ("take", I.ELECTRUM))
    for _ in range(12):                                                     # (all nine, no more)
        key(sim, pid, PanelId.STATION, PanelKey.ADD, at)
    key(sim, pid, PanelId.STATION, PanelKey.ENTER, at)
    assert st.stock == {I.ELECTRUM: 9} and I.ELECTRUM not in s.cargo
    key(sim, pid, PanelId.STATION, PanelKey.SUB, at)
    key(sim, pid, PanelId.STATION, PanelKey.ENTER, at)
    assert st.stock == {I.ELECTRUM: 8} and s.cargo == {I.ELECTRUM: 1}


def test_a_member_cannot_change_what_it_makes(world, clock):
    sim = world
    pid, s, st = factory(sim, clock)
    bee, b = pilot(sim, "Bee")
    st.members.append("Bee")
    dock_at(sim, bee, b, st)
    open_station(sim, bee, 1)
    key(sim, bee, PanelId.STATION, PanelKey.STAT, row_of(sim, bee, "Fabricator"), 1)
    m = key(sim, bee, PanelId.STATION, PanelKey.ADD, row_of(sim, bee, "Makes"), 1)
    assert m.note.startswith("!Only the owner") and st.fabs[0]["make"] == 0


def test_its_orders_survive_a_restart_and_go_with_it(world, clock):
    sim = world
    pid, s, st = factory(sim, clock, 2)
    st.fabs[1].update(make=int(I.DART), keep=60)
    work(sim, st, 5)
    again = SN.Station.from_json(json.loads(json.dumps(st.to_json())))
    assert again.fabs[1]["now"] == I.DART and again.fabs[1]["keep"] == 60
    assert again.fabs[1]["left"] == pytest.approx(st.fabs[1]["left"], abs=0.02)
    raw = json.loads(json.dumps(st.to_json()))
    raw["fabs"] = [{"make": 999, "keep": -4, "left": "x", "carry": {"4": 77}}]
    assert SN.Station.from_json(raw).fabs == [FB.blank(), FB.blank()]
    first = next(k for k, entry in enumerate(st.modules) if entry[0] == Pt.FABRICATOR)
    st.detach(first)                                                        # the other one keeps its orders
    assert len(st.fabs) == 1 and st.fabs[0]["make"] == I.DART


# ---- moving a starbase

def ready(sim, clock):
    """An owner out in space, far from their station, that could move."""
    pid, s, st = owned_station(sim, clock)
    st.credits, st.steel = 100_000, 200
    out_in_space(sim, s, 25_000.0)
    sim.ticks += 20_000
    key(sim, pid, PanelId.SPACE, PanelKey.OPEN)
    return pid, s, st


def move_row(sim, pid):
    s = sim.ships[pid]
    return next((i, r) for i, r in enumerate(PN._rows_space(sim, s, sim.players[pid])) if r.act[:1] == ("move",))


def test_a_starbase_moves_for_a_tenth_of_what_it_cost(world, clock):
    sim = world
    pid, s, st = ready(sim, clock)
    st.stock = {int(I.DART): 7}
    cr, steel = st.move_price()
    c, p = SN.module_price(Pt.FISSION)
    assert cr == -(-(SN.STATION_COST + c) // 10) and steel == -(-(SN.STATION_STEEL + p) // 10)
    i, _ = move_row(sim, pid)
    m = key(sim, pid, PanelId.SPACE, PanelKey.ENTER, i)
    assert "again" in m.note and not st.moving                              # asks first
    old = st.ship
    key(sim, pid, PanelId.SPACE, PanelKey.ENTER, i)
    assert st.moving and st.credits == 100_000 - cr and st.steel == 200 - steel and st.stock == {I.DART: 7}
    o = sim.ships[st.ship]
    assert old not in sim.ships and sim.dist(s, o) == pytest.approx(SN.STATION_DEPLOY, rel=0.01)
    assert not sim.charted(s.sx, s.sy) and not sim._may_dock(s, st)[0]      # nothing works yet
    SN.step(sim, o)
    assert o.shield == 0 and sim.book.finished_of("Ann") == 0
    assert any("moving in" in r.cells for r in PN._rows_space(sim, s, sim.players[pid]))
    back = SN.Station.from_json(json.loads(json.dumps(st.to_json())))
    assert back.moving and back.moved == st.moved and back.done_at == st.done_at
    clock.t += SN.MOVE_S + 1
    texts(sim, pid)
    SN.tick(sim)
    assert not st.moving and st in sim.charted(s.sx, s.sy) and sim._may_dock(s, st)[0]
    assert any("working again" in t for t in texts(sim, pid)) and len(st.modules) == 1
    assert "again in" in SN.move_problem(sim, st)                            # not twice a day
    clock.t += SN.MOVE_EVERY
    assert SN.move_problem(sim, st) == ""


@pytest.mark.parametrize("spoil,why", [
    (lambda sim, st, s: setattr(sim.ships[st.ship], "last_hit", sim.ticks - 100), "attack"),
    (lambda sim, st, s: st.foes.update({77: sim.ticks}), "attack"),
    (lambda sim, st, s: setattr(sim.endgame, "raid", {"station": st.id}), "Time-shifters"),
    (lambda sim, st, s: setattr(st, "credits", 5), "pool"),
    (lambda sim, st, s: setattr(st, "steel", 0), "inventory"),
    (lambda sim, st, s: setattr(s, "warp", True), "warp"),
])
def test_it_does_not_move_out_of_a_siege_or_unpaid(world, clock, spoil, why):
    sim = world
    pid, s, st = ready(sim, clock)
    assert PN.move_refused(sim, s, st) == ""
    spoil(sim, st, s)
    assert why in PN.move_refused(sim, s, st)
    i, r = move_row(sim, pid)
    for _ in range(2):
        key(sim, pid, PanelId.SPACE, PanelKey.ENTER, i)
    assert not st.moving


def test_somebody_docked_holds_it_and_a_harsh_place_asks_for_its_modules(world, clock):
    sim = world
    pid, s, st = ready(sim, clock)
    bee, b = pilot(sim, "Bee")
    st.members.append("Bee")
    dock_at(sim, bee, b, st)
    assert "docked" in PN.move_refused(sim, s, st)
    b.docked, b.berth = None, 0
    s.sx, s.sy = magnetar_sector(SEED, 1)
    s.pos = (0.0, 0.0, 9_000 * LS)
    assert "capacitor banks" in PN.move_refused(sim, s, st)
    st.slots, st.credits, st.steel = 12, 1_000_000, 1000
    for _ in range(2):
        st.add_module(Pt.CAPACITOR)
    SN.refit(sim, st)
    assert PN.move_refused(sim, s, st) == ""


def test_the_new_lines_fit_the_calculator(world, clock):
    sim = world
    pid, s, st = factory(sim, clock)
    p = sim.players[pid]
    p.known, p.reach, st.name = set(FB.RECIPES) | {I.ELECTRUM}, 6, "Kestrelhaven"
    s.cargo[I.ELECTRUM] = 5
    st.stock = {int(i): 100 for i in FB.RECIPES}
    seen = []
    for tab in range(4):
        open_station(sim, pid, tab)
        seen += PN._rows(sim, pid)
    for item in FB.RECIPES:
        st.fabs[0].update(make=int(item), now=int(item), left=5.0, why="")
        open_station(sim, pid, 3)
        seen += PN._rows(sim, pid)
    out_in_space(sim, s, 25_000.0)
    seen += PN._rows_space(sim, s, p)
    for r in seen:
        assert len(r.cells) <= P.PANEL_CELL, r.cells
        assert len(r.detail) <= 104 and r.detail.count("|") <= 1 and all(len(x) <= 39 for x in r.detail.split("|")), r.detail
