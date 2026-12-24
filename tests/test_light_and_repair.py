"""The glow near what shines (glow.py), the auto-repair module (repair.py), what a
sensor array does for the guns, and what a win pays further out."""

import pytest

from expance_server import actions as A
from expance_server import glow as GL
from expance_server import protocol as P
from expance_server import repair as RP
from expance_server import session as SS
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import tech as T
from expance_server import vec as V
from expance_server import view as VW
from expance_server.galaxy import HOME, LS, Galaxy
from expance_server.protocol import BodyKind, System
from expance_server.ships import ItemId, PartId as Pt

from tests.test_outer import WARDEN, pilot, run, texts, with_part

EAST = (HOME[0] + 1, HOME[1])


@pytest.fixture
def sim():
    return S.Sim(Galaxy(7470, "alpha", rings=1), seed=3)


# ---- the glow

def at_sun(sim, ls, look=1.0):
    """The glow `ls` light-seconds from the Sun, looking at it (or, -1, away)."""
    s = pilot(sim, f"p{len(sim.players)}", sector=HOME)
    sun = sim.where(*HOME)[next(i for i, b in enumerate(sim.galaxy.sector(*HOME).bodies)
                                if b.kind == BodyKind.STAR)]
    s.pos = V.add(sun, (ls * LS, 0.0, 0.0))
    s.frame = V.Frame((-look, 0.0, 0.0))
    return s, GL.glow(sim, s, VW.Camera.for_ship(V.ZERO, s.frame, True))


def test_space_glows_brighter_the_nearer_the_sun(sim):
    seen = [at_sun(sim, ls)[1] for ls in (499, 193, 100, 40)]
    for far, near in zip(seen, seen[1:]):
        assert sum(near.ambient) > sum(far.ambient) and sum(near.core) > sum(far.core) and near.r > far.r
    assert max(seen[0].ambient) < 32                       # Earth: a hint of it
    assert at_sun(sim, 5000)[1] is None                    # out by Uranus: dark


def test_with_its_back_to_the_sun_the_ship_still_sits_in_light(sim):
    front, back = at_sun(sim, 60)[1], at_sun(sim, 60, -1.0)[1]
    assert front.r > 0 and back.r == 0
    assert sum(GL.DARK) < sum(back.ambient) < sum(front.ambient)


def test_the_glow_travels_in_the_view_and_no_sprite_wears_its_colours(sim):
    s, _ = at_sun(sim, 100)
    v = sim.view_msg(s.id)
    assert v.flags & P.VIEW_GLOW and P.decode_frame(P.encode(v)) == v
    assert len(P.encode(P.View(1, 0, []))) == len(P.encode(P.View(1, 0, [], glow=v.glow))) - P.GLOW_SIZE
    lut = sim.players[s.id].palette.lut
    assert not set(P.GLOW_COLORS) & set(lut.tolist())
    assert len(P.GLOW_COLORS) == P.GLOW_RINGS + 1 == len(P.GLOW_WEIGHTS) + 1


def test_dim_stars_drown_in_the_light(sim):
    def dim(ls):
        s, _ = at_sun(sim, ls, -1.0)
        return sum(p.op == P.Op.DOT and p.args[0] == P.Color.DIM for p in sim.view_msg(s.id).prims)
    assert dim(5000) >= 5 and dim(20) <= 1                # (a speck of dust may be that colour)


# ---- auto-repair

def mender(sim, level=0, sector=None):
    s = pilot(sim, "m", with_part(WARDEN, Pt.AUTO_REPAIR, T.StatId.REPAIR, level), sector=sector or HOME)
    s.pos = (9.0e12, 9.0e12, 0.0)
    return s


@pytest.mark.parametrize("level,rate", [(0, 1.0), (1, 1.5), (2, 2.0), (3, 3.0)])
def test_it_mends_a_point_a_second_and_three_at_the_top(sim, level, rate):
    s = mender(sim, level)
    a, b = s.hull.modules[0], s.hull.modules[1]
    a.hp, b.hp = a.max_hp - 12.0, b.max_hp - 1.0
    run(sim, 2)
    assert a.hp == pytest.approx(a.max_hp - 12.0 + 2 * rate, abs=0.05)
    assert b.hp == b.max_hp - 1.0                          # one at a time, the worst first
    run(sim, 14)
    assert a.hp == a.max_hp and b.hp == b.max_hp


def test_it_works_in_a_fight_and_costs_the_capacitor_a_unit_a_point(sim, monkeypatch):
    s = mender(sim, 3)
    m = s.hull.modules[0]
    sim._fight_of(s)
    m.hp -= 10.0
    s.capacitor = 30.0
    was, charge = m.hp, s.capacitor
    sim.dt, keep = 1.0, sim.dt
    RP.step(sim, s)
    sim.dt = keep
    assert m.hp - was == pytest.approx(3.0) and charge - s.capacitor == pytest.approx(3.0)
    s.capacitor = RP.RESERVE * s.hull.stats.capacitor      # what is left is the ship's
    was = m.hp
    RP.step(sim, s)
    assert m.hp == was


def test_it_brings_back_what_was_knocked_out_but_not_itself(sim):
    s = mender(sim)
    m = next(m for m in s.hull.modules if m.part not in (Pt.BRIDGE, Pt.AUTO_REPAIR))
    m.hp = 0.0
    sim.drain(s.id)
    run(sim, 1)
    assert m.online and any("back online" in t for t in texts(sim, s))
    own = s.hull.by_part[Pt.AUTO_REPAIR][0]
    own.hp, m.hp = 0.0, 1.0
    run(sim, 2)
    assert own.hp == 0.0 and m.hp == 1.0


def test_only_stations_further_out_sell_it():
    d = with_part(WARDEN, Pt.AUTO_REPAIR)
    assert SH.sold_further_out(WARDEN, d, 0) == Pt.AUTO_REPAIR == SH.sold_further_out(None, d, 0)
    assert SH.sold_further_out(WARDEN, d, 1) is None
    assert SH.sold_further_out(d, d, 0) is None            # one aboard stays aboard
    assert SH.PARTS[Pt.AUTO_REPAIR].mass == 8              # near a capacitor bank or a shield emitter
    assert Pt.AUTO_REPAIR not in SH.STATION_MODULES


def test_the_shipyard_at_home_refuses_it(sim):
    d = with_part(WARDEN, Pt.AUTO_REPAIR)
    s = pilot(sim, "b", sector=HOME)
    s.docked = 0
    out = []

    class Store:
        def get(self, key):
            return s.design

    class Server:
        store = Store()
    Server.sim = sim
    me = SS.Session.__new__(SS.Session)
    me.server, me.pid, me.key, me.launched, me.send = Server, s.id, "b", True, out.append
    ask = P.DesignMsg(0, P.WireDesign(int(d.frame), d.slots))
    me.handle_design(ask)
    s.sx, s.sy = EAST
    me.handle_design(ask)
    assert [bool(m.ok) for m in out] == [False, True]
    assert "ring 1" in out[0].text and len(out[0].text) <= 60


def test_every_boss_carries_one():
    for d in [b.design for b in (*S.BOSSES, S.SHADE_BOSS)]:
        assert d.count(Pt.AUTO_REPAIR) == 1
        SH.validate(d, allow_ai=True)
        assert next(d.tech_at(s, i).rate for s, i, p in d.parts() if p.id == Pt.AUTO_REPAIR) == 3.0


def test_a_boss_mends_itself(sim):
    s = pilot(sim, "k", sector=HOME)
    v = sim.spawn_boss(S.BOSSES[0], *HOME, V.add(s.pos, (3.0e6, 0.0, 0.0)))
    m = v.hull.modules[0]
    m.hp = 0.0
    for _ in range(P.TICK_RATE * 4):
        sim._step_power(v)
    assert m.hp == pytest.approx(12.0, abs=0.5)


# ---- sensor arrays and guns

def reach_of(sim, d, **kw):
    s = pilot(sim, f"g{len(sim.players)}", d, sector=HOME)
    for k, v in kw.items():
        setattr(s, k, v)
    sim._step_power(s)
    return s, s.reach_gain


def test_a_sensor_array_lets_the_guns_reach_further(sim):
    one = with_part(WARDEN, Pt.SENSOR)
    top = with_part(WARDEN, Pt.SENSOR, T.StatId.RANGE, 3)
    assert reach_of(sim, WARDEN)[1] == 1.0
    assert reach_of(sim, one)[1] == pytest.approx(1.05)
    s, k = reach_of(sim, top)
    assert k == pytest.approx(1.11)
    many = with_part(with_part(top, Pt.SENSOR, T.StatId.RANGE, 3), Pt.SENSOR, T.StatId.RANGE, 3)
    assert reach_of(sim, many)[1] == pytest.approx(1.0 + T.AIM_MAX)
    s.levels[System.SENSORS] = 0                           # no power, no help
    sim._step_power(s)
    assert s.reach_gain == 1.0


def test_the_longer_reach_counts_for_aiming_damage_and_locks(sim):
    top = with_part(WARDEN, Pt.SENSOR, T.StatId.RANGE, 3)
    for d, hits in ((WARDEN, False), (top, True)):
        s = pilot(sim, f"r{len(sim.players)}", d, sector=HOME)
        s.pos = (9.0e12 + 1e9 * len(sim.players), 9.0e12, 0.0)
        s.frame = V.Frame((1.0, 0.0, 0.0))
        sim._step_power(s)
        w = next(w for w in s.weapons if w.tech.energy_weapon and w.section == SH.Section.FORE)
        v = sim.spawn_vex(*HOME, V.add(s.pos, (w.tech.range * 1.06, 0.0, 0.0)))
        s.target = v.id
        assert A.can_engage(sim, s, w, v) is hits
        assert (A.aim_at(sim, s, w.section, A.sharpened(s, w.tech)) is v) is hits
    pod = next((w for w in s.weapons if not w.tech.energy_weapon), None)
    if pod is not None and pod.munition:
        assert A.round_of(pod, 1.1).lock_range == pytest.approx(A.round_of(pod).lock_range * 1.1)


def test_no_lock_outreaches_its_round():
    for m in SH.MUNITIONS.values():
        if m.guided and m.item in (ItemId.ROCKET, ItemId.DART):
            assert m.lock_range * (1 + T.AIM_MAX) < m.max_speed * m.ttl / P.TICK_RATE


# ---- pay

def test_a_win_pays_more_further_out(sim):
    assert [S.ring_pay(HOME[0] + r, HOME[1]) for r in (0, 1, 4)] == [1.0, 1.25, 2.0]
    assert S.patrol_pay(3000, *HOME) == 3000 and S.patrol_pay(3000, *EAST) == 3750
    assert S.patrol_pay(10, *EAST) == S.MISSION_PAY_MIN * 1.25
    got = {}
    for where in (HOME, EAST):
        s = pilot(sim, f"w{where}", sector=where)
        st = sim.players[s.id]
        st.mission = S.Mission(where, 0, 1)
        sim.rng.randint = lambda a, b: 0
        v = sim.spawn_vex(*where, V.add(s.pos, (900.0, 0.0, 0.0)), garrison=(*where, 0))
        c0 = st.credits
        sim._destroy(v, s.id)
        got[where] = st.credits - c0
    assert got[EAST] == pytest.approx(1.25 * got[HOME], abs=2) and got[HOME] == S.BOUNTY + S.MISSION_PAY


def test_plutos_champion_pays_5000():
    assert S.BOSSES[0].key == "champion" and S.BOSSES[0].bounty == 5000


# ---- the fight goes on

def test_a_fight_lasts_while_something_hostile_is_on_the_sensors(sim):
    s = pilot(sim, "f", sector=HOME)
    s.pos = (9.0e12, 9.0e12, 0.0)
    v = sim.spawn_vex(*HOME, V.add(s.pos, (50_000.0, 0.0, 0.0)))
    assert not sim.engaged(s.id)                           # it has not chosen to fight
    v.hostile.add(s.id)
    assert sim.engaged(s.id)
    v.pos = V.add(s.pos, (sim.detect_range(s) + 1000.0, 0.0, 0.0))
    assert not sim.engaged(s.id)
    v.pos = V.add(s.pos, (50_000.0, 0.0, 0.0))
    s.docked = 0
    assert not sim.engaged(s.id)
    s.docked, v.training = None, True
    assert not sim.engaged(s.id)
