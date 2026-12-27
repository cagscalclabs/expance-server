"""Stars: their classes (galaxy.STAR_TEMPS, ODD_STARS), colours and light (defaults.STARS, glow.py)."""
import json
import math

import pytest

from expance_server import defaults as D
from expance_server import galaxy as G
from expance_server import glow as GL
from expance_server import physics as PH
from expance_server import sim as S
from expance_server import vec as V
from expance_server.growth import World
from expance_server.protocol import BODY_NAME_MAX, BodyKind

from tests.test_outer import pilot

HOME = G.HOME


def star(look, km=None):
    if look in G.ODD_STARS:
        return G._lit(G.SBody(BodyKind.STAR, (0.0, 0.0, 0.0), (km or G.ODD_STARS[look].size[0]) * 1e3, look=look))
    return G._lit(G.SBody(BodyKind.STAR, (0.0, 0.0, 0.0), km * 1e3))


def stars(g, rings=9):
    for r in range(1, rings + 1):
        for x, y in G.ring_cells(r):
            for b in g.sector(x, y).bodies:
                if b.kind == BodyKind.STAR:
                    yield r, b


def test_a_stars_colour_is_its_heat():
    got = [star("", km).look for km in (200_000, 450_000, 696_000, 900_000, 1_400_000)]
    assert got == ["red", "orange", "yellow", "white", "blue"]
    sun = PH.star_temperature(PH.R_SUN, PH.L_SUN)
    assert sun == pytest.approx(5772) and PH.radiance(PH.R_SUN, sun) == pytest.approx(PH.L_SUN)
    assert G.Galaxy(7470, "alpha").sector(*HOME).bodies[0].look == "yellow"


def test_every_look_has_a_name_that_fits_and_a_colour():
    assert set(G.STAR_NAMES) == set(D.STARS) == {k for _, k in G.STAR_TEMPS} | set(G.ODD_STARS)
    assert all(len(n) <= BODY_NAME_MAX for n in G.STAR_NAMES.values())
    r, b = D.STARS["red"].rgb, D.STARS["blue"].rgb
    assert r[0] > 2 * r[2] and b[2] > b[0]


def test_a_map_has_every_kind_and_all_planets_out_of_the_heat():
    g = G.Galaxy(7470, "alpha", rings=9, systems_from=10)
    assert {b.look for _, b in stars(g)} == set(D.STARS) - {"pulsar"}
    for x in range(-9, 10):
        for y in range(-9, 10):
            bodies = g.sector(HOME[0] + x, HOME[1] + y).bodies
            for b in bodies:
                if (x or y) and b.parent == 0 and bodies[0].kind == BodyKind.STAR:
                    assert b.dist > PH.hot_radius(bodies[0].lum)


def test_an_old_map_keeps_its_stars(tmp_path):
    """Rings open before there were odd stars get none; the next ones do."""
    path = tmp_path / "world.json"
    path.write_text(json.dumps({"v": 1, "born": 0, "rings": 5, "seeds": [1, 2, 3, 4, 5], "asked": 6}))
    for _ in range(2):                          # (and after a restart)
        w = World(str(path))
        assert (w.rings, w.odd_from) == (6, 6)
    g = G.Galaxy(7470, "alpha", rings=6, seeds=tuple(w.seeds[:5]) + (6,), odd_from=w.odd_from,
                 magnetar_from=w.magnetar_from, systems_from=w.systems_from + 1)
    odd = {r for r, b in stars(g, 6) if b.look in G.ODD_STARS}
    assert odd == {6}
    assert World(str(tmp_path / "new.json")).odd_from == 1


def test_an_old_ring_differs_in_nothing_but_look_and_name():
    """Same size, heat and pull as before: no ship or station there wakes up in a fire."""
    for r, b in stars(G.Galaxy(7470, "alpha", rings=3, odd_from=4, magnetar_from=4, systems_from=4), 3):
        assert b.mass == PH.star_mass(b.radius) and b.lum == PH.star_luminosity(b.mass)


def test_the_light_has_the_stars_colour():
    sim = S.Sim(G.Galaxy(7470, "alpha", rings=9, systems_from=10))
    s = pilot(sim, "Ace", sector=HOME)
    seen = {}
    for x in range(-9, 10):
        for y in range(-9, 10):
            info = sim.galaxy.sector(HOME[0] + x, HOME[1] + y)
            if info.bodies and info.bodies[0].kind == BodyKind.STAR and info.bodies[0].look not in seen:
                b = info.bodies[0]
                d = max(math.sqrt(b.lum / (4 * math.pi * 60 * PH.SOLAR_CONSTANT)), 1.5 * b.radius)
                s.sx, s.sy, s.pos = info.sx, info.sy, V.add(b.pos, (d, 0.0, 0.0))
                seen[b.look] = GL.starlight(sim, s)[1:]
    assert set(seen) == set(D.STARS) - {"pulsar"}      # (systems.py's)
    for look in ("red", "orange", "red giant"):
        assert seen[look][0][0] > 1.2 * seen[look][0][2], look
    for look in ("blue", "blue giant", "white dwarf"):
        assert seen[look][0][2] > seen[look][0][0], look
    assert D.planet(3, "terran", "red").tex[..., 2].mean() < D.planet(3, "terran").tex[..., 2].mean()
    assert D.planet(3, "terran", "yellow").name == D.planet(3, "terran").name
