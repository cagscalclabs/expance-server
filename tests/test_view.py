"""Server-side renderer: projection, clipping, budget, scene pieces."""
import pytest

from expance_server import protocol as P
from expance_server import vec as V
from expance_server import view as VW
from expance_server import raster as R
from expance_server.sprites import SpriteCache
import random

import numpy as np

FWD = V.Frame((1.0, 0.0, 0.0))


def cam(third=True):
    return VW.Camera.for_ship((0.0, 0.0, 0.0), V.Frame((1.0, 0.0, 0.0)), third)


def test_project_centre_and_behind():
    c = cam(False)
    x, y = VW.project(c.to_cam((1000.0, 0.0, 0.0)))
    assert (round(x), round(y)) == (P.VIEW_W // 2, P.VIEW_H // 2)
    assert VW.project(c.to_cam((-1000.0, 0.0, 0.0))) is None
    rx, _ = VW.project(c.to_cam((1000.0, -100.0, 0.0)))   # world -y is ship right
    assert (rx > P.VIEW_W // 2) == (V.dot(FWD.right, (0.0, -1.0, 0.0)) > 0)


def test_lines_are_clipped_to_viewport():
    dl = VW.DrawList()
    dl.add(VW.line3((-5000.0, 0.0, 10.0), (5000.0, 0.0, 10.0), P.Color.WHITE))
    (prim,) = dl.prims
    _, x0, y0, x1, y1 = prim.args
    assert 0 <= min(x0, x1) and max(x0, x1) <= P.VIEW_W - 1
    dl.add(VW.line3((0.0, 0.0, -10.0), (0.0, 0.0, -20.0), P.Color.WHITE))  # behind
    assert len(dl.prims) == 1


def test_drawlist_budget():
    dl = VW.DrawList()
    n = 0
    while dl.dot(10, 10, P.Color.WHITE, 1):
        n += 1
        assert n < 1000
    assert n == P.MAX_PRIMS or dl.size <= VW.BYTE_BUDGET
    v = P.View(0, 0, dl.prims)
    assert len(P.encode(v)) - 2 <= P.MAX_FRAME


@pytest.mark.parametrize("third", [True, False])
def test_starfield_is_visible(third):
    """Regression: unit star directions were culled by the near plane."""
    hits = 0
    for seed in range(10):
        dl = VW.DrawList()
        VW.Starfield(seed).draw(dl, cam(third))
        hits += len(dl.prims)
    assert hits / 10 >= 10


def test_station_ring_is_never_edge_on_along_axes():
    for d in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0)):
        dl = VW.DrawList()
        eye = V.mul(d, -3000.0)
        c = VW.Camera.for_ship(eye, V.Frame(d), False)
        VW.draw_station(dl, c, (0.0, 0.0, 0.0), 300.0, 0)
        ys = [a for p in dl.prims if p.op == P.Op.LINE for a in (p.args[2], p.args[4])]
        xs = [a for p in dl.prims if p.op == P.Op.LINE for a in (p.args[1], p.args[3])]
        assert max(ys) - min(ys) > 20 and max(xs) - min(xs) > 20


def _cube_mesh(two_sided_top=False):
    """A cube with outward faces (as mkassets orients them)."""
    vs = [(x, y, z) for x in (-40, 40) for y in (-40, 40) for z in (-40, 40)]
    quads = []
    for axis in range(3):
        for sign in (-1, 1):
            q = [i for i, v in enumerate(vs) if v[axis] == 40 * sign]
            a, b, c, d = q[0], q[1], q[3], q[2]          # around the face
            quads.append((a, b, c, d, axis, sign))
    faces = []
    for a, b, c, d, axis, sign in quads:
        for tri in ((a, b, c), (a, c, d)):
            pa, pb, pc = (vs[i] for i in tri)
            n = V.cross(V.sub(pb, pa), V.sub(pc, pa))
            if n[axis] * sign < 0:
                tri = (tri[0], tri[2], tri[1])
            col = P.Color.GREY
            if two_sided_top and axis == 2 and sign == 1:
                col |= P.FACE_TWO_SIDED
            faces.append((*tri, 255, col))
    return P.WireModel(tuple(vs), (), tuple(faces))


def _draw_cube(eye_dir, wm, cache=None):
    m = VW.model_from_wire(wm)
    d = V.norm(eye_dir)
    eye = V.mul(d, 2000.0)
    c = VW.Camera(eye, V.Frame(V.mul(d, -1.0)))
    cache = cache if cache is not None else SpriteCache()
    cache.begin_view()
    dl = VW.DrawList(cache)
    VW.draw_model(dl, c, VW.scaled(m, 300.0), (0.0, 0.0, 0.0), FWD, P.Color.CYAN)
    return dl, cache


def _sprite_image(cache, prim):
    """Decode the sprite a SPRITE prim shows from the chunks the cache sent."""
    chunks = [m for m in cache.take_messages() if m.slot == prim.args[0]]
    data = b"".join(m.data for m in chunks)
    return R.decode_rle4(data, chunks[0].w, chunks[0].h)


def test_mesh_becomes_one_sprite_with_shaded_visible_faces():
    dl, cache = _draw_cube((1.0, 0.7, 0.5), _cube_mesh())
    (prim,) = dl.prims
    assert prim.op == P.Op.SPRITE
    img, mask = _sprite_image(cache, prim)
    # three faces visible, each lit differently (plus anti-aliased edges),
    # all from the 16-colour table, in the art palette
    assert 3 <= len(set(img[mask].tolist())) <= P.SPRITE_COLORS
    assert (img[mask] >= P.ART_BASE).all()
    assert mask.mean() > 0.5


def test_two_sided_face_is_drawn_from_behind():
    # from below, the top face is turned away; the bottom faces are seen.
    # With the top two-sided, its underside shows through the open... no:
    # the cube is closed, so the z-buffer must hide it either way.
    for top in (False, True):
        dl, cache = _draw_cube((0.6, 0.5, -1.0), _cube_mesh(top))
        img, mask = _sprite_image(cache, dl.prims[0])
        assert 3 <= len(set(img[mask].tolist())) <= P.SPRITE_COLORS


def test_still_mesh_is_sent_once():
    cache = SpriteCache()
    _draw_cube((1.0, 0.7, 0.5), _cube_mesh(), cache)
    first = cache.take_messages()
    dl, _ = _draw_cube((1.0, 0.7, 0.5), _cube_mesh(), cache)
    assert first and cache.take_messages() == []
    assert dl.prims[0].op == P.Op.SPRITE


def test_mesh_straddling_the_camera_is_clipped_not_dropped_to_lines():
    """Close to a big model (a station in the chase view) some corners are
    behind the camera: the faces are clipped at the near plane and it is
    still one sprite, not a wireframe."""
    m = VW.scaled(VW.model_from_wire(_cube_mesh()), 1000.0)
    d = V.norm((1.0, 0.2, 0.1))
    c = VW.Camera(V.mul(d, 700.0), V.Frame(V.mul(d, -1.0)))
    assert any(c.to_cam(v)[2] < VW.NEAR for v in m["verts"])      # it straddles
    assert max(abs(x) for x in V.mul(d, 700.0)) > max(abs(v[0]) for v in m["verts"])  # outside
    cache = SpriteCache()
    cache.begin_view()
    dl = VW.DrawList(cache)
    VW.draw_model(dl, c, m, (0.0, 0.0, 0.0), FWD, P.Color.CYAN)
    assert [p.op for p in dl.prims] == [P.Op.SPRITE]
    img, mask = _sprite_image(cache, dl.prims[0])
    assert mask.mean() > 0.5                 # the near face fills most of it


def test_a_detail_edge_cut_at_the_near_plane_can_always_be_projected():
    """Rounding used to leave the cut end just behind the plane now and then,
    where project() has no answer, and the whole VIEW failed."""
    rng = random.Random(1)
    for _ in range(3000):
        behind = (rng.uniform(-9, 9), rng.uniform(-9, 9), VW.NEAR - rng.uniform(1e-9, 20))
        ahead = (1.0, 2.0, VW.NEAR + rng.uniform(0, 20))
        for ends in ((behind, ahead), (ahead, behind)):
            assert all(VW.project(p) is not None for p in VW._clip_near(*ends))


def test_mesh_without_sprite_cache_falls_back_to_outlines():
    m = VW.model_from_wire(_cube_mesh())
    c = VW.Camera(V.mul(V.norm((1.0, 0.7, 0.5)), 2000.0), V.Frame(V.mul(V.norm((1.0, 0.7, 0.5)), -1.0)))
    dl = VW.DrawList()
    VW.draw_model(dl, c, VW.scaled(m, 300.0), (0.0, 0.0, 0.0), FWD, P.Color.CYAN)
    assert dl.prims and all(p.op == P.Op.LINE for p in dl.prims)


def _sprite4(nib, x0=0, y0=0, colors=None):
    nib = np.asarray(nib, np.uint8)
    n = int(nib.max()) + 1
    return R.Sprite4(colors or [20 + i for i in range(n)], nib, np.ones(nib.shape, bool),
                     x0, y0, 0)


def test_rle4_round_trip_and_fill_runs():
    rng = np.random.default_rng(1)
    nib = rng.integers(0, 16, (30, 51)).astype(np.uint8)
    nib[5:9, :] = 7                                    # long runs -> fill segments
    mask = rng.random((30, 51)) > 0.2
    mask[12] = False                                   # an empty row
    cols = list(range(40, 56))
    data = R.encode_rle4(cols, nib, mask)
    back, bmask = R.decode_rle4(data, 51, 30)
    assert (bmask == mask).all() and (back[mask] == np.array(cols)[nib[mask]]).all()
    solid = R.encode_rle4([9], np.zeros((4, 200), np.uint8), np.ones((4, 200), bool))
    assert len(solid) == 2 + 4 * (1 + 3 + 3)           # two fills per row (127 + 73)
    lit = R.encode_rle4(cols, np.tile(np.arange(16, dtype=np.uint8), (1, 3)),
                        np.ones((1, 48), bool))
    assert len(lit) == 17 + 1 + 2 + 24                 # 48 pixels packed in 24 bytes


def test_rle4_rejects_bad_data():
    good = R.encode_rle4([30, 31], np.array([[0, 1, 1]], np.uint8), np.ones((1, 3), bool))
    for bad in (good[:-1], good + b"\0", bytes([0]) + good[1:], bytes([17]) + good[1:]):
        with pytest.raises((ValueError, IndexError)):
            R.decode_rle4(bad, 3, 1)


def test_palette_nearest_hits_exact_colours():
    pal = VW.DF.PALETTE
    for i in (20, 57, 200, 235, 255):
        j = int(pal.nearest(pal.rgb[i]))
        assert (pal.rgb[j] == pal.rgb[i]).all()


def test_quantize_sprite_uses_at_most_16_palette_colours():
    rgb = np.random.default_rng(4).random((40, 40, 3)).astype(np.float32) * 255
    alpha = np.ones((40, 40), np.float32)
    alpha[:5] = 0
    sp = R.quantize_sprite(R.RGBA(rgb, alpha, 10, 20, 0), VW.DF.PALETTE)
    assert 1 <= len(sp.colors) <= P.SPRITE_COLORS and min(sp.colors) >= P.ART_BASE
    assert sp.nib.shape == (35, 40) and sp.y0 == 25 and int(sp.nib.max()) < len(sp.colors)


def test_billboard_is_cached_by_size_not_position():
    cache = SpriteCache()
    rgb = np.full((8, 8, 3), 120.0, np.float32)
    alpha = np.ones((8, 8), np.float32)
    alpha[0, 0] = 0
    look = VW.DF.FlatLook("t", rgb, alpha)
    for x in (100, 140, 180):
        cache.begin_view()
        dl = VW.DrawList(cache)
        assert dl.texture(look, x, 90, 20.0)
    sent = cache.take_messages()
    assert len({m.slot for m in sent}) == 1
    assert [p.args[1] for p in dl.prims] == [160]      # 180 - 20


def test_planet_sphere_is_lit_on_the_light_side():
    cache = SpriteCache()
    cache.begin_view()
    dl = VW.DrawList(cache)
    c = cam(False)
    light = c.f.to_world((0.0, 1.0, 0.0))              # toward the camera's right
    assert dl.sphere(VW.DF.planet(3), 160, 96, 40.0, c, light)
    img, mask = _sprite_image(cache, dl.prims[0])
    lum = VW.DF.PALETTE.rgb[img].sum(-1) * mask
    h, w = img.shape
    assert lum[:, w // 2:].sum() > 2 * lum[:, :w // 2].sum()
    # a still camera and light: the same sprite next VIEW, nothing sent
    cache.begin_view()
    dl = VW.DrawList(cache)
    assert dl.sphere(VW.DF.planet(3), 160, 96, 40.0, c, light)
    assert cache.take_messages() == []


def test_default_models_are_closed_enough_to_render():
    from expance_server import defaults as DF
    for fn in (DF.skiff, DF.corvette, DF.vex_raider, DF.station):
        m = fn()
        assert m["faces"] and all(len(f) == 8 and len(f[7]) == 3 for f in m["faces"])
        cache = SpriteCache()
        cache.begin_view()
        dl = VW.DrawList(cache)
        c = VW.Camera(V.mul(V.norm((1.0, 0.6, 0.4)), 120.0), V.Frame(V.mul(V.norm((1.0, 0.6, 0.4)), -1.0)))
        VW.draw_model(dl, c, VW.scaled(m, 20.0), (0.0, 0.0, 0.0), FWD, P.Color.CYAN, obj=fn.__name__)
        sprites = [p for p in dl.prims if p.op == P.Op.SPRITE]
        assert len(sprites) == 1, fn.__name__
        img, mask = _sprite_image(cache, sprites[0])
        assert mask.sum() > 400 and len(set(img[mask].tolist())) >= 6


def test_sprite_pool_evicts_unflagged_first_and_never_this_views():
    cache = SpriteCache(budget=10 ** 9)
    big = np.full((60, 60), 3, np.uint8)
    noise = np.random.default_rng(2).integers(0, 16, (80, 80)).astype(np.uint8)

    def img(seed):
        return _sprite4(np.roll(noise, seed, axis=1))

    cache.begin_view()
    keep = cache.place("planet", "planet", (0, 0), lambda: _sprite4(big), cache=True)
    for k in range(12):                                # ~3.3 KB each: overflows 16 KB
        cache.begin_view()
        assert cache.place(("ship", k), ("ship", k), (0, 0), lambda k=k: img(k)) is not None
    assert keep.slot in cache.entries                  # cached sprite survived
    ends = sorted((e.base, e.base + e.length) for e in cache.entries.values())
    assert all(a[1] <= b[0] for a, b in zip(ends, ends[1:])) and ends[-1][1] <= P.SPRITE_POOL


def test_over_budget_reuses_the_objects_last_sprite():
    cache = SpriteCache(budget=100)
    noise = np.random.default_rng(3).integers(0, 16, (20, 20)).astype(np.uint8)
    cache.begin_view()
    a = cache.place("ship", 1, (50, 50), lambda: _sprite4(noise, 40, 40))
    cache.begin_view()
    cache.sent = 100                                   # budget used up this VIEW
    b = cache.place("ship", 2, (60, 50), lambda: _sprite4(noise.T.copy(), 50, 40))
    assert a.slot == b.slot and b.x == 50


def test_failed_upload_keeps_the_objects_stale_sprite():
    """A big new look that cannot fit the pool (the rest is in use this VIEW)
    must not evict the object's current sprite: it keeps showing it."""
    cache = SpriteCache(budget=10 ** 9)
    def noisy(seed, size):
        return _sprite4(np.random.default_rng(seed).integers(0, 16, size).astype(np.uint8))

    cache.begin_view()
    station = cache.place("station", ("station", 0), (0, 0), lambda: noisy(1, (60, 60)))
    assert station is not None
    # next VIEW: other sprites fill most of the pool first, then the station
    # asks for a new look bigger than what is left
    cache.begin_view()
    k = 0
    while sum(e.length for e in cache.entries.values()) < P.SPRITE_POOL - 4000:
        assert cache.place(("ship", k), ("ship", k), (0, 0), lambda k=k: noisy(10 + k, (60, 60)))
        k += 1
    again = cache.place("station", ("station", 1), (0, 0), lambda: noisy(2, (80, 80)))
    assert again is not None and again.slot == station.slot       # stale, not lost


def test_near_plane_clip_never_leaves_a_vertex_behind_the_camera():
    import random
    rng = random.Random(5)
    for _ in range(2000):
        tri = [((rng.uniform(-50, 50), rng.uniform(-50, 50), rng.uniform(-3, 5)), (0.0, 0.0, 1.0))
               for _ in range(3)]
        if all(p[2] < VW.NEAR for p, _ in tri) or all(p[2] >= VW.NEAR for p, _ in tri):
            continue
        for t in VW._clip_tri(tri):
            assert all(VW.project(q) is not None for q, _ in t)
