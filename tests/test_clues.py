"""Intel (clues.py): missions that pay in it, what may be drawn, and the PDA page."""
import random
from collections import Counter

import pytest

from expance_server import clues as CU
from expance_server import errands as ER
from expance_server import protocol as P
from expance_server import sim as S
from expance_server import stations as SN
from expance_server.galaxy import HOME, MAGNETAR, SINGULAR, VOID, Galaxy, magnetar_sector, ring_cells, void_sector
from expance_server.protocol import PanelId, PanelKey
from expance_server.store import DesignStore

from tests.test_errands import DAY, body, go, make, row, world
from tests.test_sim import texts


def key(sim, pid, k, row=0, panel=PanelId.PDA):
    return sim.panel_op(pid, P.PanelOp(panel, 3, row, k, ""))


def offer(sim, s, intel=True, planet="Mars"):
    """The first job of a planet, paying in intel or not, with the ship in orbit there."""
    i = body(sim, planet)
    go(sim, s, i)
    e = sim.errands.offers(*HOME, i)[0]
    e.intel, e.kind, e.item = intel, "survey", 0
    return e


def big(rings=9, final=5):
    return S.Sim(Galaxy(7470, "alpha", rings=rings, final=final), seed=2, stations=SN.StationBook(None))


def test_every_clue_fits_the_screen():
    sim = big()
    seen = Counter()
    for at in [HOME, *(c for r in range(1, 11) for c in ring_cells(r))]:
        for slot, text in CU.about(sim, sim.galaxy.sector(*at)).items():
            n = CU.number(*at, slot)
            assert CU.place_of(n) == (*at, slot) and CU.clean([n]) == [n]
            lines = CU.read(sim, n).split("|")
            assert " ".join(lines) == text and len("|".join(lines)) <= 104, text      # (nothing cut off)
            assert text.isascii() and all(len(x) <= CU.WIDTH for x in lines)
            cells = CU.title(sim, n)
            assert len("|".join(cells)) <= P.PANEL_CELL and len(cells[0]) <= 11 and len(cells[1]) <= 13
            seen[sim.galaxy.sector(*at).env] += 1
    assert {VOID, MAGNETAR, SINGULAR, "relic", ""} <= set(seen) and "shifted" not in seen
    for n in range(1, len(CU.SHIFTER_CLUES) + 1):
        lines = CU.read(sim, n).split("|")
        assert " ".join(lines) == CU.SHIFTER_CLUES[n - 1][1] and len("|".join(lines)) <= 104
        assert CU.place_of(n) is None and len("|".join(CU.title(sim, n))) <= P.PANEL_CELL
    for n in CU.alloy_ids():
        lines = CU.read(sim, n).split("|")
        text = CU.ALLOY_CLUES[n - CU.ALLOY_FIRST][1]
        assert " ".join(lines) == text and len("|".join(lines)) <= 104, text
        assert text.isascii() and all(len(x) <= CU.WIDTH for x in lines)
        cells = CU.title(sim, n)
        assert CU.place_of(n) is None and CU.clean([n]) == [n]
        assert len("|".join(cells)) <= P.PANEL_CELL and len(cells[0]) <= 11 and len(cells[1]) <= 13


def test_what_is_drawn():
    sim = big(rings=3, final=None)
    st = S.PlayerState("ann")
    at, got = magnetar_sector(7470, 2), Counter()
    for _ in range(4000):
        c = CU.draw(sim, st, *at)
        where = CU.place_of(c)
        got["alloys" if CU.is_alloy(c) else "shifters" if where is None
            else "here" if where[:2] == at else "elsewhere"] += 1
    for tier, share in CU.ODDS.items():
        assert got[tier] / 4000 == pytest.approx(share, abs=0.03)


def test_no_clue_comes_twice_and_then_there_are_none():
    sim = big(rings=1, final=None)
    st = S.PlayerState("ann")
    while CU.any_left(sim, st, *HOME):
        n = CU.draw(sim, st, *HOME)
        assert n is not None and n not in st.clues
        st.clues.append(n)
    left = {c for at in [HOME, *ring_cells(1)] for c in CU._of(sim, *at)}
    assert left <= set(st.clues)
    plain = [at for at in ring_cells(1) if not sim.galaxy.sector(*at).env]
    for at in plain:
        assert CU.number(*at, CU.SECTOR) not in CU._of_here(sim, *at)     # (who is there can see it)
        info = sim.galaxy.sector(*at)
        assert bool(CU._of(sim, *at)) == bool(info.stations() or info.count(P.BodyKind.PLANET))
    assert len(CU._of(sim, *void_sector(7470, 1))) == 6


def test_a_world_that_is_all_open_is_not_searched_whole():
    sim = S.Sim(Galaxy(5), seed=1)
    st = S.PlayerState("ann")
    assert CU.any_left(sim, st, 10, 10)
    for _ in range(50):
        st.clues.append(CU.draw(sim, st, 10, 10))
    assert len(sim.galaxy.sectors) <= 40


def test_few_offers_pay_in_it_and_the_same_for_all():
    sim, pid, s = world()
    got = []
    for d in range(60):
        got += [e.intel for i in ER.givers(sim.galaxy.sector(*HOME)) for e in sim.errands.offers(*HOME, i)]
        sim.clock_.t += DAY
    assert 0.05 < sum(got) / len(got) < 0.11


def test_a_mission_that_pays_in_intel():
    sim, pid, s = world()
    st = sim.players[pid]
    e = offer(sim, s)
    p = key(sim, pid, PanelKey.OPEN, panel=PanelId.MISSIONS)
    assert p.rows[row(p, "Mars has today") - p.first + 1].cells.endswith("|Intel")
    assert sim.errands.take(pid, e) == "Taken: survey, Intel."
    assert st.errand.intel and st.clue_day == sim.errands.today()
    assert ER.Errand.from_json(st.errand.to_json(), sim).intel
    assert sim.errands.reward(st, st.errand) == "Intel"
    sim.drain(pid)
    had = st.credits
    sim.errands.finish(pid)
    assert st.credits == had and len(st.clues) == 1 and st.record_dirty and st.errand is None
    said = [m.text for m in sim.drain(pid) if isinstance(m, P.Msg)]
    assert any("COMPLETE. Intel: " in t and len(t) <= 96 for t in said)


def test_one_a_day():
    sim, pid, s = world()
    st = sim.players[pid]
    e = offer(sim, s)
    sim.errands.take(pid, e)
    sim.errands.finish(pid)
    e = offer(sim, s, planet="Venus")
    assert sim.errands.reward(st, e) == f"{e.pay:,} cr"        # (for them; not for the next pilot)
    assert sim.errands.in_intel(S.PlayerState("bob"), e)
    had = st.credits
    sim.errands.take(pid, e)
    sim.errands.finish(pid)
    assert st.credits == had + e.pay and len(st.clues) == 1
    sim.clock_.t += DAY
    e = offer(sim, s)
    assert sim.errands.reward(st, e) == "Intel"
    sim.errands.take(pid, e)
    sim.errands.give_up(pid)                                   # (given up: that was today's)
    assert not sim.errands.in_intel(st, offer(sim, s, planet="Venus"))


def test_whoever_knows_it_all_is_paid():
    sim, pid, s = world()
    st = sim.players[pid]
    st.clues = [c for c in CU._of(sim, *HOME)]
    e = offer(sim, s)
    assert sim.errands.reward(st, e) == f"{e.pay:,} cr"
    st.clues = st.clues[1:]
    sim.errands.take(pid, e)
    st.clues = [*CU._of(sim, *HOME), *range(1, len(CU.SHIFTER_CLUES) + 1), *CU.alloy_ids()]
    had = st.credits
    sim.errands.finish(pid)                                    # (none left after all: credits)
    assert st.credits == had + e.pay


def test_the_pda():
    sim, pid, s = world()
    st = sim.players[pid]
    p = key(sim, pid, PanelKey.OPEN)
    assert list(p.tabs) == ["Sector", "Tactical", "Missions", "PDA"] and p.tab == 3 and p.title == "PDA"
    assert (p.class_, p.sub) == (P.UiClass.CARGO, P.UiSub.PDA) and p.rows[0].cells == "Nothing yet."
    st.clues = [CU.number(*HOME, CU.BOSS), 2, *(CU.number(*HOME, k) for k in (0, 1, 2, 4, 5, 6, 7)),
                *range(3, 9)]
    p = key(sim, pid, PanelKey.OPEN)
    assert p.corner == "15 clues" and p.total == 15 and p.sel == 0
    assert p.detail == CU.read(sim, 8)                         # the newest
    for i in range(1, 15):
        p = key(sim, pid, PanelKey.SELECT, i)
        assert p.sel == i and p.detail == CU.read(sim, st.clues[14 - i])
        assert P.decode_frame(P.encode(p)) == p
    assert p.rows[-1].cells == f"Boss|Home|{HOME[0]},{HOME[1]}" and "Champion" in p.detail
    assert all(len(x) <= 39 for x in p.keys.split("|")) and len(p.info) <= 39
    for k in (PanelKey.ENTER, PanelKey.DEL, PanelKey.ADD, PanelKey.STAT, PanelKey.TAB):
        assert key(sim, pid, k, 3).title == "PDA" and len(st.clues) == 15
    # the wire as the calculator has it, and one page closed before the next is opened
    p = sim.panel_op(pid, P.UiAck(P.UiClass.CARGO, P.UiSub.PDA, 0, 0, PanelKey.OPEN))
    assert p.sub == P.UiSub.PDA
    assert sim.panel_op(pid, P.UiAck(P.UiClass.CARGO, P.UiSub.PDA, 0, 0, PanelKey.CLOSE)) is None
    assert sim.panel_op(pid, P.UiAck(P.UiClass.CARGO, P.UiSub.MISSIONS, 0, 0, PanelKey.OPEN)).tab == 2


def test_a_clue_shows_on_an_open_pda():
    sim, pid, s = world()
    sim.errands.take(pid, offer(sim, s))
    key(sim, pid, PanelKey.OPEN)
    sim.drain(pid)
    sim.errands.finish(pid)
    got = [m for m in sim.drain(pid) if isinstance(m, P.Ui)]
    assert len(got) == 1 and got[0].corner == "1 clue" and got[0].detail


def test_only_numbers_are_saved(tmp_path):
    store = DesignStore(str(tmp_path / "designs.json"))
    store.put("ann", clues=[3, CU.number(*HOME, 1)])
    assert store.clues("ann") == [3, CU.number(*HOME, 1)] and store.clues("bob") == []
    assert CU.clean([3, 3, "4", True, 0, 99, -1, 10 ** 9, 5, None]) == [3, 5] and CU.clean({"a": 1}) == []
    sim, pid, s = world()
    st = sim.players[pid]
    sim.errands.take(pid, offer(sim, s))
    again = sim.add_player("Again", errands=sim.errands_saved(pid), clues=[3])
    assert sim.players[again].clue_day == st.clue_day and sim.players[again].clues == [3]
    assert sim.players[again].errand.intel


def test_a_clue_about_a_sector_that_is_gone():
    sim, pid, s = world()
    n = CU.number(HOME[0] + 3, HOME[1], 0)
    assert CU.read(sim, n) == "This is out of date." and CU.title(sim, n)[1] == ""


def test_hull_plating_clues_cover_every_alloy_on_the_pda():
    from expance_server.ships import ALLOYS
    sim, pid, s = world()
    st = sim.players[pid]
    assert len(CU.ALLOY_CLUES) == len(ALLOYS)
    names = [t for t, _ in CU.ALLOY_CLUES]
    assert names == ["Steel", "Titanium", "Durasteel", "Electrum", "Neutronium", "Voidsteel"]
    st.clues = list(CU.alloy_ids())
    p = key(sim, pid, PanelKey.OPEN)
    assert p.corner == "6 clues" and p.total == 6
    assert p.rows[0].cells == "Voidsteel|Hull plating|-"
    assert "temporal" in p.detail.lower() and "homing" in p.detail.lower()
