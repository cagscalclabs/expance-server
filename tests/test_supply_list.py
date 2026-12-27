"""A starbase's supply list (what the daily run buys and sells) and what members pay."""
from expance_server import panel as PN
from expance_server import ships as SH
from expance_server import stations as SN
from expance_server.clock import TICK_RATE
from expance_server.protocol import PanelId, PanelKey
from expance_server.ships import ItemId as I
from tests.test_stations import (clock, dock_at, key, open_station, out_in_space, owned_station,  # noqa: F401
                           pilot, row_of, world)

DAY = SN.SUPPLY_DAY_S


def base(**kw):
    return SN.Station(1, "Base", "Ann", 0, 0, (0.0, 0.0, 0.0), members=["Bob", "Cy"], **kw)


def test_a_run_buys_only_what_is_on_the_list_and_up_to_its_number():
    st = base(credits=100_000, budget=50_000)
    st.stock = {I.DART: 52, I.TORPEDO: 3}
    st.orders = {I.DART: (SN.BUY, 40), I.TORPEDO: (SN.BUY, 10), I.HEAVY_TORPEDO: (SN.HOLD, 0),
                 I.SALVO_ROCKET: (SN.HOLD, 0), I.ROCKET: (SN.BUY, 25)}
    bought, cost = st.restock(1_000_000, 0.0)
    assert bought == {I.TORPEDO: 7, I.ROCKET: 25}
    assert cost == 7 * 400 + 25 * 50 == 100_000 - st.credits
    assert st.stock == {I.DART: 52, I.TORPEDO: 10, I.ROCKET: 25}
    assert st.restock(1_000_000, 0.0) == ({}, 0)


def test_selling_never_pays_more_than_the_goods_cost():
    for deals in range(SN.SUPPLY_DEALS + 1):
        st = base(credits=100_000, budget=50_000)
        _, cost = st.restock(1_000_000, 0.0, deals)
        st.orders = {i: (SN.SELL, 0) for i in SN.SUPPLY_ITEMS}
        n, cr = st.sell_off()
        assert n and not st.stock and 0.89 * cost < cr <= 0.9 * cost
        assert st.credits == 100_000 - cost + cr
    # put in or made there: counts as half its price, and averages in with what was bought
    st = base()
    st.put(I.TORPEDO, 10)
    assert st.cost_of(I.TORPEDO) == 200
    st.put(I.TORPEDO, 10, 400)
    assert st.cost_of(I.TORPEDO) == 300


def test_what_members_pay():
    st = base()
    P = 400                                           # a torpedo's list price
    price = lambda who: st.price_for(who, I.TORPEDO)
    st.put(I.TORPEDO, 10, P * 0.55)
    assert price("Ann") == 0 and price("Bob") == 242  # cost + 10 %
    st.give(credits=5000, by="Ann")
    st.give(steel=200, by="Bob")                      # (25 cr a plate: 5,000)
    assert st.share("BOB") == 0.5 and price("bob") == 209
    assert price("Cy") == 242
    # no more than 90 % of the Waypoint price, unless it cost the station more: who gave
    # nothing pays at least that; nor below what Waypoints pay
    st.paid[I.TORPEDO] = P * 0.85
    assert price("Cy") == 360
    st.paid[I.TORPEDO] = P
    assert price("Cy") == 400 and price("Bob") == 360
    st.gave = {"ann": 90, "bob": 10}                  # (a small gift, a little off)
    assert price("Bob") == 388
    st.paid[I.TORPEDO] = 0
    assert price("Bob") == 200
    for it in SH.ITEMS.values():
        for paid in (0.0, it.price * 0.55, it.price):
            for gave in ({}, {"bob": 1}):
                st.paid[it.id], st.gave = paid, gave
                p = st.price_for("Bob", it.id)
                assert p >= max(1, it.price * SH.SELL_RATE)
                assert gave or p >= paid
                assert it.price < 3 or p <= max(it.price * 0.9, paid)


def test_the_owner_sets_the_list_and_the_run_follows_it(world, clock):
    pid, s, st = owned_station(world, clock, credits=1000)
    st.stock = {I.DART: 52, I.TITANIUM: 4}
    open_station(world, pid, 2)
    key(world, pid, PanelId.STATION, PanelKey.ENTER, row_of(world, pid, "Supply orders"), 2)
    press = lambda k, text: key(world, pid, PanelId.STATION, k, row_of(world, pid, text))
    press(PanelKey.ADD, "Buy: Torpedo")
    press(PanelKey.ADD, "Buy: Homing rocket")
    assert st.order(I.TORPEDO) == (SN.BUY, 1) and st.order(I.ROCKET) == (SN.BUY, 5)
    press(PanelKey.ENTER, "Buy: Dart")
    p = press(PanelKey.ENTER, "Hold: Dart")
    assert p.note == "Dart: sell." and st.order(I.DART)[0] == SN.SELL
    assert press(PanelKey.ADD, "Sell: Dart").note.startswith("!")
    press(PanelKey.ENTER, "Hold: Titanium")           # not a round: sold, but never bought
    for _ in range(TICK_RATE * 2):
        world.step()
    assert st.stock[I.DART] == 52                     # not until the next run, a day on
    clock.t += DAY + 1
    for _ in range(TICK_RATE * 2):
        world.step()
    assert not st.stock and st.credits == 1000 + int(52 * 7.5 * 0.9) + int(4 * 75 * 0.9)
    press(PanelKey.ENTER, "Sell: Titanium")
    assert st.order(I.TITANIUM)[0] == SN.HOLD


def test_members_see_their_share_and_not_the_list(world, clock):
    pid, s, st = owned_station(world, clock)
    st.members = ["Bob"]
    st.stock = {I.TORPEDO: 6}
    bob, sb = pilot(world, "Bob")
    out_in_space(world, sb)
    dock_at(world, bob, sb, st)
    world.step()
    tab = len(PN._tabs(world, sb)) - 1                # Station
    open_station(world, bob, tab)
    i = row_of(world, bob, "Give credits")
    key(world, bob, PanelId.STATION, PanelKey.ADD, i, tab)
    key(world, bob, PanelId.STATION, PanelKey.ENTER, i, tab)
    assert st.gave == {"bob": PN.GIVE_STEP}
    rows = [r.cells for r in PN._rows(world, bob)]
    key(world, bob, PanelId.STATION, PanelKey.ENTER, row_of(world, bob, "Supply orders"), tab)
    rows += [r.cells for r in PN._rows(world, bob)]
    assert "Your pool share|100%" in rows and not any(r.startswith("Supply list") for r in rows)


def test_it_is_all_kept_and_bad_entries_are_dropped():
    st = base(credits=5)
    st.put(I.DART, 40, 8.25)
    st.orders = {I.DART: (SN.BUY, 40), I.TITANIUM: (SN.SELL, 0)}
    st.gave = {"bob": 700}
    d = st.to_json()
    again = SN.Station.from_json(d)
    assert (again.stock, again.paid, again.orders, again.gave) == (st.stock, st.paid, st.orders, st.gave)
    d |= {"paid": {"3": 1e9, "x": 1}, "gave": {"bob": -4, "cy": "9"},
          "orders": {"3": [7, 0], "2": [1], str(int(I.TITANIUM)): [SN.BUY, 5], "9999": [1, 1]}}
    again = SN.Station.from_json(d)
    assert (again.paid, again.orders, again.gave) == ({}, {}, {})
    for k in ("paid", "orders", "gave"):              # a file from before
        d.pop(k)
    assert SN.Station.from_json(d).order(I.DART) == (SN.BUY, 0)


def test_a_new_callsign_keeps_what_it_gave(tmp_path, clock):
    book = SN.StationBook(tmp_path / "stations.json", clock)
    st = book.stations[1] = base()
    st.gave = {"bob": 700, "zed": 50}
    book.rename("Bob", "Zed")
    assert st.gave == {"zed": 700} and "Zed" in st.members
