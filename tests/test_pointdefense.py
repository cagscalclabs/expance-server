"""Point defense (protocol 1.39): lasers with Efficiency shoot down incoming rounds."""
import json

import pytest

from expance_server import actions as A
from expance_server import pointdefense as PD
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import stations as SN
from expance_server import tech as T
from expance_server import vec as V
from expance_server.protocol import Action, ContactKind
from expance_server.ships import ItemId, PartId, Section

from tests import test_shields as TSH
from tests.test_sim import _facets_design, texts

EFF = T.StatId.EFFICIENCY
LASERS = (PartId.LASER, PartId.BURST_LASER, PartId.BEAM_LASER)


def ship(level=3, gun=PartId.LASER, on=True):
    design = SH._d(SH.FrameId.SKIFF, (PartId.SHIELD, gun), (PartId.ION_DRIVE, PartId.SHIELD),
                   (PartId.BRIDGE, PartId.SHIELD), (PartId.FISSION, PartId.SHIELD), (PartId.SHIELD,), (PartId.SHIELD,))
    if level:
        design = design.with_level(0, 1, EFF, level)
    sim, pid, s, _ = TSH.ship(design)
    if on:
        sim.action(pid, Action.POINT_DEFENSE)
        sim.drain(pid)
    s.capacitor = s.hull.stats.capacitor
    return sim, pid, s


def incoming(sim, s, d=1500.0, item=ItemId.ROCKET, way=None, faction=ContactKind.HOSTILE, owner=0):
    mun = SH.MUNITIONS[item]
    way = way or s.frame.fwd
    r = S.Rocket(sim._alloc_id(), owner, faction, s.sx, s.sy, V.add(s.pos, V.mul(way, d)),
                 V.mul(way, -mun.max_speed), V.ZERO, s.id, spec=mun)
    sim.rockets[r.id] = r
    return r


def step(sim, s, seconds):
    for _ in range(round(seconds / sim.dt)):
        sim._step_bolts()
        if s.kind == ContactKind.STARBASE:
            SN.step(sim, s)
        else:
            sim._reload(s)
            if s.point_defense:
                PD.step(sim, s)
        sim._step_rockets()
        sim.ticks += sim.n


def test_efficiency_gives_it_to_lasers_only():
    for part in LASERS:
        t = SH.PARTS[part].tech
        assert [t.upgraded({EFF: n}).intercept for n in (0, 1, 3)] == [False, True, True]
        assert t.upgraded({T.StatId.DAMAGE: 3}).intercept == 0
    for part in SH.PARTS.values():
        if part.id not in LASERS:
            assert not getattr(part.tech.upgraded({EFF: 3}), "intercept", 0), part.name


def test_the_key_switches_it():
    sim, pid, s = ship(on=False)
    sim.action(pid, Action.POINT_DEFENSE)
    assert s.point_defense and texts(sim.drain(pid)) == ["Point defense enabled."]
    sim.action(pid, Action.POINT_DEFENSE)
    assert not s.point_defense and texts(sim.drain(pid)) == ["Point defense disabled."]


def test_without_the_upgrade_it_stays_off():
    sim, pid, s = ship(level=0, on=False)
    sim.action(pid, Action.POINT_DEFENSE)
    assert not s.point_defense and "Efficiency" in texts(sim.drain(pid))[0]


def test_it_shoots_a_round_down():
    sim, pid, s = ship()
    hurt = s.shield
    r = incoming(sim, s, 3000.0)
    step(sim, s, 6)
    assert r.id not in sim.rockets and s.shield == hurt
    assert "Point defense: homing rocket shot down." in texts(sim.drain(pid))


def test_a_bolt_hits_only_what_is_in_its_path():
    for turns in (False, True):
        sim, pid, s = ship()
        r = incoming(sim, s, 2000.0)
        full = r.hp
        PD.step(sim, s)
        b, = sim.bolts.values()
        way = b.dir
        if turns:                                   # it swerves after the shot
            r.fuel, r.vel = 0, V.add(V.mul(r.vel, 0.95), V.mul(s.frame.right, 60.0))
        for _ in range(round(1.5 / sim.dt)):
            sim._step_bolts()
            sim._step_rockets()
        assert b.dir == way                         # (it never bends)
        assert (r.hp < full) == (not turns)


def test_where_to_aim():
    vel = (-600.0, 50.0, 0.0)
    way = PD.meet((2000.0, 0.0, 0.0), vel, 2000.0)
    t = 2000.0 / (2000.0 * way[0] + 600.0)
    assert V.dist(V.mul(way, 2000.0 * t), V.add((2000.0, 0.0, 0.0), V.mul(vel, t))) < 1e-6
    assert PD.meet((2000.0, 0.0, 0.0), (3000.0, 0.0, 0.0), 2000.0) is None


def test_off_it_lets_them_come():
    sim, pid, s = ship(on=False)
    incoming(sim, s)
    step(sim, s, 1)
    assert not sim.bolts and sim.rockets


def test_a_shot_costs_one_unit_more_and_does_not_count_as_the_pilots():
    sim, pid, s = ship()
    fired = s.last_fire
    incoming(sim, s, 1200.0)
    had = s.capacitor
    PD.step(sim, s)
    w = next(w for w in s.weapons if w.part == PartId.LASER)
    assert had - s.capacitor == pytest.approx(w.tech.energy + 1.0) and len(sim.bolts) == 1
    assert w.cooldown > 0 and s.last_fire == fired
    s.capacitor = w.tech.energy + 0.5
    w.cooldown = 0
    PD.step(sim, s)
    assert len(sim.bolts) == 1


def test_only_near_in_its_arc_and_never_more_than_it_takes():
    sim, pid, s = ship()
    w = next(w for w in s.weapons if w.part == PartId.LASER)
    r = incoming(sim, s, w.tech.range * PD.REACH + 200)
    PD.step(sim, s)
    assert not sim.bolts
    sim.rockets.clear()
    incoming(sim, s, 1000.0, way=V.mul(s.frame.fwd, -1.0))
    PD.step(sim, s)
    assert not sim.bolts
    sim.rockets.clear()
    r = incoming(sim, s, 1000.0)
    r.hp = 10.0                                     # one shot will do
    PD.step(sim, s)
    w.cooldown = 0
    PD.step(sim, s)
    assert [b.round for b in sim.bolts.values()] == [r.id]


@pytest.mark.parametrize("why", ["cloak", "warp", "docked"])
def test_when_it_holds_its_fire(why):
    sim, pid, s = ship()
    incoming(sim, s, 1000.0)
    if why == "cloak":
        s.cloak_on = True
    elif why == "warp":
        s.warp = True
    else:
        s.docked = 0
    PD.step(sim, s)
    assert not sim.bolts


def test_an_unguided_round_counts_only_if_it_will_come_close():
    sim, pid, s = ship()
    r = incoming(sim, s, 1200.0, ItemId.SALVO_ROCKET)
    r.target = 0
    assert PD._threat(sim, s, r)
    r.vel = V.mul(s.frame.right, 900.0)
    assert not PD._threat(sim, s, r)
    r.vel = V.mul(s.frame.fwd, 900.0)
    assert not PD._threat(sim, s, r)


def test_its_own_rounds_are_safe():
    sim, pid, s = ship()
    assert not PD._threat(sim, s, incoming(sim, s, owner=s.id))


def test_it_is_kept_with_the_ship():
    sim, pid, s = ship()
    saved = json.loads(json.dumps(sim.ship_state(pid)))
    s.point_defense = False
    assert sim._restore_ship(s, saved) and s.point_defense
    del saved["pd"]                                 # from before 1.39
    assert sim._restore_ship(s, saved) and not s.point_defense


def base(section, level):
    sim, st, o, t, _ = TSH.base()
    st.modules = [[int(PartId.BEAM_LASER), {EFF: level}] if SN.SITES[k][0] == section
                  else [int(PartId.FUSION_REACTOR), {}] for k in range(6)]
    SN.refit(sim, st)
    o = sim.ships[st.ship]
    o.capacitor = o.hull.stats.capacitor
    for p in sim.ships.values():
        if p.is_player:
            p.pos = V.add(o.pos, (0.0, 0.0, 5e5))
    t.sx, t.sy = o.sx, o.sy
    return sim, st, o, t


def test_a_station_does_it_by_itself_on_the_side_the_laser_is_on():
    for way, stopped in ((-1.0, True), (1.0, False)):
        sim, st, o, t = base(Section.PORT, 1)
        r = incoming(sim, o, 2500.0, way=V.mul(o.frame.right, way), faction=ContactKind.PLAYER, owner=t.id)
        step(sim, o, 0.5)
        assert any(b.round == r.id for b in sim.bolts.values()) == stopped or stopped and r.id not in sim.rockets
        assert stopped or not sim.bolts


def test_a_station_without_efficiency_does_not():
    sim, st, o, t = base(Section.PORT, 0)
    incoming(sim, o, 2500.0, way=V.mul(o.frame.right, -1.0), faction=ContactKind.PLAYER, owner=t.id)
    step(sim, o, 0.5)
    assert not sim.bolts


def test_a_station_leaves_its_friends_rounds_alone():
    sim, st, o, t = base(Section.PORT, 1)
    ann = next(p.id for p in sim.ships.values() if p.is_player and p is not t)
    r = incoming(sim, o, 2500.0, way=V.mul(o.frame.right, -1.0), faction=ContactKind.PLAYER, owner=ann)
    assert not PD._threat(sim, o, r)
    r.owner = t.id
    assert PD._threat(sim, o, r)


BOSSES = (*S.BOSSES, S.SHADE_BOSS, S.DYNAMO_BOSS, S.MAW_BOSS)


def a_boss(kind):
    sim, pid, s = ship(on=False)
    v = sim.spawn_boss(kind, s.sx, s.sy, V.add(s.pos, V.mul(s.frame.fwd, 50_000.0)))
    v.cloaked = False
    return sim, pid, s, v


def lasers(v):
    return [w for w in v.weapons if getattr(w.tech, "intercept", False)]


@pytest.mark.parametrize("kind", BOSSES, ids=lambda b: b.key)
def test_every_boss_does_it_with_the_lasers_it_carries(kind):
    sim, pid, s, v = a_boss(kind)
    assert {w.part for w in lasers(v)} == {w.part for w in v.weapons if w.part in LASERS} != set()
    w = lasers(v)[0]
    r = incoming(sim, v, w.tech.range * PD.REACH * 0.8, way=A.mount_axis(v.frame, w.section),
                 faction=ContactKind.PLAYER, owner=pid)
    sim._step_vex(v)
    assert r.id in {b.round for b in sim.bolts.values()}


def test_an_ordinary_vex_does_not():
    sim, pid, s = ship(on=False)
    v = sim.spawn_vex(s.sx, s.sy, V.add(s.pos, V.mul(s.frame.fwd, 50_000.0)))
    incoming(sim, v, 1000.0, way=v.frame.fwd, faction=ContactKind.PLAYER, owner=pid)
    sim._step_vex(v)
    assert not sim.bolts


def test_a_boss_that_hides_holds_its_fire():
    sim, pid, s, v = a_boss(S.SHADE_BOSS)
    v.cloak_on = v.cloaked = True
    w = lasers(v)[0]
    incoming(sim, v, 1000.0, way=A.mount_axis(v.frame, w.section), faction=ContactKind.PLAYER, owner=pid)
    PD.step(sim, v)
    assert not sim.bolts
    v.cloaked = False                               # (still switched on: it has just fired)
    PD.step(sim, v)
    assert sim.bolts
