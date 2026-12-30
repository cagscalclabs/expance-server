"""Where a station's modules sit, and building on it in the shipyard screen (yard.py, 1.38)."""
import pytest

from expance_server import panel as PN
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import stations as SN
from expance_server import yard as YD
from expance_server.protocol import PanelId, PanelKey
from expance_server.ships import PartId as Pt
from expance_server.ships import Section
from tests.test_stations import clock, dock_at, key, open_station, owned_station, pilot, row_of, world  # noqa: F401

FORE, AFT, PORT, STBD = Section.FORE, Section.AFT, Section.PORT, Section.STARBOARD


def rows(st):
    return [list(r) for r in YD.wire(st).slots]


def order(sim, pid, r, commit=True):
    return YD.design(sim, pid, P.WireDesign(int(SH.FrameId.STARBASE), tuple(map(tuple, r))), commit)


@pytest.fixture
def base(world, clock):
    pid, s, st = owned_station(world, clock, credits=1_000_000)
    st.steel, st.slots = 1000, 8
    for p in (Pt.LASER, Pt.SHIELD, Pt.SHIELD):
        st.add_module(p)
    SN.refit(world, st)
    return world, pid, s, st


def sections(st):
    return [(m[0], SN.SITES[k][0]) for m, k in zip(st.modules, st.places())]


def test_modules_stay_where_they_are_when_one_goes(base):
    sim, pid, s, st = base
    assert sections(st)[1:] == [(Pt.LASER, PORT), (Pt.SHIELD, STBD), (Pt.SHIELD, Section.DORSAL)]
    st.detach(1)
    assert sections(st)[1:] == [(Pt.SHIELD, STBD), (Pt.SHIELD, Section.DORSAL)]
    st.add_module(Pt.ARMOR)                                  # the first free place: port again
    assert sections(st)[-1] == (Pt.ARMOR, PORT)
    st.add_module(Pt.ARMOR, FORE)
    assert sections(st)[-1] == (Pt.ARMOR, FORE)
    again = SN.Station.from_json(st.to_json())
    assert again.places() == st.places() and again.design() == st.design()


def test_a_station_from_before_places_keeps_its_layout(base):
    sim, pid, s, st = base
    d = st.to_json()
    d["modules"] = [m[:2] for m in d["modules"]]
    old = SN.Station.from_json(d)
    assert old.places() == [0, 1, 2, 3] and all(len(m) == 4 for m in old.modules)
    d["modules"] = [[*m[:2], 0, bad] for m, bad in zip(d["modules"], (True, 99, 5, 5))]     # (a damaged file)
    old = SN.Station.from_json(d)
    assert len(set(old.places())) == 4 and old.places()[2] == 5


def test_a_section_takes_no_more_than_it_has_room_for(base):
    sim, pid, s, st = base
    for _ in range(2):
        st.add_module(Pt.ARMOR, FORE)
    with pytest.raises(SN.StationError, match="No room"):
        st.add_module(Pt.ARMOR, FORE)
    assert len(st.modules) == 6


def test_moving_is_free_and_keeps_levels_alloy_and_orders(base):
    sim, pid, s, st = base
    st.modules[1][1], st.modules[1][2] = {SH.StatId.DAMAGE: 3} if hasattr(SH, "StatId") else {}, SH.Alloy.TITANIUM
    levels = dict(st.modules[1][1])
    r = rows(st)
    r[PORT][0], r[AFT][2] = 0, int(Pt.LASER)
    cr, steel = st.credits, st.steel
    a = order(sim, pid, r, commit=False)
    assert a.ok and a.charge == 0 and st.places()[1] == 1    # only asked
    a = order(sim, pid, r)
    assert a.ok and (st.credits, st.steel) == (cr, steel)
    assert sections(st)[1] == (Pt.LASER, AFT) and st.modules[1][1] == levels and st.module_alloy(1) == SH.Alloy.TITANIUM
    o = sim.ships[st.ship]
    assert o.hull.module_at(AFT, 2).part == Pt.LASER and o.hull.module_at(PORT, 0) is None
    assert order(sim, pid, rows(st)).text == "Nothing to change."


def test_what_is_added_and_taken_off_is_paid_from_the_pool(base):
    sim, pid, s, st = base
    r = rows(st)
    r[FORE][1], r[PORT][0] = int(Pt.TORPEDO_TUBE), int(Pt.ARMOR)            # a swap in port
    cr, steel = st.credits, st.steel
    want = [SN.module_price(p) for p in (Pt.TORPEDO_TUBE, Pt.ARMOR)]
    net = sum(c for c, _ in want) - int(SH.PARTS[Pt.LASER].cost * SN.DETACH_REFUND)
    a = order(sim, pid, r, commit=False)
    assert a.ok and a.charge == net and a.credits == cr == st.credits and "5/8 slots" in a.text
    a = order(sim, pid, r)
    assert a.ok and st.credits == cr - net == a.credits and st.steel == steel - sum(n for _, n in want)
    assert sorted(sections(st)[1:]) == sorted([(Pt.SHIELD, STBD), (Pt.SHIELD, Section.DORSAL), (Pt.TORPEDO_TUBE, FORE),
                                               (Pt.ARMOR, PORT)])


def test_shields_are_counted_by_the_sides_they_cover(base):
    sim, pid, s, st = base
    r = rows(st)
    r[Section.VENTRAL][0] = int(Pt.LASER)
    assert "2 sides" in order(sim, pid, r, commit=False).text
    r[Section.DORSAL][0], r[STBD][1] = 0, int(Pt.SHIELD)
    assert "1 side." in order(sim, pid, r, commit=False).text


def test_what_is_refused(base):
    sim, pid, s, st = base
    was = st.to_json()

    def no(change, text):
        r = rows(st)
        change(r)
        a = order(sim, pid, r)
        assert not a.ok and text in a.text and len(a.text) <= 60, a.text
        assert st.to_json() == was

    def put(sec, i, p):
        return lambda r: r[sec].__setitem__(i, int(p))
    no(put(FORE, 0, 0), "bridge")
    no(put(AFT, 0, 0), "generator")
    no(put(FORE, 1, Pt.CLOAK if hasattr(Pt, "CLOAK") else 250), "")
    no(put(FORE, 1, Pt.FABRICATOR), "cannot build")
    no(lambda r: r.pop(), "no station")

    def fill(r):
        for row in r:
            row[:] = [p or int(Pt.ARMOR) for p in row]
    no(fill, "8 slots")
    st.credits = was["credits"] = 10
    no(put(FORE, 1, Pt.LASER), "pool needs")


def test_a_member_adds_and_moves_but_takes_nothing_off(base):
    sim, pid, s, st = base
    bob, sb = pilot(sim, "Bob")
    r = rows(st)
    assert not order(sim, bob, r).ok                         # not docked there
    st.members = ["Bob"]
    dock_at(sim, bob, sb, st)
    r[FORE][1], r[PORT][0] = int(Pt.LASER), 0                # moved
    r[FORE][2] = int(Pt.ARMOR)                               # added
    assert order(sim, bob, r).ok
    r[FORE][1] = 0
    a = order(sim, bob, r)
    assert not a.ok and "owner" in a.text


def test_the_tab_lists_the_sections_and_adds_to_the_one_chosen(base):
    sim, pid, s, st = base
    open_station(sim, pid, 3)
    names = [r.cells for r in PN._rows(sim, pid)]
    assert "Aft||1 of 3" in names and "Fore||0 of 2" in names
    at = next(i for i, r in enumerate(PN._rows(sim, pid)) if r.act == ("page", "add", int(PORT)))
    p = key(sim, pid, PanelId.STATION, PanelKey.ENTER, at, 3)
    assert p.title == "Add to port"
    key(sim, pid, PanelId.STATION, PanelKey.ENTER, row_of(sim, pid, "Armor"), 3)
    assert sections(st)[-1] == (Pt.ARMOR, PORT) and len(st.modules) == 5


def test_the_shipyard_gets_the_stations_catalog_and_then_the_ships_back():
    from tests.test_session import Client
    from tests.test_session import run as serve
    from tests.test_stations import found, out_in_space

    async def main(server, port):
        c = await Client.connect(port)
        await c.play("Kai")
        sim = server.sim
        pid = next(i for i, p in sim.players.items() if p.name == "Kai")
        s = sim.ships[pid]
        sim.players[pid].credits = 200_000
        out_in_space(sim, s)
        st = found(sim, pid, s)
        st.built, st.done_at, st.credits, st.steel = SN.STATION_STEEL, 1.0, 100_000, 100
        SN.tick(sim)
        s.pos, s.sx, s.sy = sim.ships[st.ship].pos, st.sx, st.sy
        dock_at(sim, pid, s, st)
        mine = s.design

        async def press(k, row=0, tab=0):
            c.send(P.UiAck(P.UiClass.DOCK, P.UiSub.STATION, tab, row, k, ""))
            return await c.until(lambda m: isinstance(m, P.Ui))
        await press(PanelKey.OPEN)
        await press(PanelKey.TAB, tab=len(PN._tabs(sim, s)) - 1)
        ui, seen = await press(PanelKey.ENTER, 0)
        assert ui.flags & P.UI_F_REFIT
        (t,) = [m for m in seen if isinstance(m, P.Templates)]
        (f,) = [m for m in seen if isinstance(m, P.Frames)]
        parts = [p for m in seen if isinstance(m, P.Parts) for p in m.parts]
        assert t.current == YD.wire(st) == t.templates[0].design and [x.id for x in f.frames] == [SH.FrameId.STARBASE]
        assert len(parts) <= 40 and {p.id for p in parts if not p.sections} == {Pt.BRIDGE}     # client MAX_PARTS
        r = rows(st)
        r[FORE][1] = int(Pt.LASER)
        for mode in (0, 1):
            c.send(P.SystemsOp(0, 0, 0, 0))                  # (polled in there: it stays,
            c.send(P.Input(1, 0, 0))                         # and what was still on its way is no matter)
            c.send(P.DesignMsg(mode, P.WireDesign(int(SH.FrameId.STARBASE), tuple(map(tuple, r)))))
            res, seen = await c.until(lambda m: isinstance(m, P.DesignResult))
            assert res.ok and res.mode == mode and res.credits == st.credits and res.charge > 0
            assert not any(isinstance(m, P.Templates) for m in seen)
        assert sim.ships[st.ship].hull.module_at(FORE, 1).part == Pt.LASER and s.design == mine
        ui, seen = await press(PanelKey.OPEN, tab=3)
        (t,) = [m for m in seen if isinstance(m, P.Templates)]
        assert t.current.frame == mine.frame and any(p.id == Pt.ION_DRIVE for m in seen if isinstance(m, P.Parts) for p in m.parts)
        assert ui.note.startswith("Rebuilt") and "build" in ui.title
        ui, seen = await press(PanelKey.OPEN, tab=3)
        assert not ui.note and not any(isinstance(m, P.Templates) for m in seen)
        await press(PanelKey.ENTER, 0)                       # and out of the dock from in there: the ship's again
        s.docked, s.berth = None, 0
        t, _ = await c.until(lambda m: isinstance(m, P.Templates))
        assert t.current.frame == mine.frame
        c.close()
    serve(main)
