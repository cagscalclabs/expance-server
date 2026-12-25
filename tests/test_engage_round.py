"""Engaged on a ship (target lock) with a planet in the way: round it, not into it."""
import math

import pytest

from expance_server import sim as S
from expance_server import vec as V
from expance_server.clock import ticks
from expance_server.galaxy import HOME

from tests.test_errands import body, go, world
from tests.test_physics import PATROL, WARDEN


def chase(design, name, mode, mine, alt, ang, seconds=150, manual=False):
    """Engage a ship `alt` radii from a body's centre, `ang` round it from the
    pilot at `mine` radii. Returns (sim, s, v, the lowest it came in radii)."""
    sim, pid, s = world(design)
    i = body(sim, name)
    info = sim.galaxy.sector(*HOME)
    r = info.bodies[i].radius
    go(sim, s, i, k=mine, orbit=False)
    sim._step_vex = lambda *a, **k: None
    sim.detect_range = lambda _: 1e12

    def spot():
        return V.add(sim.body_pos(info, i), (math.sin(ang) * alt * r, math.cos(ang) * alt * r, 0.0))
    v = sim.spawn_vex(*HOME, spot())
    v.ref = s.ref
    s.combat_mode = mode
    assert sim.set_target(pid, v.id, follow=True)
    if manual:
        s.course.manual, s.set_speed = True, 1e6
    low = 9e9
    for _ in range(ticks(seconds)):
        v.pos, v.vel = spot(), V.ZERO
        clear = s.course is not None and sim._route(s, sim.rel(s, v), None, True) == sim.rel(s, v)
        if mode == S.ATK_EZ80 and clear:                   # (the pilot's own steering)
            s.frame.turn_toward(sim.rel(s, v), 0.4 * S.TICK)
        sim.step()
        assert not s.destroyed, s.hull.cause
        assert s.course is not None and s.course.follow
        low = min(low, V.dist(s.pos, sim.body_pos(info, i)) / r)
        if sim.dist(s, v) < 1.5 * sim.follow_dist(s):
            break
    return sim, s, v, low


@pytest.mark.parametrize("mode", [S.ATK_Z80, S.ATK_EZ80])
@pytest.mark.parametrize("name,design,mine,alt,ang", [
    ("Pluto", WARDEN, 3.0, 2.0, 3.1), ("Pluto", PATROL, 1.5, 1.3, 2.6), ("Moon", WARDEN, 1.2, 3.0, math.pi),
    ("Mercury", WARDEN, 3.0, 3.0, 3.0)])
def test_it_goes_round_the_planet_and_gets_there(mode, name, design, mine, alt, ang):
    sim, s, v, low = chase(design, name, mode, mine, alt, ang)
    assert low > 1.02
    assert sim.dist(s, v) < 1.5 * sim.follow_dist(s)


@pytest.mark.parametrize("mode", [S.ATK_Z80, S.ATK_EZ80, S.DEFENSE])
@pytest.mark.parametrize("alt", [1.05, 1.3, 4.0])
def test_it_never_hits_the_ground(mode, alt):
    chase(WARDEN, "Pluto", mode, 3.0, alt, 3.0, 60)


def test_nor_with_the_pilots_hand_on_the_throttle():
    chase(WARDEN, "Pluto", S.ATK_Z80, 3.0, 2.0, 3.1, 60, manual=True)


def test_a_fight_with_nothing_in_the_way_is_as_fast_as_ever():
    sim, pid, s = world(WARDEN)
    go(sim, s, body(sim, "Pluto"), k=2.0, orbit=False)
    up = V.norm(V.sub(s.pos, sim.body_pos(sim.galaxy.sector(*HOME), body(sim, "Pluto"))))
    v = sim.spawn_vex(*HOME, V.add(s.pos, V.mul(up, 20_000.0)))
    v.ref, s.frame = s.ref, V.Frame(up)
    assert sim.set_target(pid, v.id, follow=True)
    sim._step_autopilot(s)
    assert s.ap_speed > 5000.0
