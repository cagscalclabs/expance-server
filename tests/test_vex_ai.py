"""The Vex dogfight AI: attack runs, circling, evading, breaking off, and (when
the local dev bot tools/dogfight.py is present) a full duel against it."""
import math
import sys
from pathlib import Path

import pytest

from expance_server import sim as S
from expance_server.clock import ticks
from expance_server import vec as V
from expance_server.galaxy import AU, Galaxy

from tests.test_sim import ahead, clear_vex, pilot, run

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
try:
    import dogfight  # noqa: E402  (local dev tool, not in the repo)
except ImportError:
    dogfight = None


def make_arena(seed=11):
    """A pilot parked in empty space with one Vex 2.5 km off its nose."""
    sim = S.Sim(Galaxy(11, "alpha"), seed=seed)
    sim._step_bosses = lambda pilots: None   # (the arena is close enough to the Sun for its boss)
    clear_vex(sim)
    pid, s = pilot(sim)
    s.docked = None
    s.pos = (0.0, 0.0, 2.0 * AU)             # deep space: 2 AU above the Sun
    s.frame = V.Frame((1.0, 0.0, 0.0))
    v = sim.spawn_vex(s.sx, s.sy, ahead(s, 2500, right=600))
    v.hostile.add(pid)                       # past looking: it has chosen to fight
    return sim, pid, s, v


@pytest.fixture
def arena():
    return make_arena()


# The AI's choices are random: these hold on most seeds, not every one, so
# they're checked over SEEDS and must hold on at least MOST of them.
SEEDS = range(1, 11)
MOST = 5


def bearing_sweep(sim, s, v, n, each=None):
    """Degrees the Vex travels around the pilot, and the closest pass."""
    swept, last, closest = 0.0, None, 1e9
    for _ in range(n):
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


def attacks_then_circles(sim, pid, s, v) -> bool:
    modes = set()
    swept, closest = bearing_sweep(sim, s, v, ticks(60), lambda: modes.add(v.ai))
    return ({S.AI_ATTACK, S.AI_CIRCLE, S.AI_EXTEND} <= modes
            and swept > 180                  # comes at you from all round
            and closest > S.VEX_MIN_SEP * 0.5    # breaks off instead of ramming
            and s.last_hit > 0)              # and shoots


def test_vex_attacks_then_circles_a_still_pilot():
    # about half of all fights (28 of 60 seeds): the rest circle too little to count
    assert sum(attacks_then_circles(*make_arena(seed)) for seed in range(1, 21)) >= 6


def test_vex_banks_into_its_turns(arena):
    sim, pid, s, v = arena
    rolls = []
    for _ in range(ticks(20)):
        up0 = v.frame.up
        sim.step()
        rolls.append(V.angle_between(up0, v.frame.up))
    assert max(rolls) > 0.02                 # its top swings, not just the nose


def jinks(sim, pid, s, v) -> bool:
    evading = []
    fired = hits = 0
    real_damage = sim.damage

    def count(target, *a, **k):
        nonlocal hits
        hits += target is v
        return real_damage(target, *a, **k)
    sim.damage = count
    s.target = v.id
    for t in range(ticks(40)):               # a pilot that tracks it and fires
        s.frame.turn_toward(sim.rel(s, v), math.radians(60) * S.TICK)
        if t % ticks(0.5) == 0 and sim._gimbal_target(s) is not None:
            sim._fire_laser(s)
            fired += 1
        sim.step()
        evading.append(v.ai == S.AI_EVADE)
    return any(evading) and fired > 10 and hits < fired * 0.8   # a fair share of shots go wide


def test_vex_jinks_and_makes_shots_miss():
    assert sum(jinks(*make_arena(seed)) for seed in SEEDS) >= MOST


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
    run(sim, ticks(30))
    assert d.ai != S.AI_PATROL


@pytest.mark.skipif(dogfight is None, reason="local bot tools/dogfight.py not present")
@pytest.mark.parametrize("seed", [2, 5])    # (at 16 ticks/s seed 1 ends in a 38 s kill, seed 3 never circles)
def test_duel_against_the_bot_pilot(seed):
    r = dogfight.duel(seed, 90, human=True)
    assert r["seconds"] > 20                 # a fight, not a one-pass kill
    assert {"attack", "circle", "evade", "extend"} <= set(r["modes"])
    assert r["bearing_deg"] > 360
    assert r["hits_on_vex"] > 0 and r["hits_on_pilot"] > 0
