"""Compiled CPU kernels (numba) for the sprite rasteriser and encoder.

Optional: without numba installed (`pip install numba`), `AVAILABLE` is
False and raster.py keeps its numpy code. The kernels follow that code
step for step; they only remove the per-triangle and per-pixel Python
overhead.

numba (about 75 MiB once imported) is loaded on the first call, so a
process that never rasterises (the main one, when render workers do it,
or the numpy backend) never pays for it.
"""
from __future__ import annotations

import importlib.util
import math

import numpy as np

AVAILABLE = importlib.util.find_spec("numba") is not None

DIFFUSE = 0.95                                   # as raster.shade
SHININESS = 24.0
FILL_MIN = 6                                     # as raster.encode_rle4


def _mesh_tris(tv, tn, tm, light, hv, rgb, zb):
    """Z-buffered, smooth-lit triangles into rgb (H, W, 3) / zb (H, W).
    tv: (T, 3, 3) grid x, y and depth per corner; tn: (T, 3, 3) corner
    normals; tm: (T, 5) r, g, b, spec, emit; light: raster.lamp; hv: the half vector."""
    H, W = zb.shape
    for t in range(tv.shape[0]):
        ax, ay, az = tv[t, 0, 0], tv[t, 0, 1], tv[t, 0, 2]
        bx, by, bz = tv[t, 1, 0], tv[t, 1, 1], tv[t, 1, 2]
        cx, cy, cz = tv[t, 2, 0], tv[t, 2, 1], tv[t, 2, 2]
        area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        if abs(area) < 1e-9:
            continue
        x0 = max(0, int(math.floor(min(ax, bx, cx))))
        x1 = min(W - 1, int(math.ceil(max(ax, bx, cx))))
        y0 = max(0, int(math.floor(min(ay, by, cy))))
        y1 = min(H - 1, int(math.ceil(max(ay, by, cy))))
        spec, emit = tm[t, 3], tm[t, 4]
        for py in range(y0, y1 + 1):
            gy = py + 0.5
            for px in range(x0, x1 + 1):
                gx = px + 0.5
                w0 = ((bx - gx) * (cy - gy) - (by - gy) * (cx - gx)) / area
                w1 = ((cx - gx) * (ay - gy) - (cy - gy) * (ax - gx)) / area
                w2 = 1.0 - w0 - w1
                if w0 < -1e-4 or w1 < -1e-4 or w2 < -1e-4:
                    continue
                z = w0 * az + w1 * bz + w2 * cz
                if not z < zb[py, px]:
                    continue
                zb[py, px] = z
                nx = w0 * tn[t, 0, 0] + w1 * tn[t, 1, 0] + w2 * tn[t, 2, 0]
                ny = w0 * tn[t, 0, 1] + w1 * tn[t, 1, 1] + w2 * tn[t, 2, 1]
                nz = w0 * tn[t, 0, 2] + w1 * tn[t, 1, 2] + w2 * tn[t, 2, 2]
                ln = max(math.sqrt(nx * nx + ny * ny + nz * nz), 1e-6)
                nx, ny, nz = nx / ln, ny / ln, nz / ln
                lam = min(1.0, max(0.0, nx * light[0, 0] + ny * light[0, 1] + nz * light[0, 2]))
                sp = min(1.0, max(0.0, nx * hv[0] + ny * hv[1] + nz * hv[2]))
                sp = sp ** SHININESS * spec * 255.0
                for c in range(3):
                    v = tm[t, c] * (light[2, c] + light[1, c] * lam) + sp * light[1, c] / DIFFUSE
                    if emit != 0.0:
                        v = v * (1.0 - emit) + tm[t, c] * emit
                    rgb[py, px, c] = v


def _downsample(rgb, cov, f, out, alpha):
    """raster._downsample into out (h, w, 3) and alpha (h, w), both float32.
    The samples of a pixel are added in numpy's order (row by row), so
    the sums round the same."""
    h, w = alpha.shape
    for y in range(h):
        for x in range(w):
            n = 0
            r = g = b = np.float32(0.0)
            for j in range(y * f, y * f + f):
                for i in range(x * f, x * f + f):
                    if cov[j, i]:
                        n += 1
                        r += rgb[j, i, 0]
                        g += rgb[j, i, 1]
                        b += rgb[j, i, 2]
            d = np.float32(max(n, 1))
            out[y, x, 0], out[y, x, 1], out[y, x, 2] = r / d, g / d, b / d
            alpha[y, x] = np.float32(n) / np.float32(f * f)


def _pick(px, cand, out):
    """raster.quantize_sprite's choice: for each colour in px (n, 3) the
    index of the nearest in cand (m, 3), the first of equals. All float32."""
    wr, wg, wb = np.float32(3.0), np.float32(4.0), np.float32(2.0)
    for i in range(px.shape[0]):
        best = np.float32(np.inf)
        at = 0
        for c in range(cand.shape[0]):
            r, g, b = px[i, 0] - cand[c, 0], px[i, 1] - cand[c, 1], px[i, 2] - cand[c, 2]
            d = r * r * wr + g * g * wg + b * b * wb
            if d < best:
                best = d
                at = c
        out[i] = at


def _rle4_rows(nib, mask, out):
    """The rows part of raster.encode_rle4 into `out` (big enough: h *
    (1 + 3 w)). Returns the length, or -1 if a row has over 255 segments."""
    h, w = nib.shape
    o = 0
    for y in range(h):
        at = o
        o += 1
        nseg = 0
        cursor = 0
        x = 0
        while x < w:
            if not mask[y, x]:
                x += 1
                continue
            e = x
            while e < w and mask[y, e]:
                e += 1
            i = x
            while i < e:
                j = i + 1
                while j < e and nib[y, j] == nib[y, i] and j - i < 127:
                    j += 1
                if j - i >= FILL_MIN or (j - i >= 3 and (i == x or j == e)):
                    out[o] = i - cursor
                    out[o + 1] = 0x80 | (j - i)
                    out[o + 2] = nib[y, i]
                    o += 3
                    nseg += 1
                    cursor = j
                    i = j
                    continue
                k = i                            # literal up to the next long run
                while k < e and k - i < 127:
                    r = k + 1
                    while r < e and nib[y, r] == nib[y, k] and r - k < FILL_MIN:
                        r += 1
                    if r - k >= FILL_MIN:
                        break
                    k += 1
                if k == i:
                    k = i + 1
                n = k - i
                out[o] = i - cursor
                out[o + 1] = n
                o += 2
                for t in range(0, n, 2):
                    hi = np.int64(nib[y, i + t])
                    lo = np.int64(nib[y, i + t + 1]) if t + 1 < n else np.int64(0)
                    out[o] = (hi << 4) | lo
                    o += 1
                nseg += 1
                cursor = k
                i = k
            x = e
        if nseg > 255:
            return -1
        out[at] = nseg
    return o


_KERNELS = (_mesh_tris, _rle4_rows, _downsample, _pick)
_compiled = None


def _kernels():
    global _compiled
    if _compiled is None:
        if AVAILABLE:
            from numba import njit
            _compiled = tuple(njit(cache=True)(f) for f in _KERNELS)
        else:                                    # pragma: no cover - optional
            _compiled = _KERNELS
    return _compiled


def loaded() -> bool:
    """Whether the kernels (and numba) have been loaded in this process."""
    return _compiled is not None


def mesh_tris(tv, tn, tm, light, hv, rgb, zb):
    """_mesh_tris, compiled."""
    _kernels()[0](tv, tn, tm, light, hv, rgb, zb)


def rle4_rows(nib, mask, out) -> int:
    """_rle4_rows, compiled."""
    return _kernels()[1](nib, mask, out)


def downsample(rgb, cov, f, out, alpha):
    """_downsample, compiled."""
    _kernels()[2](rgb, cov, f, out, alpha)


def pick(px, cand, out):
    """_pick, compiled."""
    _kernels()[3](px, cand, out)


def warm_up() -> None:
    """Compile (or load from numba's cache) before the first real sprite,
    so no player's frame waits for the compiler."""
    if not AVAILABLE:
        return
    tv = np.zeros((1, 3, 3), np.float64)
    tv[0, 1, 0] = tv[0, 2, 1] = 2.0
    tn = np.zeros((1, 3, 3), np.float64)
    tn[:, :, 2] = -1.0
    tm = np.ones((1, 5), np.float64)
    mesh_tris(tv, tn, tm, np.zeros((3, 3)), np.zeros(3), np.zeros((2, 2, 3), np.float32),
              np.full((2, 2), np.inf, np.float32))
    rle4_rows(np.zeros((1, 2), np.uint8), np.ones((1, 2), np.bool_), np.zeros(8, np.uint8))
    downsample(np.zeros((2, 2, 3), np.float32), np.ones((2, 2), np.bool_), 2,
               np.zeros((1, 1, 3), np.float32), np.zeros((1, 1), np.float32))
    pick(np.zeros((1, 3), np.float32), np.zeros((1, 3), np.float32), np.zeros(1, np.uint8))
