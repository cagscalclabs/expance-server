"""Order and boundary cases for the simulation's spatial queries."""
from types import SimpleNamespace

from expance_server import protocol as P
from expance_server import sim as S
from expance_server import vec as V
from expance_server.galaxy import Galaxy
from expance_server.sim import Sim
from expance_server.spatial import CELL, MIN_ENTITIES, SpatialIndex
from tests.test_sim import clear_vex, pilot


def point(i, x, sx=10):
    return SimpleNamespace(id=i, sx=sx, sy=10, pos=(x, 0.0, 0.0))


def test_query_keeps_seam_candidates_and_original_hit_order():
    near = point(5, 1)
    across = point(8, -100 * CELL, sx=11)
    far = point(3, 6 * CELL)
    other = point(4, -1)
    index = SpatialIndex([near, across, far, other, point(9, 0, sx=12)])
    origin = point(1, 0)
    assert list(index.query(origin, 5)) == [near, across, other]
    assert list(index.query(origin, 7 * CELL)) == [near, across, far, other]
    # A recording also needs its participants, even outside the camera field.
    assert list(index.query(origin, 5, include={5, 3})) == [near, across, far, other]
    assert list(index.query(origin, 5, centre=far.pos)) == [across, far]


def test_standard_radar_reaches_two_cells_without_scanning_the_sector():
    origin = point(1, CELL - 10)
    edge = point(2, origin.pos[0] + 1_000_000)
    far = point(3, 4 * CELL)
    assert list(SpatialIndex([far, edge]).query(origin, 1_000_000)) == [edge]


def test_indexed_ai_and_rockets_match_direct_scans(monkeypatch):
    def fight():
        sim = Sim(Galaxy(11, "alpha"), seed=3)
        pilots = [pilot(sim, name=f"P{i}")[1] for i in range(8)]
        clear_vex(sim)
        start = pilots[0].pos
        for i, ship in enumerate(pilots):
            # Keep one pilot docked, split the rest between two fights.
            if i:
                ship.docked = None
                ship.pos = V.add(start, (50_000.0 + (i % 2) * 2_000_000, 500.0 * i, 0.0))
            for j in range(2):
                pos = V.add(ship.pos, V.mul(ship.frame.fwd, 1500.0 + 500 * j))
                vex = sim.spawn_vex(ship.sx, ship.sy, pos)
                vex.hostile.update(sim.players)
                ship.target = vex.id
            if i:
                sim._launch_rocket(ship)
        trace = []
        for _ in range(20):
            sim.step()
            trace.append([(o.id, o.target, o.pos, o.vel, o.shield) for o in sim.ships.values()])
            trace.append([(r.id, r.target, r.pos) for r in sim.rockets.values()])
            trace.append([sim.contacts_msg(s.id) for s in pilots])
        return trace

    indexed = fight()
    monkeypatch.setattr(S, "MIN_INDEXED_PILOTS", 100)
    monkeypatch.setattr(S, "MIN_ENTITIES", 100)
    assert indexed == fight()


def test_radar_keeps_station_priority_and_stable_range_ties():
    sim = Sim(Galaxy(11, "alpha"), seed=3)
    pid, ship = pilot(sim)
    clear_vex(sim)
    ship.docked = None
    pos = V.add(ship.pos, (500.0, 0.0, 0.0))
    fleet = [sim.spawn_vex(ship.sx, ship.sy, pos)
             for _ in range(max(MIN_ENTITIES, P.MAX_CONTACTS + 1))]
    expected = sim.contacts_msg(pid)
    sim.begin_output()
    try:
        contacts = sim.contacts_msg(pid)
        assert contacts == expected
        assert len(contacts.contacts) == P.MAX_CONTACTS
        assert contacts.contacts[0].kind == P.ContactKind.STATION
        ids = [c.id for c in contacts.contacts if c.id]
        assert ids == [o.id for o in fleet[:len(ids)]]
    finally:
        sim.end_output()
    fleet[0].pos = V.add(pos, (10 * CELL, 0.0, 0.0))
    sim.begin_output()
    try:
        assert fleet[0].id not in [c.id for c in sim.contacts_msg(pid).contacts]
    finally:
        sim.end_output()
