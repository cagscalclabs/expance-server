"""The sprite rasteriser's backends (raster.use): numba gives the numpy
reference's pixels (to float rounding), the GPU the same picture (to within a few
edge pixels), and the encoder the same bytes. Skipped where numba or a
GPU is missing."""

import numpy as np
import pytest

from expance_server import accel
from expance_server import defaults as D
from expance_server import raster as R
from expance_server import ships as SH
from expance_server import sim as S
from expance_server.galaxy import Galaxy
from expance_server.protocol import Controls


@pytest.fixture(scope="module")
def sprite_calls():
    """The mesh and sphere renders of a pilot turning near Earth, in both
    camera modes."""
    calls = []
    real_mesh, real_sphere = R.mesh_rgba, R.sphere_rgba

    def mesh(*a, **k):
        calls.append((real_mesh, a, k))
        return real_mesh(*a, **k)

    def sphere(*a, **k):
        calls.append((real_sphere, a, k))
        return real_sphere(*a, **k)
    R.mesh_rgba, R.sphere_rgba = mesh, sphere
    try:
        sim = S.Sim(Galaxy(7470, "alpha"))
        pid = sim.add_player("Raster")
        s = sim.launch(pid, SH.TEMPLATES[0].design)
        for _ in range(20):
            sim.step()
        s.controls = Controls.YAW_RIGHT | Controls.PITCH_UP
        for third in (False, True):
            s.third_person = third
            for i in range(30):
                sim.view_msgs(pid, 0.03 * (i % 3))
                sim.step()
    finally:
        R.mesh_rgba, R.sphere_rgba = real_mesh, real_sphere
    assert any(c[0] is real_mesh for c in calls) and any(c[0] is real_sphere for c in calls)
    return calls


def render_all(calls, backend):
    R.use(backend)
    try:
        return [fn(*a, **k) for fn, a, k in calls]
    finally:
        R.use("numpy")


def test_numpy_is_the_default():
    assert R.active() == "numpy"


@pytest.mark.skipif(not accel.AVAILABLE, reason="numba not installed")
def test_numba_draws_the_same_pixels(sprite_calls):
    want, got = render_all(sprite_calls, "numpy"), render_all(sprite_calls, "numba")
    for a, b in zip(want, got):
        assert (a is None) == (b is None)
        if a is not None:
            # (float64 sums where numpy has float32: ~1e-4 of a level)
            assert np.allclose(a.rgb, b.rgb, atol=1e-3) and np.array_equal(a.alpha, b.alpha)


@pytest.mark.skipif(not accel.AVAILABLE, reason="numba not installed")
def test_numba_encodes_the_same_bytes(sprite_calls):
    imgs = [x for x in render_all(sprite_calls, "numpy") if x is not None]
    sprites = [q for q in (R.quantize_sprite(x, D.PALETTE) for x in imgs) if q is not None]
    want = [q.encode() for q in sprites]
    R.use("numba")
    try:
        assert [q.encode() for q in sprites] == want
    finally:
        R.use("numpy")


def gpu_or_skip():
    R.use("gpu")
    try:
        if R._gpu_ctx() is None:
            pytest.skip("no GPU")
    finally:
        R.use("numpy")


def test_the_gpu_draws_the_same_picture(sprite_calls):
    gpu_or_skip()
    want, got = render_all(sprite_calls, "numpy"), render_all(sprite_calls, "gpu")
    for a, b in zip(want, got):
        assert (a is None) == (b is None)
        if a is None:
            continue
        assert a.rgb.shape == b.rgb.shape and (a.x0, a.y0, a.scale_log2) == (b.x0, b.y0,
                                                                              b.scale_log2)
        assert np.mean(np.abs(a.alpha - b.alpha)) < 0.01        # the silhouette
        both = (a.alpha > 0) & (b.alpha > 0)
        if not both.any():          # a speck: nothing both drew to compare
            continue
        assert np.mean(np.abs(a.rgb - b.rgb)[both]) < 1.0        # the colours


def test_auto_takes_the_best_there_is():
    R.use("auto")
    try:
        assert R.active() in ("gpu", "numba", "numpy")
        if accel.AVAILABLE:
            assert R.active() != "numpy"
    finally:
        R.use("numpy")
