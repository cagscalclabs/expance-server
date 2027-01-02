"""Falling into a black hole: what the pilot sees and is told, past the horizon and at the end."""
import dataclasses
import math

import numpy as np
import pytest

from expance_server import blackhole as BH
from expance_server import fx as FX
from expance_server import galaxy as G
from expance_server import physics as PH
from expance_server import protocol as P
from expance_server import sim as S
from expance_server import vec as V
from expance_server.galaxy import Galaxy, singular_sector

from tests.test_outer import WARDEN, pilot, texts

SEED = 18                                                     # its first ring's hole is a supermassive one
AT = singular_sector(SEED, 1)
DRAWN = 520.0


@pytest.fixture
def sim():
    sim = S.Sim(Galaxy(SEED, "alpha", rings=1), seed=3)
    info = sim.galaxy.sector(*AT)
    assert info.bodies[0].mass > G.SUPERMASSIVE * PH.M_SUN
    bare = dataclasses.replace(info.bodies[0], look="hole 00", lum=0.0)
    sim.galaxy.replace_sector(*AT, dataclasses.replace(info, bodies=(bare, *info.bodies[1:])))
    return sim


def put(sim, s, x, turn=0.0, falling=True):
    """x horizon radii out, `turn` degrees off facing it, at a faller's speed."""
    b, w = sim.galaxy.sector(*AT).bodies[0], sim.where(*AT)[0]
    s.pos = V.add(w, (x * b.radius, 0.0, 0.0))
    s.frame = V.Frame((-1.0, 0.0, 0.0))
    s.frame.yaw(math.radians(turn))
    s.set_speed = 0.0
    s.vel = s.fall = (-3e8 * x ** -0.5, 0.0, 0.0) if falling else V.ZERO


def fall(sim, s, seconds=30):
    for _ in range(S.ticks(seconds)):
        sim.step()
        if s.destroyed:
            return
    raise AssertionError("still falling")


def test_the_hole_fills_what_it_should():
    for x, deg in ((3, 24.2), (1.5, 35.3), (1, 42.1), (0.5, 53.3), (0.1, 72.3)):
        assert math.degrees(BH.half_angle(x)) == pytest.approx(deg, abs=0.1)
    seen = [BH.shown_half_angle(x, 1.0, DRAWN) for x in np.geomspace(0.01, 1e5, 400)]
    assert seen == sorted(seen, reverse=True) and seen[0] < math.pi / 2


def test_light_from_behind_reddens_and_the_sky_keeps_off_the_hole():
    assert BH.shift(math.pi, BH.river(1.0)) == pytest.approx(0.5)
    for x in (100, 3, 1, 0.1):
        half, v = BH.shown_half_angle(x, 1.0, DRAWN), BH.river(x)
        a = BH.bend(np.linspace(0, math.pi, 50), half, v)
        assert a[0] == pytest.approx(half) and a[-1] == pytest.approx(math.pi) and (np.diff(a) >= 0).all()


@pytest.mark.parametrize("x", [700, 500, 50, 3, 1.01, 0.9, 0.3])
def test_the_hole_never_vanishes_and_nothing_shows_through_it(sim, x):
    s = pilot(sim, "ann", WARDEN, sector=AT)
    put(sim, s, x)
    hole = sim._hole_view(s)
    view = sim.view_msg(s.id, 1)
    assert hole.fills == (x < 500)
    slot = sim.players[s.id].sprites.by_obj.get(("body", *AT, 0))
    assert slot is not None and any(p.op == P.Op.SPRITE and p.args[0] == slot for p in view.prims)
    where = sim.where(*AT)
    for i in range(1, len(where)):
        way, _ = hole.bend(sim.rel_to(s, *AT, where[i]))
        assert V.angle_between(way, hole.dir_world) >= hole.half - 1e-6


def test_the_pilot_is_told_once_and_then_left_alone(sim):
    s = pilot(sim, "ann", WARDEN, sector=AT)
    put(sim, s, 1.5)
    while not s.inside:
        sim.step()
    told = texts(sim, s)
    assert sum("Event horizon crossed" in t for t in told) == 1
    fall(sim, s)
    after = texts(sim, s)
    assert not any(w in t for t in after for w in ("Slow down", "Pull away", "pulls you in", "Event horizon"))


def test_the_fall_takes_the_time_it_takes(sim):
    s = pilot(sim, "ann", WARDEN, sector=AT)
    put(sim, s, 1.0)
    t = sim.ticks
    fall(sim, s)
    b = sim.galaxy.sector(*AT).bodies[0]
    assert (sim.ticks - t) * S.TICK == pytest.approx(2 / 3 * b.radius / PH.C, abs=0.2)


def test_however_big_the_hole_its_centre_has_a_ship_in_seconds(sim):
    s = pilot(sim, "ann", WARDEN, sector=AT)
    info = sim.galaxy.sector(*AT)
    huge = dataclasses.replace(info.bodies[0], mass=1e4 * info.bodies[0].mass, radius=1e4 * info.bodies[0].radius)
    sim.galaxy.replace_sector(*AT, dataclasses.replace(info, bodies=(huge,)))
    s.inside = max(1, sim.ticks)
    s.pos = V.add(sim.where(*AT)[0], (0.9 * huge.radius, 0.0, 0.0))
    for _ in range(S.INSIDE_MAX + 2):
        sim._tides(s, sim.galaxy.sector(*AT))
        sim.ticks += 1
        if s.destroyed:
            break
    assert s.claimed and sim.ticks - s.inside <= S.INSIDE_MAX + 1


def test_claimed_it_fades_from_red_to_black_with_no_explosion(sim):
    s = pilot(sim, "ann", WARDEN, sector=AT)
    put(sim, s, 0.5)
    sim._crash(s, 0)
    assert s.destroyed and not any(e.kind == FX.DEATH for e in sim.effects)
    assert sim.status_msg(s.id).orders & P.Orders.CLAIMED
    seen = []
    while s.destroyed:
        view = sim.view_msg(s.id, 1)
        assert not view.prims
        seen.append(view.glow.ambient)
        sim.step()
    assert max(c[0] for c in seen[: len(seen) // 3]) > 100 and seen[-1] == (0, 0, 0)
    assert not s.claimed and not sim.status_msg(s.id).orders & P.Orders.CLAIMED       # a new ship


def test_torn_apart_first_it_explodes_like_any_other(sim):
    s = pilot(sim, "ann", WARDEN, sector=AT)
    put(sim, s, 0.5)
    s.hull.cause, s.hull.dead = "torn apart", True
    sim._destroy(s, 0)
    assert any(e.kind == FX.DEATH for e in sim.effects) and not sim.status_msg(s.id).orders & P.Orders.CLAIMED


def test_the_halo_keeps_its_room_among_many_bodies(sim):
    """(More round bodies than room was held for used to give away the halo's.)"""
    s = pilot(sim, "ann", WARDEN, sector=AT)
    info = sim.galaxy.sector(*AT)
    sim.galaxy.replace_sector(*AT, dataclasses.replace(
        info, bodies=(dataclasses.replace(info.bodies[0], look="hole 31"), *info.bodies[1:])))
    put(sim, s, 3000)
    for _ in range(12):
        sim.players[s.id].sprites.take_messages()
        view = sim.view_msg(s.id, 1)
    slot = sim.players[s.id].sprites.by_obj[("halo",)]
    assert any(p.op == P.Op.SPRITE and p.args[0] == slot for p in view.prims)
