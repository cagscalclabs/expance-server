"""What a pilot's points make hostiles do (temper.py)."""
import pytest

from expance_server import endgame as EG
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import temper as TE
from expance_server.clock import ticks
from expance_server.combat import Damage
from expance_server.ships import PartId as Pt

from tests.test_vex_ai import make_arena

FRONT = (1.0, 0.0, 0.0)


def fight(aim, **points):
    sim, pid, s, v = make_arena()
    sim.players[pid].points.update(points)
    m = sim.tempers.moods[(pid, TE.group(v))] = TE.Mood(aim, sim.ticks)
    return sim, pid, s, v, m


def disarm(s):
    for w in s.weapons:
        s.hull.modules[w.module_index].hp = 0.0
    s.shield = 0.0


def texts(sim, pid):
    return [m.text for m in sim.drain(pid) if isinstance(m, P.Msg)]


def test_diplomacy_weighs_a_little_more_and_more_points_mean_more():
    assert TE.lean({"diplomacy": 3, "combat": 3}) > 0 > TE.lean({"diplomacy": 3, "combat": 4})
    assert TE.chance({}) == 0.0
    few, some, many = (TE.chance({"diplomacy": n}) for n in (1, 4, 1000))
    assert 0 < few < some < many == TE.CHANCE_MAX
    assert TE.chance({"combat": 2}) < TE.chance({"combat": 6})


@pytest.mark.parametrize("points,want", [({"diplomacy": 5}, TE.SPARE), ({"combat": 5}, TE.KILL), ({}, TE.PLAIN)])
def test_the_roll_follows_the_points(points, want):
    sim, pid, s, v = make_arena()
    sim.players[pid].points.update(points)
    got = []
    for _ in range(400):
        sim.tempers.moods.clear()
        got.append(sim.tempers.mood(v, pid).aim)
    assert set(got) <= {want, TE.PLAIN}
    if points:
        assert got.count(want) / 400 == pytest.approx(TE.chance(points), abs=0.1)


def test_a_sector_shares_one_mood():
    sim, pid, s, v, m = fight(TE.SPARE)
    w = sim.spawn_vex(s.sx, s.sy, s.pos)
    assert sim.tempers.mood(w, pid) is m


def test_a_spared_ship_loses_guns_and_not_its_bridge():
    sim, pid, s, v, _ = fight(TE.SPARE)
    s.shield = 0.0
    h = s.hull
    bridge = h.by_part[Pt.BRIDGE][0]
    for _ in range(200):
        for way in (FRONT, (0.0, 1.0, 0.3), (0.0, -1.0, 0.3), (0.0, 0.3, 1.0)):
            sim.damage(s, s.frame.to_world(way), Damage(thermal=1.0, kinetic=2.0), v.id)
        if TE.beaten(s):
            break
    assert TE.beaten(s) and not h.dead and bridge.hp == bridge.max_hp


def test_shots_to_kill_go_for_the_vitals():
    sim, pid, s, v, _ = fight(TE.KILL)
    at = {m.section for m in s.hull.modules if m.part in TE.VITALS}
    from expance_server.actions import SECTION_AXES
    sec = min(at)
    got, parts, spare = sim.tempers.aimed(v, s, SECTION_AXES[sec], sec)
    assert got in at and parts == TE.VITALS and not spare


def test_they_break_off_and_stay_away():
    sim, pid, s, v, m = fight(TE.SPARE, diplomacy=5)
    w = sim.spawn_vex(s.sx, s.sy, v.pos)
    w.hostile.add(pid)
    m.hurt = True
    disarm(s)
    sim.drain(pid)
    before = sim.dist(s, v)
    sim.step()
    assert pid not in v.hostile and pid not in w.hostile
    assert any("break off" in t for t in texts(sim, pid))
    for _ in range(ticks(25)):
        sim.step()
        assert not {v.id, w.id} & {o.id for o in sim.ships.values() if pid in o.hostile}
    assert sim.dist(s, v) > before + 5_000 and not s.destroyed


def test_a_fight_to_the_end_does_not_stop():
    sim, pid, s, v, m = fight(TE.KILL)
    m.hurt = True
    disarm(s)
    sim.step()
    assert pid in v.hostile


def test_shooting_at_those_who_left_starts_it_again():
    sim, pid, s, v, m = fight(TE.SPARE)
    m.hurt = True
    disarm(s)
    sim.step()
    sim.damage(v, FRONT, Damage(thermal=1.0), pid)
    assert pid not in v.hostile                      # (a shot still in the air)
    sim.ticks += TE.GRACE_TICKS
    sim.damage(v, FRONT, Damage(thermal=1.0), pid)
    assert pid in v.hostile and not sim.tempers.spared(pid, TE.group(v))


def test_time_shifters_and_drones_do_not_care():
    sim, pid, s, v = make_arena()
    sim.players[pid].points["diplomacy"] = 1000
    shifter = sim.spawn_vex(s.sx, s.sy, v.pos, name=EG.SHIFTER, design=SH.SHIFTER_DESIGN)
    drone = sim.spawn_vex(s.sx, s.sy, v.pos, training=True)
    assert sim.tempers.mood(shifter, pid) is None and sim.tempers.mood(drone, pid) is None
    assert sim.tempers.aimed(shifter, s, FRONT, 0) == (0, frozenset(), False)
    disarm(s)
    assert not sim.tempers.relents(shifter, s)


def test_nothing_stays_of_a_pilot_who_left():
    sim, pid, s, v, m = fight(TE.SPARE)
    sim.tempers.let_go[(pid, "1,1")] = 1
    sim.remove_player(pid)
    assert not sim.tempers.moods and not sim.tempers.let_go
