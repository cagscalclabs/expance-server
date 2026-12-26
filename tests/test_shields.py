"""Shield orders (protocol 1.33): [(] equalizes the facets, [)] sends charge to those hit."""
import pytest

from expance_server import protocol as P
from expance_server import shields as SD
from expance_server import sim as S
from expance_server import vec as V
from expance_server.combat import Damage
from expance_server.galaxy import Galaxy
from expance_server.protocol import Action
from expance_server.ships import PartId, Section

from tests.test_sim import _facets_design, clear_vex, pilot, texts, undock

FORE, AFT = Section.FORE, Section.AFT


def ship(aft=PartId.SHIELD):
    sim = S.Sim(Galaxy(7470), seed=3)
    clear_vex(sim)
    pid, s = pilot(sim, _facets_design(PartId.SHIELD, aft))
    undock(sim, pid, s)
    sim.drain(pid)
    return sim, pid, s, s.facet_max()


def shoot(sim, s, way, amount=5.0):
    sim.damage(s, V.mul(s.frame.fwd, way), Damage(thermal=amount), 0)


def test_share_is_equal_up_to_what_each_holds():
    assert SD.share(90, {0: 100, 1: 100, 2: 100}) == {0: 30, 1: 30, 2: 30}
    assert SD.share(90, {0: 10, 1: 100, 2: 100}) == {0: 10, 1: 40, 2: 40}
    assert SD.share(500, {0: 10, 1: 100}) == {0: 10, 1: 100}


def test_equalize_shares_what_is_left():
    sim, pid, s, room = ship()
    s.facets = {FORE: 2.0, AFT: room[AFT]}
    sim.action(pid, Action.SHIELDS_EQUAL)
    assert s.facets == pytest.approx({FORE: (2.0 + room[AFT]) / 2, AFT: (2.0 + room[AFT]) / 2})
    assert texts(sim.drain(pid)) == ["Shields equalized."]


def test_charge_goes_to_the_side_under_attack():
    sim, pid, s, room = ship()
    shoot(sim, s, 1.0, room[FORE])                          # the fore facet is gone
    assert s.facets[FORE] == pytest.approx(0.0)
    s.facets[AFT] = 0.4 * room[AFT]
    sim.action(pid, Action.SHIELDS_HIT)
    assert s.facets == pytest.approx({FORE: 0.4 * room[AFT], AFT: 0.0})
    assert "fore" in texts(sim.drain(pid))[-1]


def test_no_more_is_taken_than_is_needed():
    sim, pid, s, room = ship()
    shoot(sim, s, 1.0, 5.0)
    sim.action(pid, Action.SHIELDS_HIT)
    assert s.facets == pytest.approx({FORE: room[FORE], AFT: room[AFT] - 5.0})


def test_a_bare_side_counts_as_hit_and_is_forgotten_in_time():
    sim, pid, s, room = ship()
    s.facets = {FORE: 0.0, AFT: 0.0}
    shoot(sim, s, 1.0)
    s.facets[AFT] = 10.0
    assert SD.attacked(sim, s) == {FORE}
    sim.ticks += SD.HIT_MEMORY + 1
    sim.action(pid, Action.SHIELDS_HIT)
    assert s.facets == {FORE: 0.0, AFT: 10.0}
    assert "no side is under attack" in texts(sim.drain(pid))[-1]


@pytest.mark.parametrize("act", [Action.SHIELDS_EQUAL, Action.SHIELDS_HIT])
def test_nothing_moves_with_one_facet_or_none(act):
    sim, pid, s, room = ship(aft=PartId.ARMOR)
    shoot(sim, s, 1.0, 5.0)
    was = dict(s.facets)
    sim.action(pid, act)
    assert s.facets == was and "one section" in texts(sim.drain(pid))[-1]
    s.facets = {}
    sim.action(pid, act)
    assert "no charge" in texts(sim.drain(pid))[-1]


def test_both_sides_hit_share_what_there_is():
    sim, pid, s, room = ship()
    shoot(sim, s, 1.0, 5.0)
    shoot(sim, s, -1.0, 5.0)
    was = dict(s.facets)
    sim.action(pid, Action.SHIELDS_HIT)                     # (nobody left to take it from)
    assert s.facets == was
    assert P.Action(19) == Action.SHIELDS_HIT
