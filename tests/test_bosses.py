"""The Vex bosses (easter eggs in the solar system): Pluto's champion and
the Sun's corona, where and when they come, how they fight, what they pay."""
import dataclasses

import pytest

from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import vec as V
from expance_server.galaxy import Galaxy

from tests.test_sim import pilot, run

WARDEN = SH.TEMPLATES[3].design


@pytest.fixture
def sol():
    sim = S.Sim(Galaxy(11, "alpha"), seed=4)
    pid, s = pilot(sim, WARDEN)
    s.docked = None
    return sim, pid, s


def body(sim, s, name):
    """The body called `name`, where it is now."""
    import dataclasses
    info = sim.galaxy.sector(s.sx, s.sy)
    i, b = next((i, b) for i, b in enumerate(info.bodies) if b.name == name)
    return dataclasses.replace(b, pos=sim.body_pos(info, i), orbit=sim.body_arrival(info, i))


def boss(sim, key):
    return sim.ships.get(sim.bosses.get(key, 0))


def test_the_boss_designs():
    for b in S.BOSSES:
        SH.validate(b.design, allow_ai=True)
        assert not SH.FRAMES[b.design.frame].player          # not in the shipyard
    corona = next(b for b in S.BOSSES if b.key == "corona")
    assert corona.design.hull_alloy == SH.Alloy.TITANIUM
    assert SH.validate(corona.design, allow_ai=True).shields > 0
    champ = next(b for b in S.BOSSES if b.key == "champion")
    # out-gunning the Corvette Warden, with guns on the beams as well as the nose
    guns = lambda d: [(s, p.id) for s, _, p in d.parts() if p.id in SH.WEAPON_PARTS]  # noqa: E731
    for b in (champ, corona):
        assert len(guns(b.design)) > len(guns(WARDEN))
        assert SH.Section.AFT in {s for s, _ in guns(b.design)}  # a tail gun: no blind side
        assert b.design.mods                                  # upgraded weapons
    # any ship may carry a tail gun
    aft = list(map(list, WARDEN.slots))
    aft[SH.Section.AFT][-1] = SH.PartId.LASER
    SH.validate(dataclasses.replace(WARDEN, slots=tuple(map(tuple, aft))))


def test_plutos_champion_waits_at_pluto_and_attacks_at_once(sol):
    sim, pid, s = sol
    run(sim, 20)
    assert boss(sim, "champion") is None                  # Earth is far from Pluto
    pl = body(sim, s, "Pluto")
    s.pos = V.add(pl.arrival, (30_000.0, 0.0, 0.0))
    run(sim, 20)
    v = boss(sim, "champion")
    assert v is not None and v.name == "Vex Champion" and v.model == 4
    assert V.dist(v.post[2], body(sim, s, "Pluto").arrival) < 1.0     # (moving with Pluto)
    run(sim, 30)
    assert pid in v.hostile                               # no looking, no withdrawing
    assert v.hull.integrity > 0 and v.level == next(b for b in S.BOSSES
                                                    if b.key == "champion").toughness


def test_the_corona_comes_out_of_sight_wherever_you_reach_the_sun(sol):
    sim, pid, s = sol
    sun = body(sim, s, "Sun")
    stop = sim.star_stop(sun)                 # where the autopilot brings a pilot to the Sun
    s.pos = V.add(sun.pos, (stop * 1.03, 0.0, 0.0))
    run(sim, 20)
    v = boss(sim, "corona")
    assert v is not None and v.model == 5 and v.design.hull_alloy == SH.Alloy.TITANIUM
    assert v.shield > 0
    d = sim.dist(s, v)
    assert 0.8 * S.BOSS_SPAWN_OFF < d < 1.2 * S.BOSS_SPAWN_OFF
    assert V.length(V.sub(v.pos, sun.pos)) >= stop * 0.99                     # in orbit
    # idle, it moves (unseen) to a pilot on the far side
    v.awake, v.hostile = False, set()
    s.pos = V.add(sun.pos, (-stop * 1.03, 0.0, 0.0))
    sim._step_bosses(sim._pilots_in_space())
    assert boss(sim, "corona") is v and sim.dist(s, v) < 1.2 * S.BOSS_SPAWN_OFF


def test_a_boss_pays_well_and_comes_back_later(sol):
    sim, pid, s = sol
    other = sim.add_player("B")
    pl = body(sim, s, "Pluto")
    s.pos = V.add(pl.arrival, (30_000.0, 0.0, 0.0))
    run(sim, 20)
    v = boss(sim, "champion")
    st = sim.players[pid]
    c0 = st.credits
    sim.drain(pid)
    sim.drain(other)
    sim._destroy(v, pid)
    assert v.id not in sim.ships and st.credits == c0 + v.boss.bounty
    assert any("Vex Champion destroyed" in t.text for t in sim.drain(pid) if isinstance(t, P.Msg))
    assert any("destroyed the Vex Champion" in t.text for t in sim.drain(other)
               if isinstance(t, P.Msg))
    assert st.credits == c0 + 5000
    run(sim, 50)
    assert boss(sim, "champion") is None                  # not straight back
    sim.ticks += S.BOSS_RESPAWN_TICKS
    run(sim, 20)
    assert boss(sim, "champion") is not None


def test_no_bosses_in_the_galaxy_world():
    sim = S.Sim(Galaxy(7470), seed=1)
    pid, s = pilot(sim)
    run(sim, 50)
    assert not sim.bosses


def test_a_tail_gun_covers_what_is_behind_you():
    from expance_server import actions as A
    from tests.test_sim import ahead, clear_vex
    sim = S.Sim(Galaxy(7470))
    slots = list(map(list, WARDEN.slots))
    slots[SH.Section.AFT][-1] = SH.PartId.LASER
    pid, s = pilot(sim, dataclasses.replace(WARDEN, slots=tuple(map(tuple, slots)), mods=None))
    clear_vex(sim)
    v = sim.spawn_vex(s.sx, s.sy, ahead(s, -600))           # dead astern
    sim.drain(pid)
    ws = sim.bearing(s, v)
    assert ws and {w.section for w in ws} == {SH.Section.AFT}
    assert A.fire_emitter(sim, s, ws[0])

    # ...but only one: a station won't fit a launcher beside it
    gap = list(map(list, s.design.slots))
    gap[SH.Section.AFT][1] = 0                               # a free slot beside it
    fitted = SH.fit_module(dataclasses.replace(s.design, slots=tuple(map(tuple, gap))),
                           SH.PartId.ROCKET_POD)
    assert fitted is None or fitted.slots[SH.Section.AFT] == tuple(gap[SH.Section.AFT])
    two = list(map(list, s.design.slots))
    two[SH.Section.AFT][0] = SH.PartId.ROCKET_POD
    with pytest.raises(SH.DesignError, match="One weapon aft"):
        SH.validate(dataclasses.replace(s.design, slots=tuple(map(tuple, two)), mods=None))
