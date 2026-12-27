"""Hunting the same weaker pilot over and over is stopped (fairplay.py)."""
import pytest

from expance_server import fairplay as FP
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import stations as SN
from expance_server.combat import Damage
from expance_server.galaxy import HOME, Galaxy
from expance_server.store import PilotStore

SHOT = Damage(thermal=1.0)
DAY = 86400.0
SMALL = next(t.design for t in SH.TEMPLATES if "Courier" in t.name)
WARDEN = next(t.design for t in SH.TEMPLATES if "Warden" in t.name)


def strong(d):
    for s, i, part in list(d.parts()):
        for k in part.tech.BOOST:
            d = d.with_level(s, i, k, 3)
    return d


BIG = strong(WARDEN)


@pytest.fixture
def sim():
    sim = S.Sim(Galaxy(11, "alpha"), seed=4)
    for v in [v for v in sim.ships.values() if not v.is_player]:
        del sim.ships[v.id]
    sim.clock = [sim.book.now()]
    sim.book.now = lambda: sim.clock[0]
    return sim


def pilot(sim, name, k=0, design=SMALL):
    pid = sim.add_player(name, credits=1_000_000)
    s = sim.launch(pid, design)
    s.docked, s.pos = None, (5.0e10 + 2000.0 * k, 0.0, 0.0)
    return pid


def hit(sim, a, t):
    sim.ships[a].target = t
    return sim.damage(sim.ships[t], (1.0, 0.0, 0.0), SHOT, a, "laser")


def fell(sim, pid, by):
    """Destroyed, and back in a whole ship once the fight has gone quiet."""
    sim._destroy(sim.ships[pid], by)
    sim.ships[pid].destroyed_ticks = 0
    sim.ships[pid].hull.repair_all()
    sim.ticks += 61 * P.TICK_RATE


def kill(sim, a, t, n=1):
    for _ in range(n):
        assert hit(sim, a, t) is not None
        fell(sim, t, a)


def said(sim, pid):
    return [m.text for m in sim.drain(pid) if isinstance(m, P.Msg)]


@pytest.fixture
def two(sim):
    return pilot(sim, "Ann", 0, BIG), pilot(sim, "Bob", 1)


def test_the_third_time_in_a_day_is_the_last(sim, two):
    a, b = two
    kill(sim, a, b, 2)
    assert not sim.fair.blocked(a, b) and sim.set_target(a, b)
    said(sim, b)
    kill(sim, a, b)
    assert sim.fair.blocked(a, b) and not sim.fair.blocked(b, a)
    assert "Ann can't harm you for 7 days." in said(sim, b)
    said(sim, a)
    sim.ships[a].target = 0
    assert not sim.set_target(a, b) and sim.ships[a].target == 0
    assert said(sim, a) == [FP.ENOUGH, "Bob is off limits to you for 7 days."]
    # nor do unaimed shots do anything
    assert sim.damage(sim.ships[b], (1.0, 0.0, 0.0), SHOT, a, "laser") is None
    assert not sim.duels.live
    c = pilot(sim, "Cat", 2)
    assert sim.set_target(a, c)                          # anybody else is fine
    sim.clock[0] += 7 * DAY + 1
    assert sim.set_target(a, b)


def test_a_lock_held_from_before_is_dropped_and_cycling_skips(sim, two):
    a, b = two
    kill(sim, a, b, 3)
    s = sim.ships[a]
    s.target = b
    sim.fair.step()
    assert s.target == 0 and FP.ENOUGH in said(sim, a)
    sim._cycle_target(s)
    assert s.target == 0 and FP.ENOUGH in said(sim, a)
    c = pilot(sim, "Cat", 2)
    for _ in range(3):
        sim._cycle_target(s)
        assert s.target == c
    assert not sim._hostile_to(s, sim.ships[b])


def test_three_in_more_than_a_day_are_fine(sim, two):
    a, b = two
    for _ in range(5):
        kill(sim, a, b)
        sim.clock[0] += 0.6 * DAY
    assert not sim.fair.blocked(a, b)


def test_who_attacks_can_be_fought(sim, two):
    a, b = two
    kill(sim, a, b, 3)
    assert hit(sim, b, a) is not None                    # Bob begins one himself
    assert not sim.fair.blocked(a, b) and sim.set_target(a, b) and hit(sim, a, b) is not None
    fell(sim, b, a)
    assert sim.fair.blocked(a, b)                        # and when it is over, it is as before


def test_what_does_not_count(sim, two):
    a, b = two
    c = pilot(sim, "Cat", 2)
    for _ in range(4):                                   # Bob started it
        hit(sim, b, a), hit(sim, a, b)
        fell(sim, b, a)
    for _ in range(4):                                   # Cat came to help him
        hit(sim, a, b), hit(sim, c, a)
        fell(sim, b, a)
    for _ in range(4):                                   # he was caught scanning her
        sim.intel.caught[(a, b)] = sim.ticks
        kill(sim, a, b)
    sim.intel.caught.clear()
    for _ in range(4):                                   # hostiles did it
        hit(sim, a, b)
        v = sim._alloc_id()
        sim.ships[v] = sim.ships[c]
        fell(sim, b, v)
        del sim.ships[v]
    assert not sim.players[a].prey


def test_near_a_starbase_of_either_it_does_not_count(sim, two):
    a, b = two
    st = sim.book.found("Haven", "Bob", *HOME, (5.0e10, 20_000.0, 0.0))
    st.done_at = sim.book.now()
    SN.spawn(sim, st)
    assert sim.dist(sim.ships[b], sim.ships[st.ship]) < FP.BASE_R
    kill(sim, a, b, 4)
    st.owner = "Ann"
    kill(sim, a, b, 4)
    assert not sim.players[a].prey
    st.owner = "Zoe"                                     # a stranger's is no excuse
    kill(sim, a, b, 3)
    assert sim.fair.blocked(a, b)


def test_equals_may_fight_all_day(sim):
    a, b = pilot(sim, "Ann", 0, BIG), pilot(sim, "Bob", 1, WARDEN)
    kill(sim, a, b, 6)
    assert not sim.fair.blocked(a, b) and not sim.players[a].prey


def test_a_gang_is_blocked_one_by_one(sim, two):
    a, b = two
    c, d = pilot(sim, "Cat", 2, BIG), pilot(sim, "Dan", 3, BIG)
    for _ in range(3):
        hit(sim, a, b), hit(sim, c, b)
        fell(sim, b, a)
    assert sim.fair.blocked(a, b) and sim.fair.blocked(c, b) and not sim.fair.blocked(d, b)


def test_a_small_ship_is_no_way_round_and_a_bigger_one_ends_it(sim, two):
    a, b = two
    kill(sim, a, b, 2)
    sim.ships[a].design = SMALL
    kill(sim, a, b)
    assert sim.fair.blocked(a, b)
    sim.ships[b].design = WARDEN                         # Bob has caught up
    assert not sim.fair.blocked(a, b)
    sim.ships[b].design = SMALL
    assert sim.fair.blocked(a, b)
    sim.clock[0] += DAY + 1                              # Ann really flies the small one now
    assert not sim.fair.blocked(a, b)


def test_a_dogfight_for_sport_never_counts_and_is_never_blocked(sim, two):
    a, b = two
    kill(sim, a, b, 3)
    sim.ships[a].spar, sim.ships[b].spar = b, a
    assert not sim.fair.blocked(a, b) and hit(sim, a, b) is not None
    assert not sim.duels.live


def test_what_an_ally_does_is_its_pilots_doing(sim, two, monkeypatch):
    a, b = two
    c = pilot(sim, "Cat", 2)
    from expance_server import treaty as TY
    side = TY.side
    monkeypatch.setattr(TY, "side", lambda s: a if s.id == c else side(s))
    sim.ships[a].target = b
    for _ in range(3):
        assert sim.damage(sim.ships[b], (1.0, 0.0, 0.0), SHOT, c, "laser") is not None
        fell(sim, b, a)
    assert sim.fair.blocked(a, b)
    assert sim.damage(sim.ships[b], (1.0, 0.0, 0.0), SHOT, c, "laser") is None


def test_saved_and_a_new_callsign_takes_it_along(tmp_path):
    f = tmp_path / "pilots.json"
    store = PilotStore(f)
    prey = {"bob": {"at": [], "until": 1_800_000_000.0}, "cat": {"at": [1_700_000_000.0], "until": 0.0}}
    store.put("ann", prey=prey, peak=(2.5, 1_700_000_000.0))
    store = PilotStore(f)
    assert store.prey("ann") == prey and store.peak("ann") == (2.5, 1_700_000_000.0)
    store.rename_beaten("Bob", "Rob")
    assert set(PilotStore(f).prey("ann")) == {"rob", "cat"}
    assert store.prey("bob") == {} and store.peak("bob") == (0.0, 0.0)
    for bad in ([1], {"x": 3}, {"x": {"at": 1}}, {"x": {"at": ["a"], "until": 0}}, {"x": {"at": []}}):
        store.data["ann"].update(prey=bad, peak=bad)
        assert store.prey("ann") == {} and store.peak("ann") == (0.0, 0.0)
