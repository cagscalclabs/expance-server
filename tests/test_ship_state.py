"""A pilot's ship between sessions: saved when they leave (and every
minute), put back where and as it was when they launch the same design."""
import json

import pytest

from expance_server import ships as SH
from expance_server import sim as S
from expance_server import vec as V
from expance_server import workshop as WS
from expance_server.galaxy import LS, Galaxy
from expance_server.ships import Alloy, ItemId, PartId
from expance_server.store import PilotStore

from tests.test_sim import PATROL, LANCER, clear_vex, dock, pilot, run, undock


@pytest.fixture
def world():
    w = S.Sim(Galaxy(7470))
    clear_vex(w)
    return w


def hurt(s):
    s.hull.sections[0].structure *= 0.4
    s.hull.sections[2].armor = 0.0
    s.hull.keel *= 0.7
    s.hull.modules[0].hp = 1.0
    s.capacitor = 2.0


def relaunch(world, pid, design, state):
    """Leave and come back: a new player id, the same pilot record."""
    name = world.players[pid].name
    world.remove_player(pid)
    pid2 = world.add_player(name)
    state = json.loads(json.dumps(state))          # as stored on disk
    return pid2, world.launch(pid2, design, state)


def test_a_damaged_ship_comes_back_where_and_as_it_was(world):
    pid, s = pilot(world)
    undock(world, pid, s)
    s.pos = (1234.5 * LS, -77.0 * LS, 300.0)
    s.frame = V.Frame((0.0, 1.0, 0.0))
    hurt(s)
    pod = next(w for w in s.weapons if w.part == PartId.ROCKET_POD)
    pod.mag = 1
    keep = ([x.structure for x in s.hull.sections], [x.armor for x in s.hull.sections],
            s.hull.keel, s.hull.modules[0].hp)
    state = world.ship_state(pid)
    pid2, s2 = relaunch(world, pid, PATROL, state)
    assert (s2.sx, s2.sy) == (s.sx, s.sy) and V.dist(s2.pos, s.pos) < 1e-3
    assert V.dist(s2.frame.fwd, (0.0, 1.0, 0.0)) < 1e-6
    got = ([x.structure for x in s2.hull.sections], [x.armor for x in s2.hull.sections],
           s2.hull.keel, s2.hull.modules[0].hp)
    assert got[0] == pytest.approx(keep[0]) and got[1] == pytest.approx(keep[1])
    assert got[2:] == pytest.approx(keep[2:])
    assert next(w for w in s2.weapons if w.part == PartId.ROCKET_POD).mag == 1
    assert s2.capacitor == pytest.approx(2.0) and s2.vel == V.ZERO and s2.docked is None
    assert any("left off" in m.text for m in world.drain(pid2) if hasattr(m, "text"))


def test_a_save_from_the_old_map_starts_fresh(world):
    """Version 1 saves hold positions on the Earth-centred alpha map, which
    the solar system replaced: those ships go back to the station."""
    pid, s = pilot(world)
    undock(world, pid, s)
    s.pos = (1234.5 * LS, -77.0 * LS, 300.0)
    state = dict(world.ship_state(pid), v=1)
    pid2, s2 = relaunch(world, pid, PATROL, state)
    assert V.dist(s2.pos, s.pos) > 1.0


def test_a_docked_ship_comes_back_docked(world):
    pid, s = pilot(world)
    idx = dock(world, s)
    _, s2 = relaunch(world, pid, PATROL, world.ship_state(pid))
    assert s2.docked == idx


def test_another_design_or_a_wreck_starts_fresh_at_home(world):
    pid, s = pilot(world)
    undock(world, pid, s)
    hurt(s)
    state = world.ship_state(pid)
    _, s2 = relaunch(world, pid, LANCER, state)          # a different ship
    assert s2.hull.integrity == 1.0 and V.dist(s2.pos, s.pos) > 1000
    pid3, s3 = pilot(world, name="B")
    s3.hull.keel = 0.0
    s3.hull.dead = True
    assert world.ship_state(pid3) is None                 # destroyed: nothing kept


@pytest.mark.parametrize("bad", [
    {}, {"v": 99}, {"v": 1, "design": "x"}, "junk",
    {"sector": [999, 999]}, {"pos": [float("nan"), 0, 0]}, {"pos": [1e30, 0, 0]},
    {"sections": [[1, 1]]}, {"keel": -5}, {"keel": "x"}, {"modules": [[0, 0, "x"]]},
    {"fwd": [0, 0, 0]}, {"shield": True},
])
def test_a_bad_record_is_ignored_or_clamped(world, bad):
    pid, s = pilot(world)
    undock(world, pid, s)
    state = world.ship_state(pid)
    state = {**state, **bad} if isinstance(bad, dict) and bad else bad
    _, s2 = relaunch(world, pid, PATROL, state)
    assert all(0 <= x.structure <= x.max_structure for x in s2.hull.sections)
    assert all(abs(c) <= S.SECTOR_HALF for c in s2.pos)
    assert world.galaxy.valid(s2.sx, s2.sy) and s2.hull.keel > 0


def test_a_saved_magazine_never_grows(world):
    pid, s = pilot(world)
    state = world.ship_state(pid)
    state["mags"] = [99] * len(state["mags"])
    _, s2 = relaunch(world, pid, PATROL, state)
    fresh = world._make_ship(999, S.PLAYER, "x", s2.sx, s2.sy, s2.pos, PATROL)
    assert [w.mag for w in s2.weapons] == [w.mag for w in fresh.weapons]


def test_leaving_stops_a_rebuild_and_refunds_it(world):
    pid, s = pilot(world)
    undock(world, pid, s)
    world.step()
    sec, i = next((int(a), b) for a, b, p in s.design.parts() if p.id == PartId.LASER)
    n = SH.build_plates(PartId.LASER)
    s.cargo[ItemId.TITANIUM] = n
    world.systems(pid, WS.OP_BUILD, sec, i, Alloy.TITANIUM)
    assert ItemId.TITANIUM not in s.cargo
    assert world.ship_state(pid, leaving=False) is not None
    assert world.players[pid].job is not None                 # a periodic save leaves it be
    world.ship_state(pid)
    assert world.players[pid].job is None and s.cargo[ItemId.TITANIUM] == n


def test_a_periodic_save_in_practice_keeps_the_ship_from_before_it(world):
    pid, s = pilot(world)
    dock(world, s)
    world.trade(pid, SH.PRACTICE_ITEM, 1)
    undock(world, pid, s)
    run(world, 30)
    st = world.players[pid]
    assert st.practice is not None and st.practice.snapshot is not None
    hull0 = [x.structure for x in st.practice.snapshot[0].sections]
    hurt(s)
    state = world.ship_state(pid, leaving=False)
    assert [a for a, _ in state["sections"]] == pytest.approx(hull0)
    assert st.practice is not None                            # still sparring


def test_store_keeps_the_ship(tmp_path):
    p = PilotStore(tmp_path / "pilots.json")
    p.put("Kai", PATROL, 100)
    p.put_ship("Kai", {"v": 1, "x": 2})
    q = PilotStore(tmp_path / "pilots.json")
    assert q.ship("kai") == {"v": 1, "x": 2} and q.get("Kai") == PATROL
    q.put_ship("Kai", None)
    assert PilotStore(tmp_path / "pilots.json").ship("Kai") is None
