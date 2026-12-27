"""Points: what a fight between pilots does to them (pvp.py), and what
they buy (advanced.py)."""
import pytest

from expance_server import advanced as AD
from expance_server import panel as PN
from expance_server import protocol as P
from expance_server import pvp as DU
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import tech as T
from expance_server.combat import Damage
from expance_server.galaxy import HOME, Galaxy
from expance_server.ships import ItemId, PartId as Pt
from expance_server.store import PilotStore

WARDEN = SH.TEMPLATES[1].design
SHOT = Damage(thermal=1.0)


@pytest.fixture
def sim():
    sim = S.Sim(Galaxy(11, "alpha"), seed=4)
    for v in [v for v in sim.ships.values() if not v.is_player]:
        del sim.ships[v.id]
    return sim


def pilot(sim, name, k=0):
    pid = sim.add_player(name, credits=1_000_000)
    s = sim.launch(pid, WARDEN)
    s.docked, s.pos = None, (5.0e10 + 2000.0 * k, 0.0, 0.0)      # far from the Waypoint
    sim.players[pid].points.update(diplomacy=3, combat=0)
    return pid


def hit(sim, a, t, lock=True):
    if lock:
        sim.ships[a].target = t
    sim.damage(sim.ships[t], (1.0, 0.0, 0.0), SHOT, a, "laser")


def points(sim, pid):
    p = sim.players[pid].points
    return p["diplomacy"], p["combat"]


# ---- fights between pilots

def test_an_unprovoked_attack_costs_one_diplomacy_and_the_winner_gets_combat(sim):
    a, b = pilot(sim, "ann"), pilot(sim, "bob", 1)
    for _ in range(5):
        hit(sim, a, b)
    assert points(sim, a) == (2, 0) and points(sim, b) == (3, 0)     # once a fight
    hit(sim, b, a)                                                   # fires back: no cost
    assert points(sim, b) == (3, 0)
    sim._destroy(sim.ships[a], b)
    assert points(sim, b) == (3, 1) and points(sim, a) == (2, 0)
    assert not sim.duels.live


def test_the_attacker_may_win_and_points_never_go_below_none(sim):
    a, b = pilot(sim, "ann"), pilot(sim, "bob", 1)
    sim.players[a].points["diplomacy"] = 0
    hit(sim, a, b)
    sim._destroy(sim.ships[b], a)
    assert points(sim, a) == (0, 1)


def test_helping_the_attacked_earns_diplomacy_and_joining_the_attacker_costs_it(sim):
    a, b, c, d = (pilot(sim, n, k) for k, n in enumerate(("ann", "bob", "cat", "dan")))
    hit(sim, a, b)
    hit(sim, c, a)
    assert points(sim, c) == (4, 0)
    hit(sim, d, b)
    assert points(sim, d) == (2, 0)
    hit(sim, a, c)                       # the fight is on: no further cost
    assert points(sim, a) == (2, 0)
    sim._destroy(sim.ships[a], c)
    assert len(sim.duels.live) == 1      # dan still flies on that side
    sim._destroy(sim.ships[d], c)
    assert points(sim, c) == (4, 2)      # one for each beaten
    assert points(sim, b) == (3, 0)      # never hurt them


def test_stray_shots_and_return_fire_are_not_attacks(sim):
    a, b = pilot(sim, "ann"), pilot(sim, "bob", 1)
    hit(sim, a, b, lock=False)
    assert points(sim, a) == (3, 0) and not sim.duels.live
    hit(sim, b, a)                       # who hit first is the aggressor
    assert points(sim, b) == (3, 0) and points(sim, a) == (2, 0)
    c, d = pilot(sim, "cat", 2), pilot(sim, "dan", 3)
    for _ in range(DU.STRAYS):
        assert points(sim, c) == (3, 0)
        hit(sim, c, d, lock=False)
    assert points(sim, c) == (2, 0)


def test_a_quiet_minute_is_a_draw_and_signing_off_in_the_thick_of_it_a_defeat(sim):
    a, b = pilot(sim, "ann"), pilot(sim, "bob", 1)
    hit(sim, a, b), hit(sim, b, a)
    sim.ticks += DU.QUIET_TICKS + 1
    sim._destroy(sim.ships[a], b)
    assert points(sim, b) == (3, 0)
    c, d = pilot(sim, "cat", 2), pilot(sim, "dan", 3)
    hit(sim, c, d), hit(sim, d, c)
    sim.remove_player(c)
    assert points(sim, d) == (3, 1) and not sim.duels.live


def beat(sim, winner, *losers):
    for p in losers:
        hit(sim, p, winner), hit(sim, winner, p)
    for p in losers:
        sim._destroy(sim.ships[p], winner)
    for p in losers:
        sim.ships[p].destroyed_ticks = 0
        sim.ships[p].hull.repair_all()
    assert not sim.duels.live


def test_each_pilot_is_worth_a_point_once_a_week(sim):
    me, one, two = pilot(sim, "me"), pilot(sim, "One", 1), pilot(sim, "Two", 2)
    t = [sim.book.now()]
    sim.book.now = lambda: t[0]
    for _ in range(3):
        beat(sim, me, one)
        assert points(sim, me)[1] == 1                      # no farming ...
    assert any("(No point: One again in 7 days.)" in m.text for m in sim.drain(me) if isinstance(m, P.Msg))
    beat(sim, me, two)
    assert points(sim, me)[1] == 2                          # ... but each other pilot counts
    beat(sim, one, me)
    assert points(sim, one)[1] == 1                         # (and it is each winner's own)
    t[0] += 7 * 86400 - 60
    beat(sim, me, one)
    assert points(sim, me)[1] == 2
    t[0] += 61
    beat(sim, me, one)
    assert points(sim, me)[1] == 3


def test_beating_two_at_once_is_a_point_for_each(sim):
    me, one, two = pilot(sim, "me"), pilot(sim, "One", 1), pilot(sim, "Two", 2)
    beat(sim, me, one, two)
    assert points(sim, me)[1] == 2 and set(sim.players[me].wins) == {"one", "two"}


def test_whom_a_pilot_has_beaten_is_saved(tmp_path):
    store = PilotStore(tmp_path / "pilots.json")
    store.put("ann", wins={"bob": 1_800_000_000.0})
    assert PilotStore(tmp_path / "pilots.json").wins("ann") == {"bob": 1_800_000_000.0}
    assert store.wins("bob") == {}
    store.data["ann"]["wins"] = ["2026-12-27", 2]
    assert store.wins("ann") == {}


# ---- Advanced Defense and Combat

def test_levels_and_prices(sim):
    st = sim.players[pilot(sim, "ann")]
    assert AD.top(st, Pt.SHIELD, T.StatId.POOL) == 3 and AD.top(st, Pt.LASER, T.StatId.DAMAGE) == 3
    full = AD.upgrade_price(st, Pt.LASER, T.StatId.DAMAGE, 1), AD.part_price(st, Pt.SHIELD)
    st.advanced = {"defense": 1, "combat": 2}
    assert AD.top(st, Pt.SHIELD, T.StatId.POOL) == 5
    assert AD.top(st, Pt.SHIELD, T.StatId.POOL, base=True) == 12
    assert AD.top(st, Pt.LASER, T.StatId.DAMAGE) == 7
    assert AD.top(st, Pt.FUSION_DRIVE, T.StatId.THRUST) == 3        # neither branch
    assert AD.top(st, Pt.ROCKET_POD, T.StatId.RELOAD) == 5          # all that still helps
    assert AD.upgrade_price(st, Pt.LASER, T.StatId.DAMAGE, 1) == round(full[0] * 0.7)
    assert AD.part_price(st, Pt.SHIELD) == round(full[1] * 0.85)
    assert AD.part_price(st, Pt.LASER) == SH.PARTS[Pt.LASER].cost
    assert AD.item_price(st, SH.ITEMS[ItemId.ROCKET]) < SH.ITEMS[ItemId.ROCKET].price
    assert AD.item_price(st, SH.ITEMS[ItemId.STEEL]) == SH.ITEMS[ItemId.STEEL].price
    assert 1 - AD.DISCOUNT * T.ADVANCED_RANKS > max(SH.SELL_RATE, SH.REFUND_RATE)


def test_a_level_past_the_plain_top_flies_and_is_saved():
    d = WARDEN
    s, i = next((s, i) for s, i, p in d.parts() if p.tech.BRANCH == T.COMBAT
                and T.StatId.DAMAGE in p.tech.upgrades)
    d = d.with_level(s, i, T.StatId.DAMAGE, 7)
    assert SH.Design.from_json(d.to_json()) == d
    assert SH.Design.from_json(d.with_level(s, i, T.StatId.DAMAGE, 8).to_json()) != d
    assert d.tech_at(s, i).damage == pytest.approx(SH.PARTS[d.slots[s][i]].tech.damage * 1.7)


def test_bought_with_points_far_enough_out_in_order():
    sim = S.Sim(Galaxy(7470), seed=1)
    pid = sim.add_player("ann")
    s = sim.launch(pid, WARDEN)
    st = sim.players[pid]
    st.points["diplomacy"] = 6
    s.docked = next(i for i, b in enumerate(sim.galaxy.sector(*HOME).bodies)
                    if b.kind == P.BodyKind.STATION)
    assert AD.unlock(sim, pid, "defense") == "!Dock in ring 3 once to learn it."
    s.sx += 3
    assert AD.unlock(sim, pid, "defense").startswith("Advanced Defense I:")
    assert st.points["diplomacy"] == 4 and st.advanced == {"defense": 1} and st.catalog_dirty
    assert AD.unlock(sim, pid, "defense") == "!Dock in ring 6 once to learn it."
    assert AD.unlock(sim, pid, "combat") == "!Needs 2 combat points."
    s.sx += 3
    assert AD.unlock(sim, pid, "defense").startswith("Advanced Defense II:")
    assert st.points["diplomacy"] == 0 and AD.unlock(sim, pid, "defense").startswith("!")


def test_the_refit_tab_lists_them_and_buys(sim, monkeypatch):
    pid = pilot(sim, "ann")
    s = sim.ships[pid]
    s.docked = next(i for i, b in enumerate(sim.galaxy.sector(*HOME).bodies)
                    if b.kind == P.BodyKind.STATION)
    sim.players[pid].points["diplomacy"] = 2
    monkeypatch.setattr(AD, "RINGS", (0, 6))
    PN.op(sim, pid, P.PanelOp(P.PanelId.STATION, 0, 0, P.PanelKey.OPEN, ""))
    PN.op(sim, pid, P.PanelOp(P.PanelId.STATION, 3, 0, P.PanelKey.TAB, ""))
    rows = PN._rows(sim, pid)
    i = next(i for i, r in enumerate(rows) if r.act == ("advanced", "defense"))
    got = PN.op(sim, pid, P.PanelOp(P.PanelId.STATION, 3, i, P.PanelKey.ENTER, ""))
    assert got.note == "Advanced Defense I: +2 levels for shields + resist."
    assert sim.players[pid].advanced == {"defense": 1}
    for r in PN._rows(sim, pid):
        assert len(r.cells) <= P.PANEL_CELL and len(r.detail) <= 104


def test_saved_with_the_pilot(tmp_path):
    store = PilotStore(tmp_path / "pilots.json")
    store.put("ann", advanced={"combat": 2})
    assert PilotStore(tmp_path / "pilots.json").advanced("ann") == {"combat": 2}
    assert AD.clean({"combat": 9, "defense": True, "x": 1}) == {}
