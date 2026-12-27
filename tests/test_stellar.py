"""Solar flares from ordinary stars (stellar.py)."""
import pytest

from expance_server import protocol as P
from expance_server import stellar as ST
from expance_server import sim as S
from expance_server import vec as V
from expance_server.galaxy import HOME, Galaxy, LS
from expance_server.protocol import TICK_RATE

from tests.test_outer import SEED, WARDEN, pilot, run, texts

# (124, 128): orange star in ring 1 with seed=7470
AT = (HOME[0] - 4, HOME[1])


@pytest.fixture
def sim():
    return S.Sim(Galaxy(SEED, "alpha", rings=5), seed=3)


def near_star(sim, ls=400.0, name="ann"):
    s = pilot(sim, name, WARDEN, sector=AT)
    s.pos = (0.0, 0.0, ls * LS)
    return s


def trigger_flare(sim, s, bi=0):
    """Advance ticks to exactly the flare tick for body bi and step."""
    info = sim.galaxy.sector(s.sx, s.sy)
    b = info.bodies[bi]
    period, _, _ = ST.FLARES[b.look]
    offset = ST._offset(info.seed16, bi, period)
    # did_flare is True when (now - offset) % period == 0
    sim.ticks = offset + period
    sim.stellar.step()


# ---- pure timing

def test_did_flare_fires_once_per_period():
    period = ST.FLARES["orange"][0]
    seed16, bi = 42, 0
    offset = ST._offset(seed16, bi, period)
    # exactly at the boundary
    at = offset + period
    assert ST.did_flare(at, seed16, bi, period)
    assert not ST.did_flare(at - TICK_RATE, seed16, bi, period)
    assert not ST.did_flare(at + TICK_RATE, seed16, bi, period)


def test_will_warn_fires_warn_s_before_flare():
    period = ST.FLARES["yellow"][0]
    seed16, bi = 99, 0
    offset = ST._offset(seed16, bi, period)
    warn_lead = ST.WARN_S * TICK_RATE
    # will_warn fires when (now + lead - offset) % period == 0
    at = offset + period - warn_lead
    assert ST.will_warn(at, seed16, bi, period)
    assert not ST.will_warn(at - TICK_RATE, seed16, bi, period)


def test_flare_heat_peaks_close_and_fades_far():
    import math
    _, peak, peak_r = ST.FLARES["blue"]
    assert ST.flare_heat("blue", peak_r) == pytest.approx(peak)
    assert ST.flare_heat("blue", 2 * peak_r) == pytest.approx(peak / math.sqrt(2.0), rel=0.01)
    assert ST.flare_heat("blue", 1_000_000 * LS) == 0.0
    assert ST.flare_heat("pulsar", 100 * LS) == 0.0   # pulsars not in table


# ---- heat damage

def test_flare_heats_hull_section_facing_the_star(sim):
    s = near_star(sim)
    s.shield = 0.0
    heat_before = [sec.heat for sec in s.hull.sections]
    trigger_flare(sim, s)
    heat_after = [sec.heat for sec in s.hull.sections]
    assert any(a > b for a, b in zip(heat_after, heat_before))
    assert any("Solar flare" in t for t in texts(sim, s))


def test_shields_absorb_the_flare(sim):
    s = near_star(sim)
    s.shield = sim.shield_max(s)
    heat_before = [sec.heat for sec in s.hull.sections]
    trigger_flare(sim, s)
    heat_after = [sec.heat for sec in s.hull.sections]
    assert heat_after == pytest.approx(heat_before, abs=0.1)
    assert any("absorbed" in t for t in texts(sim, s))


def test_planet_blocks_flare(sim):
    s = near_star(sim)
    s.shield = 0.0
    info = sim.galaxy.sector(*AT)
    planets = [(i, b) for i, b in enumerate(info.bodies) if b.kind == P.BodyKind.PLANET]
    if not planets:
        pytest.skip("no planet in this sector")
    pi, pb = planets[0]
    # set ticks to the flare tick first so where() gives the planet's position then
    b0 = info.bodies[0]
    period, _, _ = ST.FLARES[b0.look]
    offset = ST._offset(info.seed16, 0, period)
    sim.ticks = offset + period
    where = sim.where(*AT)
    # put ship in the planet's shadow as seen from the star (body 0)
    star_to_planet = V.norm(V.sub(where[pi], where[0]))
    s.pos = V.add(where[pi], V.mul(star_to_planet, 3.0 * pb.radius))
    heat_before = [sec.heat for sec in s.hull.sections]
    sim.stellar.step()   # already at the right tick
    assert [sec.heat for sec in s.hull.sections] == pytest.approx(heat_before, abs=0.1)


def test_warp_is_spared(sim):
    s = near_star(sim)
    s.shield = 0.0
    s.warp = True
    heat_before = [sec.heat for sec in s.hull.sections]
    trigger_flare(sim, s)
    assert [sec.heat for sec in s.hull.sections] == pytest.approx(heat_before, abs=0.1)


# ---- warning

def test_player_warned_before_flare(sim):
    s = near_star(sim)
    info = sim.galaxy.sector(*AT)
    b = info.bodies[0]
    period, _, _ = ST.FLARES[b.look]
    offset = ST._offset(info.seed16, 0, period)
    warn_lead = ST.WARN_S * TICK_RATE
    sim.ticks = offset + period - warn_lead
    sim.stellar.step()
    assert any("Solar flare" in t for t in texts(sim, s))


def test_ship_in_another_sector_not_warned(sim):
    s = near_star(sim)
    far = pilot(sim, "far", sector=HOME)
    trigger_flare(sim, s)
    assert not any("Solar flare" in t for t in texts(sim, far))
