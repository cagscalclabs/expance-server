"""Several targets at once (protocol 1.32): a sensor array's Targeting, [apps],
and what the weapons and the combat modes make of it."""
import dataclasses

import pytest

from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import tech as T
from expance_server.galaxy import Galaxy
from expance_server.protocol import Action, Controls, PanelId, PanelKey
from expance_server.ships import PartId

from tests.test_sim import COURIER, ahead, clear_vex, dock, pilot, run, texts, undock


def fit(s, level):
    """Its sensor array gets Targeting at `level`."""
    m = s.hull.by_part[PartId.SENSOR][0]
    m.tech = m.tech.upgraded({T.StatId.TARGETING: level})


@pytest.fixture
def space():
    sim = S.Sim(Galaxy(7470), seed=3)
    clear_vex(sim)
    pid, s = pilot(sim, COURIER)
    undock(sim, pid, s)
    return sim, pid, s


def enemy(sim, s, fwd, right=0.0, hostile=True):
    v = sim.spawn_vex(s.sx, s.sy, ahead(s, fwd, right=right))
    v.set_speed = 0.0
    if hostile:
        v.hostile.add(s.id)
    return v


def multi(sim, pid, s, level=2):
    fit(s, level)
    sim.action(pid, Action.MULTI_TARGET)
    assert s.multi


def test_targeting_takes_two_levels_on_a_ship_and_is_not_for_stations():
    t = SH.PARTS[PartId.SENSOR].tech
    assert t.locks == 1 and T.max_level(T.StatId.TARGETING) == 2
    assert [t.upgraded({T.StatId.TARGETING: k}).locks for k in (1, 2)] == [2, 3]
    assert T.StatId.TARGETING not in t.base_upgrades
    assert len(t.upgrades) <= 4                                 # what the part screen shows


def test_without_the_upgrade_it_is_refused(space):
    sim, pid, s = space
    sim.action(pid, Action.MULTI_TARGET)
    assert not s.multi and any("Targeting" in t for t in texts(sim.drain(pid)))


@pytest.mark.parametrize("level, n", [(1, 2), (2, 3)])
def test_the_nearest_enemies_are_locked_beside_the_target(space, level, n):
    sim, pid, s = space
    a, b, c, d = (enemy(sim, s, k * 1000.0) for k in (4, 1, 2, 3))
    calm = enemy(sim, s, 500.0, hostile=False)
    sim.set_target(pid, a.id)
    multi(sim, pid, s, level)
    assert [t.id for t in sim.locks(s)] == [a.id, b.id, c.id][:n]
    assert calm.id not in s.extra
    st = sim.status_msg(pid)
    assert (st.multi, st.extra) == (n, tuple(s.extra))
    marks = [p for p in sim.view_msg(pid).prims
             if p.op in (P.Op.BRACKET, P.Op.ARROW) and p.args[0] == P.Color.ORANGE]
    assert len(marks) == n - 1
    sim.action(pid, Action.MULTI_TARGET)
    assert not s.multi and s.extra == [] and s.target == a.id
    assert sim.status_msg(pid).multi == 0


def test_atk_z80_is_not_for_several(space):
    sim, pid, s = space
    a = enemy(sim, s, 2000.0)
    sim.set_target(pid, a.id, follow=True)
    multi(sim, pid, s)
    assert s.combat_mode == S.ATK_Z80                           # only one there: as it was
    b = enemy(sim, s, 2500.0)
    sim._step_locks(s)
    assert s.extra == [b.id] and s.combat_mode == S.ATK_EZ80
    sim.action(pid, Action.MODE_ATK_Z80)
    assert s.combat_mode == S.ATK_EZ80
    sim.action(pid, Action.MODE_DEFENSE)
    assert s.combat_mode == S.DEFENSE
    sim.action(pid, Action.MULTI_TARGET)
    sim.action(pid, Action.MODE_ATK_Z80)
    assert s.combat_mode == S.ATK_Z80


def test_the_weapons_share_their_fire(space):
    sim, pid, s = space
    a, b = enemy(sim, s, 1500.0, -150.0), enemy(sim, s, 1500.0, 150.0)
    sim.set_target(pid, a.id)
    multi(sim, pid, s)
    w = next(w for w in s.weapons if w.tech.energy_weapon)
    got = []
    for _ in range(4):
        w.cooldown, s.capacitor = 0.0, 40.0
        before = set(sim.bolts)
        assert sim._fire(s, w)
        got += [sim.bolts[i].target for i in set(sim.bolts) - before]
    assert sorted(got) == sorted([a.id, a.id, b.id, b.id]) and got[0] != got[1]
    assert s.aim == 0
    sim.action(pid, Action.MULTI_TARGET)                        # single: all at the target
    w.cooldown = 0.0
    before = set(sim.bolts)
    assert sim._fire(s, w)
    assert [sim.bolts[i].target for i in set(sim.bolts) - before] == [a.id]


def test_a_weapon_fires_at_an_extra_lock_when_the_target_is_behind(space):
    sim, pid, s = space
    a, b = enemy(sim, s, -1500.0), enemy(sim, s, 1500.0)
    sim.set_target(pid, a.id, follow=True)
    multi(sim, pid, s)
    assert s.combat_mode == S.ATK_EZ80 and sim.bearing_any(s) and not sim.bearing(s, a)
    s.controls = int(Controls.FIRE)
    sim.step()
    assert {k.target for k in sim.bolts.values() if k.owner == pid} == {b.id}


@pytest.mark.parametrize("mode", [S.ATK_EZ80, S.DEFENSE])
@pytest.mark.parametrize("engaged", [True, False])
def test_each_weapon_fires_at_the_ship_it_bears_on(mode, engaged):
    """A disruptor ahead and a torpedo tube astern: one trigger, two targets."""
    slots = ((PartId.DISRUPTOR, PartId.SENSOR), (PartId.ION_DRIVE, PartId.TORPEDO_TUBE),
             *COURIER.slots[2:])
    sim = S.Sim(Galaxy(7470), seed=3)
    clear_vex(sim)
    pid, s = pilot(sim, COURIER)
    s = sim.ships[pid] = sim._make_ship(pid, P.ContactKind.PLAYER, s.name, s.sx, s.sy, s.pos,
                                        dataclasses.replace(COURIER, slots=slots))
    undock(sim, pid, s)
    for w in s.weapons:
        w.mag = w.tech.mag if w.ammo else 0
    a, b = enemy(sim, s, 1500.0), enemy(sim, s, -1500.0)
    sim.set_target(pid, a.id, follow=engaged)
    multi(sim, pid, s)
    s.combat_mode = mode
    s.capacitor = s.hull.stats.capacitor
    assert sim.firing_solution(s)
    s.controls = int(Controls.FIRE)
    sim.step()
    assert {k.target for k in sim.bolts.values() if k.owner == pid} == {a.id}
    assert {r.target for r in sim.rockets.values() if r.owner == pid} == {b.id}


def test_the_next_target_takes_over_and_stays_engaged(space):
    sim, pid, s = space
    a, b = enemy(sim, s, 1500.0), enemy(sim, s, 2500.0)
    sim.set_target(pid, a.id, follow=True)
    multi(sim, pid, s)
    sim.drain(pid)
    del sim.ships[a.id]
    s.target = 0                                                # (as when it is destroyed)
    sim.step()
    assert s.target == b.id and s.extra == []
    assert s.course is not None and s.course.follow and s.course.ship == b.id
    assert not any("Disengaged" in t for t in texts(sim.drain(pid)))


def test_clearing_the_lock_clears_them_all(space):
    sim, pid, s = space
    a = enemy(sim, s, 1500.0)
    enemy(sim, s, 2500.0)
    sim.set_target(pid, a.id)
    multi(sim, pid, s)
    sim.set_target(pid, 0)
    run(sim, 2)
    assert s.target == 0 and s.extra == []


def test_a_broken_array_keeps_one_lock(space):
    sim, pid, s = space
    a = enemy(sim, s, 1500.0)
    enemy(sim, s, 2500.0)
    sim.set_target(pid, a.id)
    multi(sim, pid, s)
    assert s.extra
    s.hull.by_part[PartId.SENSOR][-1].hp = 0
    sim._step_locks(s)
    assert s.extra == [] and s.target == a.id


def test_the_station_opens_on_its_own_tab_after_missions_or_cargo():
    sim = S.Sim(Galaxy(7470), seed=3)
    clear_vex(sim)
    pid, s = pilot(sim)
    dock(sim, s)
    for other in (PanelId.MISSIONS, PanelId.CARGO):
        assert sim.panel_op(pid, P.PanelOp(other, 0, 0, PanelKey.OPEN, "")).tab
        sim.panel_op(pid, P.PanelOp(other, 0, 0, PanelKey.CLOSE, ""))
        assert sim.panel_op(pid, P.PanelOp(PanelId.STATION, 0, 0, PanelKey.OPEN, "")).tab == 0
        sim.panel_op(pid, P.PanelOp(PanelId.STATION, 0, 0, PanelKey.CLOSE, ""))
