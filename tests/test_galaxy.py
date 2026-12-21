import math

from expance_server.galaxy import (GARRISON_MIN_LS, HOME, LS, SECTOR_HALF, Galaxy, Rng,
                                   block_station, generate_sector, mix32)
from expance_server.protocol import FIX_ONE, GALAXY_SIZE, MAX_BODIES, BodyKind


def test_deterministic_and_lazy():
    a, b = Galaxy(1234), Galaxy(1234)
    assert not a.sectors
    assert a.sector(3, 200) == b.sector(3, 200)
    assert list(a.sectors) == [(3, 200)]


def test_seed_changes_layout():
    assert Galaxy(1).sector(*HOME) != Galaxy(2).sector(*HOME)


def test_known_values_are_stable():
    # Pin the PRNG so accidental changes to generation are caught.
    r = Rng(1)
    assert [r.next() for _ in range(3)] == [270369, 67634689, 2647435461]
    assert mix32(0) == mix32(0) and mix32(1, 2) != mix32(2, 1)


def test_bounds_and_limits():
    g = Galaxy(7470)
    for sx, sy in [(0, 0), (255, 255), (128, 128), (17, 240), (200, 3)]:
        s = g.sector(sx, sy)
        assert (s.sx, s.sy) == (sx, sy) and 0 <= s.seed16 <= 0xFFFF
        assert len(s.bodies) <= MAX_BODIES
        for b in s.bodies:
            assert b.kind in set(BodyKind)
            assert all(abs(c) < SECTOR_HALF for c in b.pos)
            w = b.wire()
            assert all(-0x80000000 <= c <= 0x7FFFFFFF for c in (w.x, w.y, w.z))
            assert 1 <= w.radius_km <= 0xFFFFFFFF
            assert abs(w.x / FIX_ONE - b.pos[0] / LS) < 1e-4


def test_home_layout():
    for seed in (0, 1, 7470, 0xFFFFFFFF):
        info = Galaxy(seed).sector(*HOME)
        assert info.stations() and info.count(BodyKind.STAR) == 1
        (g,) = info.garrisons
        st = info.stations()[0][1]
        d = math.dist(g.pos, st.pos) / LS
        assert GARRISON_MIN_LS <= d <= 400          # a short warp from the dock
        # a station hangs in high orbit of its planet
        planets = [b for b in info.bodies if b.kind == BodyKind.PLANET]
        host = min(planets, key=lambda p: math.dist(p.pos, st.pos))
        assert abs(math.dist(host.pos, st.pos) - host.radius * 3) < 1.0


def test_every_block_has_a_station():
    for seed in (0, 7470):
        g = Galaxy(seed)
        for by in range(0, GALAXY_SIZE, 16):
            for bx in range(0, GALAXY_SIZE, 20):
                sx, sy = block_station(seed, bx, by)
                assert bx // 4 * 4 <= sx < bx // 4 * 4 + 4
                assert g.sector(sx, sy).stations()


def test_garrisons_keep_away_from_stations():
    g = Galaxy(7470)
    total = 0
    for sy in range(120, 136):
        for sx in range(120, 136):
            info = g.sector(sx, sy)
            stations = [b.pos for b in info.bodies if b.kind == BodyKind.STATION]
            for gar in info.garrisons:
                total += gar.count
                assert all(math.dist(gar.pos, s) >= GARRISON_MIN_LS * LS for s in stations)
                assert info.bodies[gar.body].kind in (BodyKind.PLANET, BodyKind.ASTEROIDS)
    assert total > 20


def test_nearest_station():
    g = Galaxy(7470)
    info, idx, body = g.nearest_station(*HOME)
    assert (info.sx, info.sy) == HOME
    assert info.bodies[idx] == body and body.kind == BodyKind.STATION
    info, _, _ = g.nearest_station(0, 0)
    assert max(info.sx, info.sy) <= 8


def test_generate_is_pure():
    assert generate_sector(5, 9, 9) == generate_sector(5, 9, 9)
