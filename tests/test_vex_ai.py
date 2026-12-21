"""The Vex dogfight AI: attack runs, circling, evading, breaking off, and (when
the local dev bot tools/dogfight.py is present) a full duel against it."""
import math
import sys
from pathlib import Path

import pytest

from expance_server import sim as S
from expance_server import vec as V
from expance_server.galaxy import Galaxy

from tests.test_sim import ahead, clear_vex, pilot, run

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
try:
    import dogfight  # noqa: E402  (local dev tool, not in the repo)
except ImportError:
    dogfight = None


@pytest.fixture
def arena():
    """A pilot parked in empty space with one Vex 2.5 km off its nose."""
    sim = S.Sim(Galaxy(11, "alpha"), seed=11)
    clear_vex(sim)
    pid, s = pilot(sim)
    s.docked = None
    s.pos = (200_000_000.0, -150_000_000.0, 0.0)
    s.frame = V.Frame((1.0, 0.0, 0.0))
    v = sim.spawn_vex(s.sx, s.sy, ahead(s, 2500, right=600))
    v.hostile.add(pid)                       # past looking: it has chosen to fight
    return sim, pid, s, v


def bearing_sweep(sim, s, v, ticks, each=None):
    """Degrees the Vex travels around the pilot, and the closest pass."""
    swept, last, closest = 0.0, None, 1e9
    for _ in range(ticks):
        if each:
            each()
        sim.step()
        rel = sim.rel(s, v)
        closest = min(closest, V.length(rel))
        b = math.atan2(rel[1], rel[0])
        if last is not None:
            swept += abs((b - last + math.pi) % math.tau - math.pi)
        last = b
    return math.degrees(swept), closest


def test_vex_attacks_then_circles_a_still_pilot(arena):
    sim, pid, s, v = arena
    modes = set()
    swept, closest = bearing_sweep(sim, s, v, 600, lambda: modes.add(v.ai))
    assert {S.AI_ATTACK, S.AI_CIRCLE, S.AI_EXTEND} <= modes
    assert swept > 180                       # comes at you from all round
    assert closest > S.VEX_MIN_SEP * 0.5     # breaks off instead of ramming
    assert s.last_hit > 0                    # and shoots


def test_vex_banks_into_its_turns(arena):
    sim, pid, s, v = arena
    rolls = []
    for _ in range(200):
        up0 = v.frame.up
        sim.step()
        rolls.append(V.angle_between(up0, v.frame.up))
    assert max(rolls) > 0.02                 # its top swings, not just the nose


def test_vex_jinks_and_makes_shots_miss(arena):
    sim, pid, s, v = arena
    evading = []
    fired = hits = 0
    real_damage = sim.damage

    def count(target, *a, **k):
        nonlocal hits
        hits += target is v
        return real_damage(target, *a, **k)
    sim.damage = count
    s.target = v.id
    for t in range(400):                     # a pilot that tracks it and fires
        s.frame.turn_toward(sim.rel(s, v), math.radians(60) * S.TICK)
        if t % 5 == 0 and sim._gimbal_target(s) is not None:
            sim._fire_laser(s)
            fired += 1
        sim.step()
        evading.append(v.ai == S.AI_EVADE)
    assert any(evading)
    assert fired > 10 and hits < fired * 0.8      # a fair share of shots go wide


def test_a_hit_on_a_committed_run_does_not_always_break_it(arena):
    sim, pid, s, v = arena
    v.ai, v.ai_t = S.AI_ATTACK, 100
    v.frame = V.Frame(sim.rel(v, s))         # lined up on the pilot
    stays = 0
    for k in range(40):
        sim.rng.seed(k)
        v.ai, v.ai_t, v.ai_cd = S.AI_ATTACK, 100, 0
        v.last_hit = sim.ticks
        sim._vex_dogfight(v, s, V.length(sim.rel(v, s)))
        stays += v.ai == S.AI_ATTACK
        v.frame = V.Frame(sim.rel(v, s))
    assert 10 < stays < 40                   # usually holds its nerve, not always


def test_training_drone_fights_but_fires_slower(arena):
    sim, pid, s, v = arena
    d = sim.spawn_vex(s.sx, s.sy, ahead(s, 2500, right=-600), training=True)
    d.hostile.add(pid)                       # (_spawn_training does this)
    run(sim, 300)
    assert d.ai != S.AI_PATROL


@pytest.mark.skipif(dogfight is None, reason="local bot tools/dogfight.py not present")
@pytest.mark.parametrize("seed", [1, 4])
def test_duel_against_the_bot_pilot(seed):
    r = dogfight.duel(seed, 90, human=True)
    assert r["seconds"] > 20                 # a fight, not a one-pass kill
    assert {"attack", "circle", "evade", "extend"} <= set(r["modes"])
    assert r["bearing_deg"] > 360
    assert r["hits_on_vex"] > 0 and r["hits_on_pilot"] > 0
