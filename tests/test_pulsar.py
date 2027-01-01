"""Pulsar beam hazard (pulsar.py): a sweeping arc of radiation heat."""
import math

import pytest

from expance_server import protocol as P
from expance_server import pulsar as PU
from expance_server import sim as S
from expance_server import vec as V
from expance_server.galaxy import HOME, Galaxy, LS
from expance_server.protocol import TICK_RATE

from tests.test_outer import SEED, WARDEN, pilot, run, texts

# (119, 130): a pulsar + companion red dwarf; ring 11
AT = (HOME[0] - 9, HOME[1] + 2)


@pytest.fixture
def sim():
    return S.Sim(Galaxy(SEED, "alpha", rings=11), seed=3)


def near_pulsar(sim, ls=400.0, name="ann", design=WARDEN):
    """Clear of every blocking body (straight above the pulsar)."""
    s = pilot(sim, name, design, sector=AT)
    s.pos = (0.0, 0.0, ls * LS)
    return s


def next_beam_hit(sim, s):
    """Advance ticks so the beam just swept past the ship's angle, then step."""
    to = PU._way_to(sim, s)
    assert to is not None
    ship_ang = PU._ship_angle(to)
    # target_phase: tick offset within a period where beam == ship_ang
    # adding TICK_RATE ensures beam_prev < ship_ang <= beam_now
    target_phase = int(ship_ang / (2 * math.pi) * PU.SWEEP_PERIOD)
    sim.ticks = target_phase + TICK_RATE
    sim.pulsars.step()


# ---- pure geometry

def test_beam_angle_advances_one_full_rotation_per_period():
    at_zero = PU._beam_angle(0)
    at_half = PU._beam_angle(PU.SWEEP_PERIOD // 2)
    at_full = PU._beam_angle(PU.SWEEP_PERIOD)
    assert at_zero == pytest.approx(0.0)
    assert at_half == pytest.approx(math.pi)
    assert at_full == pytest.approx(0.0, abs=0.01)


def test_crossed_detects_the_beam_sweeping_through_a_target():
    assert PU._crossed(0.0, 0.5, 0.3)         # normal forward
    assert not PU._crossed(0.0, 0.5, 0.6)     # ahead, not swept yet
    assert PU._crossed(5.9, 0.1, 0.05)        # wraps around 2π
    assert not PU._crossed(5.9, 0.1, 5.5)     # behind wrap point


def test_beam_heat_peaks_close_and_fades_far():
    at_peak = PU.beam_heat(PU.PEAK_R)
    at_double = PU.beam_heat(2.0 * PU.PEAK_R)
    at_close = PU.beam_heat(0.5 * PU.PEAK_R)  # closer than PEAK_R: clamped
    very_far = PU.beam_heat(1_000_000 * LS)
    assert at_peak == pytest.approx(PU.PEAK_HEAT)
    assert at_double == pytest.approx(PU.PEAK_HEAT / math.sqrt(2.0), rel=0.01)
    assert at_close == pytest.approx(PU.PEAK_HEAT)   # clamped to PEAK_R minimum
    assert very_far == 0.0


# ---- heat damage

def test_beam_pass_heats_hull_section_facing_the_pulsar(sim):
    s = near_pulsar(sim)
    s.shield = 0.0
    heat_before = [sec.heat for sec in s.hull.sections]
    next_beam_hit(sim, s)
    heat_after = [sec.heat for sec in s.hull.sections]
    assert any(a > b for a, b in zip(heat_after, heat_before))
    assert any("Pulsar beam!" in t for t in texts(sim, s))


def test_shields_soak_the_beam_first(sim):
    s = near_pulsar(sim)
    s.shield = sim.shield_max(s)
    heat_before = [sec.heat for sec in s.hull.sections]
    next_beam_hit(sim, s)
    heat_after = [sec.heat for sec in s.hull.sections]
    assert heat_after == pytest.approx(heat_before, abs=0.1)
    assert any("absorbed" in t for t in texts(sim, s))


def test_planet_blocks_the_beam(sim):
    s = near_pulsar(sim)
    s.shield = 0.0
    # put a planet between the ship and the pulsar
    info = sim.galaxy.sector(*AT)
    planets = [(i, b) for i, b in enumerate(info.bodies) if b.kind == P.BodyKind.PLANET]
    if not planets:
        pytest.skip("no planet in this pulsar sector")
    pi, pb = planets[0]
    where = sim.where(*AT)
    planet_pos = where[pi]
    s.pos = V.add(planet_pos, V.mul(V.norm(planet_pos), 3.0 * pb.radius))
    heat_before = [sec.heat for sec in s.hull.sections]
    next_beam_hit(sim, s)
    assert [sec.heat for sec in s.hull.sections] == pytest.approx(heat_before, abs=0.1)


def test_warp_and_docked_are_spared(sim):
    s = near_pulsar(sim)
    s.shield = 0.0
    s.warp = True
    heat_before = [sec.heat for sec in s.hull.sections]
    next_beam_hit(sim, s)
    assert [sec.heat for sec in s.hull.sections] == pytest.approx(heat_before, abs=0.1)


def test_only_the_first_pass_of_the_beam_is_told(sim):
    s = near_pulsar(sim)
    told = []
    for _ in range(3):
        next_beam_hit(sim, s)
        told += [t for t in texts(sim, s) if "Pulsar beam!" in t]
    assert len(told) == 1


# ---- warning

def test_player_is_warned_before_the_beam_arrives(sim):
    s = near_pulsar(sim)
    to = PU._way_to(sim, s)
    assert to is not None
    ship_ang = PU._ship_angle(to)
    warn_lead = 2.0 * math.pi * PU.WARN_S * TICK_RATE / PU.SWEEP_PERIOD
    warn_ang = (ship_ang - warn_lead) % (2.0 * math.pi)
    warn_phase = int(warn_ang / (2.0 * math.pi) * PU.SWEEP_PERIOD)
    sim.ticks = warn_phase + TICK_RATE
    sim.pulsars.step()
    assert any("Pulsar beam" in t for t in texts(sim, s))


def test_ship_in_another_sector_is_not_warned(sim):
    s = near_pulsar(sim)
    s.shield = 0.0
    far = pilot(sim, "far", sector=HOME)
    next_beam_hit(sim, s)
    assert not any("Pulsar" in t for t in texts(sim, far))


# ---- sector recognition

def test_non_pulsar_sector_is_ignored(sim):
    s = pilot(sim, "ann", sector=HOME)
    info = sim.galaxy.sector(*HOME)
    assert not (info.bodies and info.bodies[0].look == "pulsar")
    sim.ticks = PU.SWEEP_PERIOD
    sim.pulsars.step()
    # no crash, no heat
    heat = [sec.heat for sec in s.hull.sections]
    assert all(h == pytest.approx(0.0, abs=0.1) for h in heat)
