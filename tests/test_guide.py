"""The HUD's mission hints and marks (guide.py)."""
import pytest

from expance_server import errands as ER
from expance_server import protocol as P
from expance_server import sim as S
from expance_server import vec as V
from expance_server.galaxy import HOME
from expance_server.protocol import Color, Op
from expance_server.ships import ItemId

from tests.test_errands import body, go, kill, second, take, wave, world


def aim(sim, pid):
    sim.guide.step()
    a = sim.aims[pid][0][1]
    assert 0 < len(a.text) <= 38, a.text
    return a


def shown(sim, pid, color):
    return [p for p in sim.view_msg(pid).prims if p.op in (Op.BRACKET, Op.ARROW) and p.args[0] == color]


@pytest.mark.parametrize("kind", ER.KINDS)
def test_every_kind_says_where_to_go(kind):
    sim, pid, s = world()
    e = take(sim, pid, kind)
    second(sim, 1)
    a = aim(sim, pid)
    assert a.body != 0xFF
    if kind == "defend":
        assert a.there and "stay here" in a.text
        return
    assert not a.there and (" ls" in a.text or " km" in a.text), a.text
    assert len(shown(sim, pid, Color.CYAN)) == 1
    s.sx += 1                                              # out of the sector: the way back
    a = aim(sim, pid)
    assert (a.sx, a.sy) == HOME and a.text.startswith("Sector 128,128: ")
    assert e is sim.players[pid].errand


def test_gas_to_collect_then_home():
    sim, pid, s = world()
    e = take(sim, pid, "collect", item=int(ItemId.HELIUM3), n=30, place=body(world()[0], "Jupiter"))
    a = aim(sim, pid)
    assert a.body == e.place and a.text.startswith("Helium-3 at Jupiter: ")
    go(sim, s, e.place)
    second(sim, 3)
    a = aim(sim, pid)
    assert a.there and "/30 kg" in a.text and not shown(sim, pid, Color.CYAN)
    s.cargo[ItemId.HELIUM3] = 30
    a = aim(sim, pid)
    assert a.body == e.giver and a.text.startswith("Orbit Mars: ") and shown(sim, pid, Color.CYAN)


def test_plates_are_bought_at_the_waypoint():
    sim, pid, s = world()
    e = take(sim, pid, "supply")
    s.cargo.clear()
    way = body(sim, "Waypoint")
    assert aim(sim, pid).body == way
    sim.errands.course(pid)
    assert s.course.body == way
    s.cargo[e.item] = e.n
    assert aim(sim, pid).body == e.giver


def test_the_ship_to_meet_is_marked_and_the_target_is_not_marked_twice():
    sim, pid, s = world()
    e = take(sim, pid, "salvage")
    go(sim, s, e.place)
    second(sim, 2)
    c = sim.errands.scenes[pid]
    assert aim(sim, pid).ship == c.prop and len(shown(sim, pid, Color.CYAN)) == 1
    sim.set_target(pid, c.prop)
    assert not shown(sim, pid, Color.CYAN)


def test_raiders_are_marked_nearest_first():
    sim, pid, s = world()
    take(sim, pid, "defend")
    wave(sim, pid, 1)
    kill(sim, pid)
    s.hull.repair_all()
    ships = wave(sim, pid, 2)
    a = aim(sim, pid)
    assert a.text == "Wave 2/3: 2 left" and a.ship == min(ships, key=lambda v: sim.dist(s, v)).id


def test_the_patrol_is_yellow_and_speaks_when_there_is_nothing_else():
    sim, pid, s = world()
    st = sim.players[pid]
    st.mission = S.Mission(HOME, body(sim, "Moon"), 2, 1)
    go(sim, s, body(sim, "Mars"))
    a = aim(sim, pid)
    assert a.text.startswith("Patrol: Moon: ") and a.text.endswith(", 1/2")
    assert len(shown(sim, pid, Color.YELLOW)) == 1
    take(sim, pid, "race")
    assert not aim(sim, pid).text.startswith("Patrol")
    assert len(shown(sim, pid, Color.YELLOW)) == len(shown(sim, pid, Color.CYAN)) == 1
    v = sim.spawn_vex(*HOME, V.add(s.pos, (5000.0, 0, 0)), garrison=(*HOME, st.mission.body))
    sim.guide.step()
    assert sim.aims[pid][1][1].ship == v.id


def test_the_hint_is_sent_when_it_changes_and_goes_away():
    sim, pid, s = world()
    e = take(sim, pid, "survey")
    sim.players[pid].mission = None
    sim.drain(pid)
    sim.guide.step()
    sim.guide.step()
    hints = [m for m in sim.drain(pid) if isinstance(m, P.Hint)]
    assert len(hints) == 1 and hints[0].body == e.place and hints[0].color == Color.CYAN
    assert P.decode_frame(P.encode(hints[0])) == hints[0]
    sim.errands.give_up(pid)
    sim.guide.step()
    assert [m.text for m in sim.drain(pid) if isinstance(m, P.Hint)] == [""]
    assert not shown(sim, pid, Color.CYAN)
