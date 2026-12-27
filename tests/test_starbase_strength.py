"""What a pilot's starbase makes of its modules: weapons, shields and armor
worth more than aboard a ship, and the advanced modules."""
import pytest

from expance_server import panel as PN
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import stations as SN
from expance_server import vec as V
from expance_server.protocol import PanelId, PanelKey
from expance_server.ships import PartId as Pt
from expance_server.tech import StatId
from tests.test_stations import (Clock, dock_at, key, open_station, out_in_space, owned_station, pilot,  # noqa: F401
                                 clock, row_of, world)


def refitted(world, st, *modules):
    st.slots = SN.STATION_MAX_SLOTS
    st.modules = [st.modules[0], *([p, dict(lv)] for p, lv in modules)]
    SN.refit(world, st)
    return world.ships[st.ship]


def run(world, seconds):
    for _ in range(round(seconds * S.CK.TICK_RATE)):
        world.step()


def test_shields_and_plates_are_worth_half_as_much_again(world, clock):
    pid, s, st = owned_station(world, clock)
    o = refitted(world, st, (Pt.SHIELD, {}), (Pt.ARMOR, {}))
    t = SH.PARTS[Pt.SHIELD].tech
    assert world.shield_max(o) == pytest.approx(1.5 * t.pool)
    base = o.hull.frame.base_armor
    assert max(x.max_armor for x in o.hull.sections) == pytest.approx(base + 1.5 * SH.PARTS[Pt.ARMOR].tech.points)
    assert min(x.max_armor for x in o.hull.sections) == base
    assert o.might == 1.5
    o.shield, o.shield_cd = 0.0, 0
    run(world, 2)
    assert o.shield == pytest.approx(min(1.5 * t.pool, 2 * 1.5 * t.recharge), rel=0.15)
    run(world, 60)
    assert o.shield == pytest.approx(1.5 * t.pool)
    assert max(k for k in world._shield_sections(o) if k != 255) == 100
    # a ship's are as ever
    assert s.ward == 1.0
    # and it all comes back the same after a restart, damage and all
    o.hull.sections[0].armor = o.hull.sections[0].max_armor / 2
    st.hull = SN.hull_state(o.hull)
    armor = [x.max_armor for x in o.hull.sections]
    again = SN.spawn(world, st)
    assert [x.max_armor for x in again.hull.sections] == armor
    assert again.hull.sections[0].armor == pytest.approx(armor[0] / 2, rel=0.01)


def test_the_time_shifters_bases_are_no_stronger(world, clock):
    pid, s, st = owned_station(world, clock)
    st.faction = "x"
    o = SN.spawn(world, st)
    assert o.ward == 1.0


def test_the_advanced_modules_fit_a_starbase(world, clock):
    pid, s, st = owned_station(world, clock, credits=500_000)
    st.steel, st.slots = 5000, SN.STATION_MAX_SLOTS
    me = world.players[pid]
    tab = len(PN._tabs(world, s)) - 1
    names = lambda who: [r.cells.split("|")[0] for r in PN._rows(world, who) if r.act[:1] == ("fit",)]
    open_station(world, pid, tab)
    key(world, pid, PanelId.STATION, PanelKey.ENTER, row_of(world, pid, "Add a module"), tab)
    assert "Advanced shields" not in names(pid)
    me.unlocked = me.unlocked | {Pt.ADVANCED_SHIELDS}
    assert "Advanced shields" in names(pid) and "Advanced emitter" not in names(pid)
    # a member without it is not offered it, but can upgrade the one there is
    st.members = ["Bob"]
    bob, sb = pilot(world, "Bob")
    out_in_space(world, sb)
    dock_at(world, bob, sb, st)
    world.step()
    tab_b = len(PN._tabs(world, sb)) - 1
    open_station(world, bob, tab_b)
    key(world, bob, PanelId.STATION, PanelKey.ENTER, row_of(world, bob, "Add a module"), tab_b)
    assert "Advanced shields" not in names(bob)
    i = row_of(world, pid, "Advanced shields")
    assert key(world, pid, PanelId.STATION, PanelKey.ENTER, i, tab).note.startswith("Fitted")
    key(world, bob, PanelId.STATION, PanelKey.STAT, 0, tab_b)
    key(world, bob, PanelId.STATION, PanelKey.STAT, row_of(world, bob, "Advanced shields"), tab_b)
    i = row_of(world, bob, "Boost")
    for _ in range(2):
        key(world, bob, PanelId.STATION, PanelKey.ADD, i, tab_b)
    assert st.modules[-1][1] == {StatId.GAIN: 2}
    assert key(world, bob, PanelId.STATION, PanelKey.ADD, i, tab_b).note.startswith("!")     # at the top
    for part in (Pt.ADVANCED_SHIELDS, Pt.ADVANCED_EMITTER):                                # every line fits
        for line in PN.PARTS[part].blurb.split("|"):
            assert len(line) <= 38


def test_they_give_a_starbase_free_levels_while_they_work(world, clock):
    pid, s, st = owned_station(world, clock)
    top = {StatId.POOL: 14, StatId.RECHARGE: 14}
    plain = world.shield_max(refitted(world, st, (Pt.SHIELD, top)))
    o = refitted(world, st, (Pt.SHIELD, top), (Pt.ADVANCED_SHIELDS, {StatId.GAIN: 2}),
                 (Pt.LASER, {StatId.DAMAGE: 14}), (Pt.ADVANCED_EMITTER, {StatId.GAIN: 2}))
    assert world.shield_max(o) == pytest.approx(1.5 * SH.PARTS[Pt.SHIELD].tech.upgraded({StatId.POOL: 17}).pool)
    assert world.shield_max(o) / plain == pytest.approx(1.145, abs=0.01)
    laser = next(w for w in o.weapons if w.part == Pt.LASER)
    best = laser.tech.damage
    assert best == pytest.approx(SH.PARTS[Pt.LASER].tech.upgraded({StatId.DAMAGE: 17}).damage)
    for m in o.hull.modules:
        if m.part in SH.PERSONAL:
            m.hp = 0.0
    world.step()
    assert world.shield_max(o) == pytest.approx(plain)
    assert next(w for w in o.weapons if w.part == Pt.LASER).tech.damage < best
    # saved with it
    again = SN.Station.from_json(st.to_json())
    assert again.modules[2][:2] == [Pt.ADVANCED_SHIELDS, {StatId.GAIN: 2}]


# ---- Advanced starbases

def refit_tab(world, pid, s):
    tab = next(i for i, (k, _) in enumerate(PN._tabs(world, s)) if k == "refit")
    open_station(world, pid, tab)
    return tab


def test_advanced_starbases_are_bought_once_ring_4_is_reached(tmp_path):
    clk, path = Clock(), tmp_path / "stations.json"
    world = S.Sim(S.Galaxy(7470), stations=SN.StationBook(path, clk))
    pid, s, st = owned_station(world, clk, credits=900_000)
    st.steel = 9000
    me, o = world.players[pid], refitted(world, st, (Pt.SHIELD, {}), (Pt.ARMOR, {}), (Pt.LASER, {}))
    pool, base = SH.PARTS[Pt.SHIELD].tech.pool, o.hull.frame.base_armor
    tab = refit_tab(world, pid, s)
    i = row_of(world, pid, "Advanced starbases")
    me.credits, me.reach = 250_000, 3
    p = key(world, pid, PanelId.STATION, PanelKey.ENTER, i, tab)
    assert p.note == "!Dock in ring 4 once to buy it." and me.credits == 250_000
    me.credits, me.reach = 99_999, 4
    assert key(world, pid, PanelId.STATION, PanelKey.ENTER, i, tab).note.startswith("!You need 1 more")
    me.credits = 250_000
    o.hull.sections[1].structure *= 0.5                       # (damage stays)
    p = key(world, pid, PanelId.STATION, PanelKey.SELECT, i, tab)
    assert all(len(x) <= 38 for x in p.detail.split("|"))
    p = key(world, pid, PanelId.STATION, PanelKey.ENTER, i, tab)
    assert "x1.75" in p.note and "14 slots" in p.note and len(p.note) <= 40
    assert me.credits == 150_000
    assert o.might == o.ward == 1.75 and world.shield_max(o) == pytest.approx(1.75 * pool)
    assert max(x.max_armor for x in o.hull.sections) == pytest.approx(base + 1.75 * 20)
    assert o.hull.sections[1].structure == pytest.approx(0.5 * o.hull.sections[1].max_structure, rel=0.05)
    assert "learned" in next(r.cells for r in PN._rows(world, pid) if r.cells.startswith("Advanced starbases"))
    assert SN.buy_advanced(world, pid).startswith("!") and me.credits == 150_000
    # two more slots, bought and filled like the others, each with a place on the frame
    tab = len(PN._tabs(world, s)) - 1
    open_station(world, pid, tab)
    for n in (13, 14):
        key(world, pid, PanelId.STATION, PanelKey.ENTER, row_of(world, pid, "Open a slot"), tab)
        assert st.slots == n
    assert not any(r.cells.startswith("Open a slot") for r in PN._rows(world, pid))
    while len(st.modules) < 14:
        st.add_module(Pt.LASER)
    SN.refit(world, st)
    assert len(o.hull.modules) == 14                          # (control hub and all but the plate, which has no hp)
    st.modules = [m for m in st.modules if m[0] != Pt.ARMOR]
    st.add_module(Pt.LASER)
    SN.refit(world, st)
    assert len(o.hull.modules) == 15                          # (none left without a place)
    with pytest.raises(SN.StationError):
        st.buy_slot(world.book.most_slots(st))
    # kept, and with a new callsign
    SN.save_hulls(world)
    world.book.save()
    again = SN.StationBook(path, clk)
    (st2,) = again.stations.values()
    assert again.is_advanced(st2) and st2.slots == 14 and len(st2.modules) == 14
    again.rename("Ann", "Zoe")
    assert again.is_advanced(st2) and again.advanced == {"zoe"}


def test_only_its_owners_stations_are_advanced(world, clock):
    pid, s, st = owned_station(world, clock)
    world.book.advanced = {"bob"}
    st.members = ["Bob"]
    SN.refit(world, st)
    o = world.ships[st.ship]
    assert o.might == o.ward == 1.5 and world.book.most_slots(st) == 12
    st.slots = 12
    with pytest.raises(SN.StationError):
        st.buy_slot(world.book.most_slots(st))
    st.faction, st.owner = "x", "Bob"
    assert not world.book.is_advanced(st)
    assert len(SN.SITES) == SN.STATION_MAX_SLOTS + SN.ADVANCED_SLOTS


def test_a_starbases_torpedo_tube_launches_all_it_holds(world, clock):
    from expance_server.ships import ItemId
    from expance_server.tech import upgrade_cost
    from tests.test_stations import armed
    st, o, s, t = armed(world, clock, Pt.TORPEDO_TUBE, stock={int(ItemId.TORPEDO): 20})
    k = next(i for i, m in enumerate(st.modules) if m[0] == Pt.TORPEDO_TUBE)
    st.credits, me = 10 ** 6, world.players[s.id]
    st.upgrade(k, StatId.MAGAZINE, me)
    with pytest.raises(SN.StationError):
        st.upgrade(k, StatId.MAGAZINE, me)
    SN.refit(world, st)
    w = o.weapons[0]
    w.mag, shots = 0, []
    real = world._fire
    world._fire = lambda ship, x, **kw: (real(ship, x, **kw) and (ship is not o or shots.append(world.ticks) or True))
    for _ in range(S.CK.ticks(50)):
        st.foes[t.id] = world.ticks
        t.hull.keel = t.hull.max_keel
        t.pos = V.add(o.pos, (0.0, 3000.0, 0.0))
        world.step()
    gaps = [b - a for a, b in zip(shots, shots[1:])]
    assert len(shots) >= 4 and all(g <= S.CK.ticks(0.5) for g in gaps[::2])   # in pairs ...
    assert all(g >= S.CK.ticks(15) for g in gaps[1::2])                       # ... 20 s of loading apart
    # one from before the limit: down to what Combat II allows, the rest back into the pool
    st.modules[k][1][StatId.MAGAZINE] = 10
    had = st.credits
    again = SN.Station.from_json(__import__("json").loads(__import__("json").dumps(st.to_json())))
    assert again.modules[k][1][StatId.MAGAZINE] == 3
    assert again.credits == had + sum(upgrade_cost(SH.PARTS[Pt.TORPEDO_TUBE].cost, n) for n in range(4, 11))
