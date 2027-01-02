"""The picture of a black hole: the light's paths, and a sprite that melts into what is behind it."""
import math

import numpy as np
import pytest

from expance_server import blackhole as BH
from expance_server import defaults as D
from expance_server import protocol as P
from expance_server import raster as R
from expance_server import vec as V
from expance_server import view as VW
from expance_server.sprites import MAX_SPRITE_BYTES, SpriteCache

FULL = D.hole_kind("hole 31")


def picture(r=60, tilt=8, roll=0, kind=FULL):
    px = VW.HOLE_PX if tilt <= 16 else VW.HOLE_PX_OPEN
    return R.blackhole_rgba(160, 96, r, D.HOLE_SHADOW, math.radians(tilt), math.radians(roll), kind.gas, kind.rgb, px)


def test_light_falls_in_inside_the_shadow_and_bends_as_it_should_outside():
    b, u = BH._orbits()
    assert (u[b < BH.B_CRIT - 0.01].max(1) == 1).all() and (u[b > BH.B_CRIT + 0.01].max(1) < 1 / 3 + 1e-3).all()
    i = int(np.argmin(abs(b - 24)))                          # far out: 4M/b (and 15 pi/4 (M/b)^2), by the book
    turned = np.argmax(u[i, 1:] == 0) * math.pi / BH.STEPS - math.pi
    assert turned == pytest.approx(4 / b[i] + 15 * math.pi / 4 / b[i] ** 2, abs=0.03)


@pytest.mark.parametrize("look", ["hole 10", "hole 31", "hole 32", "hole 00"])
@pytest.mark.parametrize("tilt", [8, 16, 40, 88])
def test_it_has_no_edge_of_its_own(look, tilt):
    shown = picture(60, tilt, kind=D.hole_kind(look)).alpha > 0
    rim = np.concatenate([shown[:2].ravel(), shown[-2:].ravel(), shown[:, :2].ravel(), shown[:, -2:].ravel()])
    assert shown.any() and not rim.any()


def test_a_dark_hole_in_white_light_that_reddens_at_its_rim():
    img = picture(100, 88)
    n = len(img.alpha)
    y, x = (np.mgrid[:n, :n] + 0.5 - n / 2) * (1 << img.scale_log2)
    b = np.hypot(x, y) / (100 * D.HOLE_SHADOW)               # in shadow radii
    assert img.rgb[b < 0.85].max() < 30 and (img.alpha[b < 0.85] == 1).all()
    red, white = img.rgb[(b > 1.0) & (b < 1.06)].mean(0), img.rgb[(b > 1.8) & (b < 2.2)].mean(0)
    assert white.min() > 200 and red[0] - red[2] > 60 > white[0] - white[2]


def test_every_size_and_angle_fits_a_sprite():
    for r in (20, 60, 110, 125, 220, 600):
        for tilt in (8, 16, 24, 48, 88):
            assert len(R.quantize_sprite(picture(r, tilt), D.PALETTE).encode()) <= MAX_SPRITE_BYTES, (r, tilt)


def test_a_turning_ship_is_sent_it_once():
    cache = SpriteCache()
    way = V.norm((-1.0, 0.0, -0.1))
    for step in range(12):
        frame = V.Frame(way)
        frame.yaw(math.radians(step))
        cam = VW.Camera.for_ship(V.ZERO, frame, False, 12.0)
        x, y, *_ = VW.project(cam.dir_to_cam(V.mul(way, 1000.0)))
        cache.begin_view()
        dl = VW.DrawList(cache, D.PALETTE)
        assert dl.blackhole(FULL, x, y, 150.0, cam, way, obj="hole")
        assert dl.prims[-1].op == P.Op.SPRITE
    assert cache.stats["sent"] == 1
