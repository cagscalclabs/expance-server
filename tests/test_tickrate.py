"""The dynamic tick rate: a server under load runs fewer ticks a second
(16, 14, 12, 10), each covering more game time, so the game itself keeps
real time: ships fly as far, weapons fire as often, timers run as long."""
import pytest

from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import session as SS
from expance_server import vec as V
from expance_server.clock import TICK_RATE, ticks
from expance_server.galaxy import Galaxy

from tests.test_sim import ahead, clear_vex, pilot

WARDEN = SH.TEMPLATES[3].design


def world(rate):
    sim = S.Sim(Galaxy(7470), seed=4)
    clear_vex(sim)
    sim.set_rate(rate)
    return sim


def run_for(sim, seconds):
    """Steps for `seconds` of real time at the sim's rate."""
    for _ in range(round(seconds * sim.rate)):
        sim.step()


@pytest.mark.parametrize("rate", [14, 12, 10])
def test_the_game_clock_keeps_real_time(rate):
    sim = world(rate)
    run_for(sim, 10)
    assert sim.ticks == 10 * TICK_RATE
    steps = [0]
    sim2 = world(rate)
    for _ in range(rate):
        t0 = sim2.ticks
        sim2.step()
        steps.append(sim2.ticks - t0)
        assert sim2.dt == pytest.approx(steps[-1] / TICK_RATE)
    assert set(steps[1:]) <= {1, 2} and sum(steps) == TICK_RATE


@pytest.mark.parametrize("rate", [14, 10])
def test_a_ship_flies_as_far_at_any_rate(rate):
    out = []
    for r in (TICK_RATE, rate):
        sim = world(r)
        pid, s = pilot(sim, WARDEN)
        s.docked = None
        s.set_speed = 2000.0
        p0 = s.pos
        run_for(sim, 6)
        out.append((V.dist(s.pos, p0), s.speed))
    (d16, v16), (d, v) = out
    assert v == pytest.approx(v16, rel=0.02)
    assert d == pytest.approx(d16, rel=0.03)


@pytest.mark.parametrize("rate", [12, 10])
def test_weapons_fire_as_often_at_any_rate(rate):
    shots = []
    for r in (TICK_RATE, rate):
        sim = world(r)
        pid, s = pilot(sim, WARDEN)
        s.docked = None
        v = sim.spawn_vex(s.sx, s.sy, ahead(s, 1500))
        v.awake = False
        sim.set_target(pid, v.id)
        for _ in range(round(5 * r)):
            s.controls = P.Controls.FIRE
            sim.step()
        shots.append(sim.players[pid].combat["shots"])
    assert shots[1] == pytest.approx(shots[0], rel=0.2, abs=1)


@pytest.mark.parametrize("rate", [14, 10])
def test_timers_run_as_long_at_any_rate(rate):
    for r in (TICK_RATE, rate):
        sim = world(r)
        pid, s = pilot(sim, WARDEN)
        s.docked = None
        s.destroyed_ticks = ticks(3.0)          # (as if just destroyed)
        steps = 0
        while s.destroyed_ticks and steps < 1000:
            sim.step()
            steps += 1
        assert steps / r == pytest.approx(3.0, abs=1.5 / r)


def test_chances_per_step_match_per_second():
    sim = world(10)
    sim.n = 2
    p = 0.1
    assert sim.per_step(p) == pytest.approx(1 - 0.9 ** 2)
    sim.n = 1
    assert sim.per_step(p) == p
    assert sim.per_step(1.0) == 1.0


def test_every_fires_once_a_period_at_any_rate():
    for rate in (16, 14, 12, 10):
        sim = world(rate)
        hits = 0
        for _ in range(rate * 10):
            sim.step()
            hits += sim.every(ticks(1.0))
        assert hits == 10


class FakeSim:
    def __init__(self):
        self.rate = TICK_RATE

    def set_rate(self, r):
        self.rate = r


def controller():
    gs = SS.GameServer.__new__(SS.GameServer)
    gs.dynamic_rate = True
    gs.base_interval = gs.tick_interval = 1.0 / TICK_RATE
    gs.rate = TICK_RATE
    gs.work_avg = 0.0
    gs.rate_changed = gs.calm_since = gs.overload_logged = None
    gs.sim = FakeSim()
    gs.sessions = set()
    return gs


def test_the_rate_steps_down_under_load_and_back_with_hysteresis(caplog):
    gs = controller()
    now = 0.0
    seen = []
    while now < 60:                    # 95 ms of work a tick: struggling even at 10 a second
        gs.track_rate(0.095, now)
        seen.append(gs.rate)
        now += gs.tick_interval
    assert gs.rate == 10 and gs.sim.rate == 10
    assert [r for i, r in enumerate(seen) if i == 0 or seen[i - 1] != r] == [16, 14, 12, 10]
    assert gs.tick_interval == pytest.approx(0.1)
    warnings = [r for r in caplog.records if "struggling" in r.getMessage()]
    assert len(warnings) == 3 and all(r.levelname == "WARNING" for r in warnings)
    assert any(r.levelname == "ERROR" and "overloaded" in r.getMessage()
               for r in caplog.records)
    # 48 ms: 58 % of 12's 83 ms interval (under RATE_RECOVER: up to 12), but
    # 67 % of 14's 71 ms (over it): it stays at 12
    t_end = now + 120
    while now < t_end:
        gs.track_rate(0.048, now)
        now += gs.tick_interval
    assert gs.rate == 12
    while now < t_end + 120:                             # light: all the way back
        gs.track_rate(0.005, now)
        now += gs.tick_interval
    assert gs.rate == 16 and gs.tick_interval == pytest.approx(1 / 16)


def test_a_brief_spike_does_not_drop_the_rate():
    gs = controller()
    now = 0.0
    for k in range(200):
        gs.track_rate(0.2 if k == 50 else 0.01, now)
        now += gs.tick_interval
    assert gs.rate == TICK_RATE
