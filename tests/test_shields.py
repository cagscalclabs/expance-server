"""Shield orders (protocol 1.33): [(] equalizes the facets, [)] keeps the charge on
those that face the locked ships."""
import pytest

from expance_server import protocol as P
from expance_server import shields as SD
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import stations as SN
from expance_server import vec as V
from expance_server.galaxy import Galaxy
from expance_server.protocol import Action
from expance_server.ships import PartId, Section

from tests import test_stations as TS
from tests.test_sim import _facets_design, clear_vex, pilot, texts, undock

FORE, AFT, PORT = Section.FORE, Section.AFT, Section.PORT
EM = PartId.SHIELD


def ship(design=None):
    sim = S.Sim(Galaxy(7470), seed=3)
    clear_vex(sim)
    pid, s = pilot(sim, design or _facets_design(EM, EM))
    undock(sim, pid, s)
    sim.drain(pid)
    return sim, pid, s, s.facet_max()


def all_round():
    """An emitter in every section."""
    return SH._d(SH.FrameId.SKIFF, (EM, PartId.LASER), (PartId.ION_DRIVE, EM), (PartId.BRIDGE, EM),
                 (PartId.FISSION, EM), (EM,), (EM,))


def foe(sim, s, *way, lock=True):
    """A ship 3 km off in body direction `way` (fwd, right, up)."""
    pid, t = pilot(sim, _facets_design(EM, EM))
    undock(sim, pid, t)
    put(s, t, *way)
    if lock and not s.target:
        s.target = t.id
    elif lock:
        s.multi = True
        s.extra = [*s.extra, t.id]
    return t


def put(s, t, *way):
    f = s.frame
    d = V.norm(V.add(V.add(V.mul(f.fwd, way[0]), V.mul(f.right, way[1])), V.mul(f.up, way[2])))
    t.sx, t.sy, t.pos = s.sx, s.sy, V.add(s.pos, V.mul(d, 3000.0))


def flow(sim, s, seconds):
    for _ in range(round(seconds / sim.dt)):
        for x in s.hull.sections:
            x.heat = 0.0                                     # (cooled, but for the last step)
        SD.step(sim, s)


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


def test_two_targets_two_facets_before_any_hit():
    sim, pid, s, room = ship(all_round())
    assert len(room) == 6
    foe(sim, s, 1, 0, 0)
    foe(sim, s, 0, -1, 0)
    s.facets = {k: 0.25 * m for k, m in room.items()}
    total = s.shield
    sim.drain(pid)
    sim.action(pid, Action.SHIELDS_FACE)
    said = texts(sim.drain(pid))[-1]
    assert "fore" in said and "port" in said and "aft" not in said
    flow(sim, s, 3.0)
    assert s.shield == pytest.approx(total)
    assert s.facets[FORE] == pytest.approx(s.facets[PORT]) == pytest.approx(total / 2)
    assert all(s.facets[k] == pytest.approx(0.0) for k in room if k not in (FORE, PORT))


def test_with_few_emitters_the_nearest_one_faces_the_target():
    sim, pid, s, room = ship()                               # (fore and aft only)
    t = foe(sim, s, 0.3, -1, 0)                              # to port, a little ahead
    assert SD.facing(sim, s, room) == {FORE}
    put(s, t, -0.3, -1, 0)
    assert SD.facing(sim, s, room) == {AFT}


def test_it_follows_at_a_limited_rate_and_does_not_flicker():
    sim, pid, s, room = ship()
    t = foe(sim, s, 1, 0, 0)
    s.facets = {k: 0.5 * m for k, m in room.items()}
    sim.action(pid, Action.SHIELDS_FACE)
    flow(sim, s, 3.0)
    assert s.facets == pytest.approx({FORE: room[FORE], AFT: 0.0})      # (half and half: 100 %)
    put(s, t, -0.02, 1, 0)                                   # barely past the beam: it stays
    assert SD.facing(sim, s, room) == {FORE}
    put(s, t, -1, 0, 0)
    flow(sim, s, sim.dt)
    assert s.facets[AFT] == pytest.approx(SD.FLOW * sum(room.values()) * sim.dt)
    flow(sim, s, 3.0)
    assert s.facets == pytest.approx({FORE: 0.0, AFT: room[AFT]})


def test_a_facing_facet_takes_twice_its_capacity_and_heats_its_section():
    sim, pid, s, room = ship()
    foe(sim, s, 1, 0, 0)
    s.facets = dict(room)
    sim.action(pid, Action.SHIELDS_FACE)
    flow(sim, s, 3.0)
    assert s.facets == pytest.approx({FORE: 2 * room[FORE], AFT: 0.0})
    x = s.hull.sections[FORE]
    assert x.heat == pytest.approx(100 * SD.OVER_HEAT * sim.dt)
    assert s.hull.sections[AFT].heat == 0.0
    assert sim.status_msg(pid).shield_sections[FORE] == 200
    s.facets[FORE] = 1.1 * room[FORE]                        # each % counts
    x.heat = 0.0
    SD._heat(sim, s, room)
    assert x.heat == pytest.approx(10 * SD.OVER_HEAT * sim.dt)


def test_it_never_goes_past_twice_nor_heats_at_full():
    sim, pid, s, room = ship(all_round())
    foe(sim, s, 1, 0, 0)
    s.facets = dict(room)
    sim.action(pid, Action.SHIELDS_FACE)
    for _ in range(round(3 / sim.dt)):
        s.hull.sections[FORE].heat = 0.0
        sim._step_player(s)
        assert s.facets[FORE] <= 2 * room[FORE] + 1e-6
    assert s.facets[FORE] == pytest.approx(2 * room[FORE], rel=0.01)
    sim.action(pid, Action.SHIELDS_EQUAL)
    assert all(s.facets[k] <= room[k] + 1e-6 for k in room)
    s.hull.sections[FORE].heat = 0.0
    sim._step_player(s)
    assert s.hull.sections[FORE].heat == 0.0


def test_without_a_target_the_overcharge_goes():
    sim, pid, s, room = ship()
    foe(sim, s, 1, 0, 0)
    s.facets = dict(room)
    sim.action(pid, Action.SHIELDS_FACE)
    flow(sim, s, 3.0)
    s.target = 0
    flow(sim, s, 5.0)
    assert s.facets == pytest.approx(room)


def test_the_pilot_is_warned_then_the_emitter_burns_out():
    sim, pid, s, room = ship()
    foe(sim, s, 1, 0, 0)
    s.facets = dict(room)
    sim.action(pid, Action.SHIELDS_FACE)
    sim.drain(pid)
    s.facets = {FORE: 2 * room[FORE], AFT: 0.0}
    for _ in range(round(4.0 / sim.dt)):
        SD.step(sim, s)
        if s.hull.sections[FORE].heat < SD.WARN_HEAT:
            assert not texts(sim.drain(pid))
    warned = [x for x in texts(sim.drain(pid)) if "overcharged" in x]
    assert len(warned) == 1 and s.hull.sections[FORE].heat < 110
    s.hull.sections[FORE].heat = 120.0
    sim._step_player(s)
    assert FORE not in s.facets


def test_the_last_emitter_left_sheds_its_overcharge():
    sim, pid, s, room = ship()
    foe(sim, s, 1, 0, 0)
    sim.action(pid, Action.SHIELDS_FACE)
    s.facets = {FORE: 2 * room[FORE], AFT: 0.0}
    next(m for m in s.hull.by_part[EM] if m.section == AFT).hp = 0.0
    flow(sim, s, 5.0)
    assert s.facets == pytest.approx({FORE: room[FORE]})


def test_an_overcharged_ship_is_saved_and_comes_back():
    sim, pid, s, room = ship()
    s.shield_face, s.facets = True, {FORE: 2 * room[FORE], AFT: room[AFT]}
    assert sim.ship_state(pid)["shield"] <= s.hull.stats.shields + 1e-6


def test_without_a_lock_it_waits_for_one():
    sim, pid, s, room = ship()
    s.facets = {k: 0.5 * m for k, m in room.items()}
    was = dict(s.facets)
    sim.action(pid, Action.SHIELDS_FACE)
    assert "next ship you lock" in texts(sim.drain(pid))[-1]
    flow(sim, s, 1.0)
    assert s.facets == was
    foe(sim, s, 1, 0, 0)
    flow(sim, s, 3.0)
    assert s.facets[AFT] == pytest.approx(0.0)


def test_equalizing_and_docking_end_it():
    sim, pid, s, room = ship()
    foe(sim, s, 1, 0, 0)
    sim.action(pid, Action.SHIELDS_FACE)
    assert s.shield_face
    sim.action(pid, Action.SHIELDS_EQUAL)
    assert not s.shield_face
    sim.action(pid, Action.SHIELDS_FACE)
    s.docked = 0
    SD.step(sim, s)
    assert not s.shield_face


def test_the_game_loop_moves_it():
    sim, pid, s, room = ship()
    foe(sim, s, 1, 0, 0)
    s.facets = {k: 0.3 * m for k, m in room.items()}
    s.shield_cd = 10_000                                     # (no recharge)
    sim.action(pid, Action.SHIELDS_FACE)
    sim._step_player(s)
    assert s.facets[FORE] > 0.3 * room[FORE] > s.facets[AFT] / room[AFT] * room[FORE]


@pytest.mark.parametrize("act", [Action.SHIELDS_EQUAL, Action.SHIELDS_FACE])
def test_nothing_moves_with_one_facet_or_none(act):
    sim, pid, s, room = ship(_facets_design(EM, PartId.ARMOR))
    was = dict(s.facets)
    sim.action(pid, act)
    assert s.facets == was and "one section" in texts(sim.drain(pid))[-1]
    s.hull.by_part[EM][0].hp = 0.0
    sim.action(pid, act)
    assert "no working emitter" in texts(sim.drain(pid))[-1]
    assert not s.shield_face and P.Action(19) == Action.SHIELDS_FACE


# ---- a pilots' station does it by itself -------------------------------------------------

def base(*sections):
    """Ann's station with an emitter in each of `sections`, no guns, nobody about."""
    clk = TS.Clock()
    sim = S.Sim(Galaxy(7470), stations=SN.StationBook(None, clk), seed=1)
    pid, s, st = TS.owned_station(sim, clk)
    st.slots = SN.STATION_MAX_SLOTS
    st.modules = [[int(EM) if SN.SITES[k][0] in sections else int(PartId.FUSION_REACTOR), {}]
                  for k in range(6)]
    SN.refit(sim, st)
    o = sim.ships[st.ship]
    o.shield, o.shield_cd = sim.shield_max(o), 0
    a, t = pilot(sim, _facets_design(EM, EM), "Foe")
    undock(sim, a, t)
    return sim, st, o, t, o.facet_max()


def run(sim, o, seconds, cd=True):
    for _ in range(round(seconds / sim.dt)):
        if cd:
            o.shield_cd = 100                                 # (no recharge: only what is moved)
        SN.step(sim, o)


SIDES = (Section.PORT, Section.STARBOARD, Section.DORSAL)


def test_a_station_turns_its_shields_to_its_attacker_and_evens_out_after():
    sim, st, o, t, room = base(*SIDES)
    assert set(room) == set(SIDES)
    put(o, t, 0.0, -1.0, 0.0)                                 # to port
    o.facets = {k: 0.0 if k == PORT else v for k, v in room.items()}
    run(sim, o, 0.1)
    assert 0 < o.facets[PORT] <= SD.FLOW * sum(room.values()) * 0.2
    run(sim, o, 5)
    evened = dict(o.facets)
    assert max(evened.values()) - min(evened.values()) < 0.5  # it is no foe yet
    st.foes[t.id] = sim.ticks
    run(sim, o, 5)
    assert o.facets[PORT] == pytest.approx(room[PORT], rel=0.01)
    assert sum(o.facets.values()) == pytest.approx(sum(evened.values()), rel=0.01)       # moved, not made
    put(o, t, 0.0, 1.0, 0.0)                                  # round the other side
    run(sim, o, 5)
    assert o.facets[Section.STARBOARD] == pytest.approx(room[Section.STARBOARD], rel=0.01)
    del st.foes[t.id]
    run(sim, o, 5)
    assert max(o.facets.values()) - min(o.facets.values()) < 0.5


def test_a_stations_shields_never_overcharge():
    sim, st, o, t, room = base(*SIDES)
    put(o, t, 0.0, -1.0, 0.0)
    st.foes[t.id] = sim.ticks
    run(sim, o, 10, cd=False)
    assert all(o.facets[k] <= room[k] + 1e-6 for k in room) and not o.shield_face


def test_what_a_stations_shields_do_not_turn_to():
    sim, st, o, t, room = base(*SIDES)
    st.foes[t.id] = sim.ticks
    put(o, t, 0.0, -1.0, 0.0)
    t.pos = V.add(o.pos, V.mul(V.sub(t.pos, o.pos), 1.2 * SD.REACH / 3000.0))            # too far off
    run(sim, o, 0.1)
    assert not o.facing
    put(o, t, 0.0, -1.0, 0.0)
    run(sim, o, 0.1)
    assert set(o.facing.values()) == {PORT}


def test_one_emitter_and_the_time_shifters_are_as_they_were():
    sim, st, o, t, room = base(PORT)
    assert set(room) == {PORT}
    put(o, t, 0.0, 1.0, 0.0)
    st.foes[t.id] = sim.ticks
    o.facets = {PORT: 5.0}
    run(sim, o, 2)
    assert o.facets == {PORT: pytest.approx(5.0)}
    sim, st, o, t, room = base(*SIDES)
    st.faction = "x"
    put(o, t, 0.0, -1.0, 0.0)
    st.foes[t.id] = sim.ticks
    o.facets = {k: 0.0 if k == PORT else v for k, v in room.items()}
    run(sim, o, 2)
    assert o.facets[PORT] == 0.0
