import math

import pytest

from expance_server import defaults as DF
from expance_server import fx as F
from expance_server import protocol as P
from expance_server import raster as R
from expance_server.sprites import MAX_SPRITE_BYTES

SIZES = sorted({F.quantize_px(r) for r in (1.5, 3, 6, 10, 20, 35, 50, 64)})


def encoded(img):
    sp = R.quantize_sprite(img.at(160, 120), DF.PALETTE)
    return sp, (len(sp.encode()) if sp is not None else 0)


@pytest.mark.parametrize("kind", (F.SPARK, F.BLAST, F.DEATH))
@pytest.mark.parametrize("shield", (False, True))
def test_explosion_frames_fit_a_sprite(kind, shield):
    for rq in SIZES:
        for f in range(F.frames_for(kind)):
            sp, n = encoded(F.explosion(kind, f, rq, 1, shield))
            if sp is None:
                continue
            assert n <= MAX_SPRITE_BYTES and max(sp.nib.shape) <= P.MAX_SPRITE_DIM
            assert len(sp.colors) <= P.SPRITE_COLORS


def test_explosion_starts_hot_and_ends_in_smoke():
    first = F.explosion(F.BLAST, 0, 20, 0, False)
    last = F.explosion(F.BLAST, F.frames_for(F.BLAST) - 1, 20, 0, False)
    bright = lambda im: im.rgb[im.alpha > 0].mean()            # noqa: E731
    assert bright(first) > 200 and bright(last) < bright(first) - 60
    assert first.alpha.sum() > 0 and last.alpha.sum() < first.alpha.sum()


def test_shield_flare_is_blue_behind_the_fire():
    im = F.explosion(F.BLAST, 2, 24, 0, True)
    px = im.rgb[im.alpha > 0]
    blue = (px[:, 2] > px[:, 0] + 40).sum()
    fire = (px[:, 0] > px[:, 2] + 40).sum()
    assert blue > 40 and fire > 40
    plain = F.explosion(F.BLAST, 2, 24, 0, False)
    p2 = plain.rgb[plain.alpha > 0]
    assert (p2[:, 2] > p2[:, 0] + 40).sum() == 0


def test_bolt_points_along_its_angle_and_is_cheap():
    for team in (F.TEAM_PLAYER, F.TEAM_VEX):
        for ang in range(F.BOLT_ANGLES):
            im = F.bolt(team, ang, 36)
            ys, xs = (im.alpha > 0).nonzero()
            # the brightest pixels (the head) lie ahead along the angle
            lum = im.rgb[ys, xs].sum(1)
            hy, hx = ys[lum.argmax()] - im.cy, xs[lum.argmax()] - im.cx
            th = ang * 2 * math.pi / F.BOLT_ANGLES
            assert hx * math.cos(th) + hy * math.sin(th) > 5
    assert encoded(F.bolt(0, 3, 64))[1] < 600
    assert F.bolt_length(30) == 27 and F.bolt_length(500) == 64


def test_motor_and_puffs_render():
    assert F.motor(6, True).alpha.sum() > F.motor(6, False).alpha.sum()
    young, old = F.puff(6, 0, 1), F.puff(6, F.TRAIL_AGES - 1, 1)
    assert young.rgb[young.alpha > 0].mean() > old.rgb[old.alpha > 0].mean()
