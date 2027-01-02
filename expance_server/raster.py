"""Server-side sprite rendering (numpy, Pillow; the GPU or numba if there).

The calculator only blits. The server renders models and textures here in
full colour, picks the best 16 colours of the client's palette for each
sprite and encodes it at 4 bits per pixel (PROTOCOL.md "SPRITE").

Palette indices: 0-19 are the UI colours, 20-255 the art palette, which
the active asset set defines (``defaults.ART_PALETTE`` unless the player's
asset pack brings its own; PALETTE tells the client).

Backends (`use`): "gpu" rasterises mesh and sphere sprites in OpenGL
shaders (gpu.py), "numba" runs compiled loops for meshes and the encoder
(accel.py), "numpy" is the reference. "auto" takes the first that works,
in that order. The GPU resolves coverage and looks up palette indices for
batched meshes. Median cut and final colour assignment stay on the CPU.
Each process opens its own GPU context on first use.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from PIL import Image

from . import accel
from .protocol import ART_BASE, GLOW_COLORS, HUD_COLORS, MAX_SPRITE_DIM, NUM_COLORS, SPRITE_COLORS, VIEW_H, VIEW_W

BACKENDS = ("auto", "gpu", "numba", "numpy")
_want = "numpy"            # what use() asked for
_gpu = None                # gpu.Gpu once opened
_gpu_tried = False


def use(backend: str, warm: bool = True) -> None:
    """Pick the rasteriser (BACKENDS). The GPU is opened lazily, in the
    process that renders; "gpu" without one falls back like "auto". warm:
    load numba's kernels now (not on the first sprite); False in a process
    that hands its rendering to workers, which then never loads numba."""
    global _want, _gpu_tried
    if backend not in BACKENDS:
        raise ValueError(f"raster backend must be one of {', '.join(BACKENDS)}")
    _want = backend
    _gpu_tried = False
    if warm and backend in ("auto", "numba") and accel.AVAILABLE:
        accel.warm_up()


def _gpu_ctx():
    global _gpu, _gpu_tried
    if _want not in ("auto", "gpu"):
        return None
    if not _gpu_tried:
        _gpu_tried = True
        import os
        from .gpu import open_gpu
        # testing only: accept a software OpenGL (it runs on the CPU)
        _gpu = open_gpu(allow_software=os.environ.get("EXPANCE_GPU_ALLOW_SOFTWARE") == "1")
        if _gpu is not None:
            import logging
            logging.getLogger("expance.gpu").info("sprites rasterised on the GPU: %s",
                                                  _gpu.renderer)
    return _gpu


def _numba() -> bool:
    return _want != "numpy" and accel.AVAILABLE


def active() -> str:
    """The backend sprites are rasterised with now."""
    return "gpu" if _gpu_ctx() is not None else "numba" if _numba() else "numpy"

# UI palette (indices 0-19), as in the client's render.c
UI_RGB = (
    (0, 0, 10), (255, 255, 255), (70, 74, 96), (150, 156, 176), (255, 224, 72),
    (255, 140, 24), (240, 48, 48), (72, 224, 104), (96, 208, 255), (48, 96, 220),
    (150, 72, 220), (12, 20, 48), (110, 16, 24), (24, 96, 48), (140, 96, 56),
    (230, 96, 200), (16, 36, 88), (24, 96, 128), (150, 200, 255), (60, 24, 96),
)
SPACE_RGB = np.array(UI_RGB[0], np.float32)


# --------------------------------------------------------------------------
# palettes
# --------------------------------------------------------------------------
class Palette:
    """A full 256-entry palette (UI colours + art palette) and a fast
    nearest-colour lookup over its art entries."""

    def __init__(self, art: np.ndarray) -> None:
        art = np.asarray(art, np.int32).reshape(-1, 3)
        assert len(art) == 256 - ART_BASE
        self.art = art
        self.rgb = np.zeros((256, 3), np.int32)
        self.rgb[:NUM_COLORS] = UI_RGB
        self.rgb[ART_BASE:] = art
        self.lut = _lut(art.astype(np.uint8).tobytes())

    def nearest(self, rgb: np.ndarray) -> np.ndarray:
        """(..., 3) RGB 0-255 -> art palette indices (20-255)."""
        q = np.clip(np.rint(np.asarray(rgb, np.float32)), 0, 255).astype(np.int32) >> 3
        return self.lut[(q[..., 0] << 10) | (q[..., 1] << 5) | q[..., 2]]


@lru_cache(maxsize=16)
def _lut(art_bytes: bytes) -> np.ndarray:
    """RGB (5 bits per channel) -> nearest art palette index, of those that
    are not the client's own (protocol.GLOW_COLORS, HUD_COLORS)."""
    art = np.frombuffer(art_bytes, np.uint8).reshape(-1, 3).astype(np.int32)
    lv = (np.arange(32, dtype=np.int32) * 255 + 15) // 31
    r, g, b = np.meshgrid(lv, lv, lv, indexing="ij")
    rgb = np.stack([r, g, b], -1).reshape(-1, 3)
    out = np.empty(len(rgb), np.uint8)
    w = np.array([3, 4, 2], np.int32)        # green matters most to the eye
    # small int32 chunks: 4096 int64 rows at a time held ~60 MiB at once
    # during start-up, in every process (distances fit int32: < 2^20)
    for i in range(0, len(rgb), 512):
        d = (((rgb[i:i + 512, None, :] - art[None]) ** 2) * w).sum(-1)
        d[:, [c - ART_BASE for c in GLOW_COLORS + HUD_COLORS]] = 1 << 30
        out[i:i + 512] = np.argmin(d, axis=1) + ART_BASE
    return out


# --------------------------------------------------------------------------
# images
# --------------------------------------------------------------------------
@dataclass
class RGBA:
    """A rendered image before quantisation. Pixel (0, 0) shows at screen
    (x0, y0); each pixel covers 2^scale_log2 screen pixels square."""
    rgb: np.ndarray           # (h, w, 3) float 0-255
    alpha: np.ndarray         # (h, w) float 0-1
    x0: int
    y0: int
    scale_log2: int
    palette_indices: np.ndarray | None = None
    luminosity: float = 0.0   # mean brightness (0..1); set by blackhole_rgba


@dataclass
class Sprite4:
    """A quantised sprite: up to 16 palette indices and a nibble image."""
    colors: list[int]
    nib: np.ndarray           # (h, w) uint8 0-15
    mask: np.ndarray          # (h, w) bool
    x0: int
    y0: int
    scale_log2: int

    def encode(self) -> bytes:
        return encode_rle4(self.colors, self.nib, self.mask)


def quantize_sprite(img: RGBA, pal: Palette, threshold: float = 0.5) -> Sprite4 | None:
    """Crop to the opaque pixels and map them onto at most 16 colours of
    the art palette (median cut, then the nearest palette entries)."""
    mask = img.alpha >= threshold
    ys = np.flatnonzero(mask.any(1))
    xs = np.flatnonzero(mask.any(0))
    if not len(ys):
        return None
    y0, y1, x0, x1 = ys[0], ys[-1] + 1, xs[0], xs[-1] + 1
    mask = mask[y0:y1, x0:x1]
    rgb = img.rgb[y0:y1, x0:x1]
    s = 1 << img.scale_log2
    px = np.clip(rgb[mask], 0, 255)
    idx = (pal.nearest(px) if img.palette_indices is None
           else img.palette_indices[y0:y1, x0:x1][mask])
    uniq = np.unique(idx)
    if len(uniq) > SPRITE_COLORS:
        q = Image.fromarray(px.astype(np.uint8).reshape(1, -1, 3), "RGB").quantize(
            SPRITE_COLORS, method=Image.Quantize.MEDIANCUT)
        cent = np.array(q.getpalette()[:3 * SPRITE_COLORS], np.int32).reshape(-1, 3)
        uniq = np.unique(pal.nearest(cent))
    cand = pal.rgb[uniq].astype(np.float32)
    if _numba() and px.dtype == np.float32:
        pick = np.empty(len(px), np.uint8)
        accel.pick(px, cand, pick)
    else:
        d = (((px[:, None, :] - cand[None]) ** 2) * np.array([3, 4, 2], np.float32)).sum(-1)
        pick = np.argmin(d, axis=1)
    nib = np.zeros(mask.shape, np.uint8)
    nib[mask] = pick
    used = np.unique(pick)                       # drop candidates nobody uses
    remap = np.zeros(len(uniq), np.uint8)
    remap[used] = np.arange(len(used))
    nib[mask] = remap[nib[mask]]
    return Sprite4([int(uniq[i]) for i in used], nib, mask,
                   img.x0 + int(x0) * s, img.y0 + int(y0) * s, img.scale_log2)


# --------------------------------------------------------------------------
# 4-bit run-length encoding
# --------------------------------------------------------------------------
FILL_MIN = 6              # runs this long become fill segments


def encode_rle4(colors: list[int], nib: np.ndarray, mask: np.ndarray) -> bytes:
    """u8 ncolors, ncolors x u8 palette index, then rows of
    {u8 nseg, nseg x {u8 skip, u8 code, data}}: code 1-127 = that many
    literal pixels packed two per byte (first in the high nibble),
    0x80 | n = n pixels of the colour in the low nibble of the next byte."""
    if not 1 <= len(colors) <= SPRITE_COLORS:
        raise ValueError("1-16 colours")
    h, w = nib.shape
    out = bytearray([len(colors)]) + bytes(colors)
    if _numba():
        buf = np.empty(h * (1 + 3 * w) + 1, np.uint8)
        n = accel.rle4_rows(np.ascontiguousarray(nib, np.uint8),
                            np.ascontiguousarray(mask, np.bool_), buf)
        if n < 0:
            raise ValueError("too many segments in a row")
        return bytes(out) + buf[:n].tobytes()
    for y in range(h):
        # Convert each row once instead of boxing a NumPy scalar per lookup.
        row, m = nib[y].tolist(), mask[y].tolist()
        segs = bytearray()
        nseg = 0
        cursor = 0
        x = 0
        while x < w:
            if not m[x]:
                x += 1
                continue
            e = x
            while e < w and m[e]:
                e += 1
            i = x
            while i < e:
                j = i + 1
                while j < e and row[j] == row[i] and j - i < 127:
                    j += 1
                if j - i >= FILL_MIN or (j - i >= 3 and (i == x or j == e)):
                    segs += bytes((i - cursor, 0x80 | (j - i), int(row[i])))
                    nseg += 1
                    cursor = i = j
                    continue
                k = i                         # literal up to the next long run
                while k < e and k - i < 127:
                    r = k + 1
                    while r < e and row[r] == row[k] and r - k < FILL_MIN:
                        r += 1
                    if r - k >= FILL_MIN:
                        break
                    k += 1
                if k == i:
                    k = i + 1
                lit = row[i:k]
                if len(lit) & 1:
                    lit.append(0)
                segs += bytes((i - cursor, k - i))
                segs += bytes((lit[t] << 4) | lit[t + 1] for t in range(0, len(lit), 2))
                nseg += 1
                cursor = i = k
            x = e
        if nseg > 255:
            raise ValueError("too many segments in a row")
        out.append(nseg)
        out += segs
    return bytes(out)


def decode_rle4(data: bytes, w: int, h: int) -> tuple[np.ndarray, np.ndarray]:
    """The reverse of encode_rle4: (palette index image, mask). Raises
    ValueError on malformed data (tests, previews)."""
    n = data[0]
    if not 1 <= n <= SPRITE_COLORS:
        raise ValueError("bad colour count")
    cols = np.frombuffer(data[1:1 + n], np.uint8)
    img = np.zeros((h, w), np.uint8)
    mask = np.zeros((h, w), bool)
    p = 1 + n
    for y in range(h):
        nseg = data[p]
        p += 1
        x = 0
        for _ in range(nseg):
            skip, code = data[p], data[p + 1]
            p += 2
            x += skip
            cnt = code & 0x7F
            if cnt == 0 or x + cnt > w:
                raise ValueError("bad segment")
            if code & 0x80:
                v = data[p] & 0x0F
                if v >= n:
                    raise ValueError("bad colour")
                img[y, x:x + cnt] = cols[v]
                p += 1
            else:
                nb = (cnt + 1) // 2
                packed = np.frombuffer(data[p:p + nb], np.uint8)
                v = np.stack([packed >> 4, packed & 15], 1).reshape(-1)[:cnt]
                if (v >= n).any():
                    raise ValueError("bad colour")
                img[y, x:x + cnt] = cols[v]
                p += nb
            mask[y, x:x + cnt] = True
            x += cnt
    if p != len(data):
        raise ValueError("trailing bytes")
    return img, mask


# --------------------------------------------------------------------------
# framing helpers
# --------------------------------------------------------------------------
SS = 2                    # supersampling per axis for meshes


def pick_scale(extent_px: float, target: int) -> int:
    """log2 of the blit scale so that extent_px / scale <= target."""
    for k in range(4):
        if extent_px / (1 << k) <= target:
            return k
    return 3


def clipped_extent(x0: float, y0: float, x1: float, y1: float, view_w: int,
                   view_h: int) -> float:
    """Size in screen pixels of the part of a box that can be on screen (a
    model filling the view is sized by the view, not by its far-off-screen
    corners), so close-up sprites keep their resolution."""
    m = 16
    w = min(x1, view_w + m) - max(x0, -m)
    h = min(y1, view_h + m) - max(y0, -m)
    return max(w, h, 0.0) + 1


def visible_window(x0: float, y0: float, x1: float, y1: float, s: int,
                   view_w: int, view_h: int) -> tuple[int, int, int, int]:
    """Screen box [x0, x1) x [y0, y1) clipped to the view (plus a margin),
    snapped to the scale grid: the top-left (gx0, gy0) in screen pixels and
    the size (gw, gh) in sprite pixels."""
    m = 2 * s
    cx0 = max(math.floor(x0), -m)
    cy0 = max(math.floor(y0), -m)
    cx1 = min(math.ceil(x1), view_w + m)
    cy1 = min(math.ceil(y1), view_h + m)
    gx0 = cx0 - (cx0 % s)
    gy0 = cy0 - (cy0 % s)
    gw = max(0, -(-(cx1 - gx0) // s))
    gh = max(0, -(-(cy1 - gy0) // s))
    return gx0, gy0, min(gw, MAX_SPRITE_DIM), min(gh, MAX_SPRITE_DIM)


def _downsample(rgb: np.ndarray, cov: np.ndarray, f: int) -> tuple[np.ndarray, np.ndarray]:
    """Box-filter an f x supersampled image: colour averaged over covered
    samples, alpha = covered fraction."""
    h, w = cov.shape[0] // f, cov.shape[1] // f
    if _numba() and rgb.dtype == np.float32:
        out, alpha = np.empty((h, w, 3), np.float32), np.empty((h, w), np.float32)
        accel.downsample(np.ascontiguousarray(rgb), np.ascontiguousarray(cov, np.bool_), f,
                         out, alpha)
        return out, alpha
    c = cov[:h * f, :w * f].reshape(h, f, w, f).astype(np.float32)
    n = c.sum((1, 3))
    s = (rgb[:h * f, :w * f] * c.reshape(h * f, w * f, 1)).reshape(h, f, w, f, 3).sum((1, 3))
    out = np.where(n[..., None] > 0, s / np.maximum(n, 1)[..., None], 0.0)
    return out, n / (f * f)


# --------------------------------------------------------------------------
# meshes
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Material:
    rgb: tuple[int, int, int]
    spec: float = 0.25        # specular strength
    emit: float = 0.0         # 1 = unlit (lights, engine glow)


def material_rows(mats) -> np.ndarray:
    """Materials as the mesh rasterisers take them: (n, 5) r, g, b, spec, emit."""
    return np.array([(*m.rgb, m.spec, m.emit) for m in mats], np.float64).reshape(-1, 5)


AMBIENT = 0.22
DIFFUSE = 0.95
SHININESS = 24.0


def lamp(direction, key=(DIFFUSE,) * 3, fill=(AMBIENT,) * 3) -> np.ndarray:
    """A light, as the mesh rasterisers take it (3 x 3): the unit vector toward it
    in camera space, how much of a surface's r, g, b it lights when it faces it,
    and how much shows anyway."""
    return np.array((direction, key, fill), np.float64)


def _lamp(light) -> np.ndarray:
    light = np.asarray(light, np.float64)
    return light if light.ndim == 2 else lamp(light)       # (just a direction: plain white)


def _half_vector(light: np.ndarray) -> np.ndarray:
    hv = light + np.array([0.0, 0.0, -1.0], np.float32)
    return hv / max(np.linalg.norm(hv), 1e-6)


def shade(base: np.ndarray, n: np.ndarray, light: np.ndarray, spec: float, emit: float,
          hv: np.ndarray | None = None) -> np.ndarray:
    """Lit colour for unit normals n (..., 3) in camera space (z into the
    screen), light = unit vector toward the light, or a lamp()."""
    light, key, fill = _lamp(light).astype(np.float32)
    lam = np.clip((n * light).sum(-1), 0.0, 1.0)
    if hv is None:
        hv = _half_vector(light)
    sp = np.clip((n * hv).sum(-1), 0.0, 1.0) ** SHININESS * spec * 255.0
    lit = base * (fill + key * lam[..., None]) + sp[..., None] * (key / DIFFUSE)
    if emit:
        lit = lit * (1.0 - emit) + base * emit
    return lit


def _clip_segment(a, b, w: int, h: int):
    """(x, y, z) segment cut to the box [-1, w] x [-1, h] (Liang-Barsky), so a
    line ending far off screen near the camera costs only its visible part."""
    t0, t1 = 0.0, 1.0
    dx, dy = b[0] - a[0], b[1] - a[1]
    for p, q in ((-dx, a[0] + 1), (dx, w - a[0]), (-dy, a[1] + 1), (dy, h - a[1])):
        if p == 0:
            if q < 0:
                return None
            continue
        r = q / p
        if p < 0:
            t0 = max(t0, r)
        else:
            t1 = min(t1, r)
        if t0 > t1:
            return None

    def at(t):
        return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))
    return at(t0), at(t1)


class MeshBatch:
    """A view's ordered mesh draws. A strip is at most four 255px tiles.

    Start the next transfer before consuming the previous one. Cache lookups,
    uploads, primitive budgets and outline fallbacks commit in draw order.
    """

    def __init__(self, gpu, palette):
        self.gpu = gpu
        self.palette = palette
        self.pending = []
        self.previous = None
        self.width = self.height = 0

    def tile(self, key, fa, materials, shown, px, py, zs, normals, light, target):
        ids = fa.idx[shown].ravel()
        x, y, z = px[ids], py[ids], zs[ids]
        x0, x1, y0, y1 = float(x.min()), float(x.max()), float(y.min()), float(y.max())
        k = pick_scale(clipped_extent(x0, y0, x1, y1, VIEW_W, VIEW_H), target)
        s = 1 << k
        gx, gy, w, h = visible_window(x0, y0, x1 + 1, y1 + 1, s, VIEW_W, VIEW_H)
        if w <= 0 or h <= 0:
            return lambda data: None
        # Subtract the integer origin before narrowing to float32. This gives
        # the same positions as the original double-precision grid conversion.
        projected = self.gpu.positions[:len(px)]
        np.subtract(px, gx, out=projected[:, 0])
        np.subtract(py, gy, out=projected[:, 1])
        projected[:, 2] = zs
        lv = _lamp(light)
        hv = lv[0] + np.array([0.0, 0.0, -1.0])
        hv /= max(float(np.linalg.norm(hv)), 1e-6)
        offset = self.width
        self.gpu.indexed_mesh(key, fa.idx, materials, fa.indices[shown], normals,
                              SS / s, lv, hv, float(z.min()), float(z.max()), w * SS, h * SS)
        self.gpu.resolve_tile(offset, w, h, self.palette.lut)
        self.width += w
        self.height = max(self.height, h)

        def unpack(data):
            pixels = data[:h, offset:offset + w]
            code = pixels[..., 3].astype(np.uint16)
            return RGBA(pixels[..., :3], (code & 7).astype(np.float32) / 4,
                        gx, gy, k, (code >> 3).astype(np.uint8))
        return unpack

    def add(self, finish):
        self.pending.append(finish)
        if len(self.pending) == 4:
            self.submit()

    def submit(self):
        if not self.pending:
            return
        receive = self.gpu.submit(self.width, self.height) if self.width else None
        self.consume()
        self.previous = receive, self.pending
        self.pending = []
        self.width = self.height = 0

    def consume(self):
        if self.previous is not None:
            receive, draws = self.previous
            self.previous = None
            data = receive() if receive else None
            for finish in draws:
                finish(data)

    def flush(self):
        self.submit()
        self.consume()


def mesh_rgba(tris: tuple, lines: list, light: np.ndarray, view_w: int, view_h: int,
              target: int) -> RGBA | None:
    """Rasterise projected triangles with a z-buffer, 2x2 supersampled,
    lighting every sample from its interpolated normal (smooth shading
    within creases, flat across them).

    light: a lamp(), or a direction
    tris:  three arrays, a row each: (T, 3, 3) x, y (screen pixels) and depth
            of the corners, (T, 3, 3) their camera-space unit normals, and
            (T, 5) material_rows()
    lines: ((x, y, z) x 2, rgb), drawn over the faces they lie on
    """
    tv, tn, tm = tris
    ends = [p for ln in lines for p in ln[0]]
    if not len(tv) and not ends:
        return None
    xs = tv[:, :, 0].ravel().tolist() + [p[0] for p in ends]
    ys = tv[:, :, 1].ravel().tolist() + [p[1] for p in ends]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    k = pick_scale(clipped_extent(x0, y0, x1, y1, view_w, view_h), target)
    s = 1 << k
    gx0, gy0, gw, gh = visible_window(x0, y0, x1 + 1, y1 + 1, s, view_w, view_h)
    if gw <= 0 or gh <= 0:
        return None
    W, H = gw * SS, gh * SS
    f = SS / s

    def grid(p):
        return ((p[0] - gx0) * f, (p[1] - gy0) * f, p[2])

    tv = np.stack(((tv[:, :, 0] - gx0) * f, (tv[:, :, 1] - gy0) * f, tv[:, :, 2]), 2)
    gpu = _gpu_ctx()
    if gpu is not None or _numba():
        lv = _lamp(light)
        hv = lv[0] + np.array([0.0, 0.0, -1.0])
        hv = hv / max(float(np.linalg.norm(hv)), 1e-6)
        if gpu is not None:
            pts, pcol = _line_samples(lines, grid, W, H)
            out, alpha = gpu.mesh(tv, tn, tm, pts, pcol, lv, hv, W, H, SS)
            return RGBA(out, alpha, gx0, gy0, k)
        rgb = np.zeros((H, W, 3), np.float32)
        zb = np.full((H, W), np.inf, np.float32)
        accel.mesh_tris(tv, tn, tm, lv, hv, rgb, zb)
        tv = tv[:0]                              # done: on to the lines
    else:
        rgb = np.zeros((H, W, 3), np.float32)
        zb = np.full((H, W), np.inf, np.float32)

    if len(tv):
        # The camera, light and pixel centres are constant across the mesh.
        hv = _half_vector(_lamp(light)[0].astype(np.float32))
        centres = np.arange(max(W, H), dtype=np.float32) + 0.5
    for (a, b, c), (na, nb, nc), (*col, spec, emit) in zip(tv.tolist(), tn.tolist(), tm.tolist()):
        area = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        if abs(area) < 1e-9:
            continue
        bx0 = max(0, int(math.floor(min(a[0], b[0], c[0]))))
        bx1 = min(W - 1, int(math.ceil(max(a[0], b[0], c[0]))))
        by0 = max(0, int(math.floor(min(a[1], b[1], c[1]))))
        by1 = min(H - 1, int(math.ceil(max(a[1], b[1], c[1]))))
        if bx0 > bx1 or by0 > by1:
            continue
        gx = centres[bx0:bx1 + 1]
        gy = centres[by0:by1 + 1, None]
        w0 = ((b[0] - gx) * (c[1] - gy) - (b[1] - gy) * (c[0] - gx)) / area
        w1 = ((c[0] - gx) * (a[1] - gy) - (c[1] - gy) * (a[0] - gx)) / area
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
        if not inside.any():
            continue
        z = w0 * a[2] + w1 * b[2] + w2 * c[2]
        sub = zb[by0:by1 + 1, bx0:bx1 + 1]
        sel = inside & (z < sub)
        if not sel.any():
            continue
        sub[sel] = z[sel]
        n = (w0[sel, None] * np.asarray(na, np.float32) + w1[sel, None] * np.asarray(nb, np.float32)
             + w2[sel, None] * np.asarray(nc, np.float32))
        n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-6)
        base = np.asarray(col, np.float32)
        rgb[by0:by1 + 1, bx0:bx1 + 1][sel] = shade(base, n, light, spec, emit, hv)

    for (pa, pb), col in lines:
        a, b = grid(pa), grid(pb)
        seg = _clip_segment(a, b, W, H)
        if seg is None:
            continue
        a, b = seg
        n = int(max(abs(b[0] - a[0]), abs(b[1] - a[1]))) + 1
        t = np.linspace(0.0, 1.0, n + 1)
        lx = (a[0] + (b[0] - a[0]) * t).astype(np.int32)
        ly = (a[1] + (b[1] - a[1]) * t).astype(np.int32)
        lz = a[2] + (b[2] - a[2]) * t
        for ox, oy in ((0, 0), (1, 0), (0, 1), (1, 1)):     # ~1 screen px wide
            x_, y_ = lx + ox, ly + oy
            ok = (x_ >= 0) & (x_ < W) & (y_ >= 0) & (y_ < H)
            x_, y_, z_ = x_[ok], y_[ok], lz[ok]
            vis = z_ <= zb[y_, x_] * 1.02 + 0.5
            rgb[y_[vis], x_[vis]] = col
            zb[y_[vis], x_[vis]] = np.minimum(zb[y_[vis], x_[vis]], z_[vis])

    out, alpha = _downsample(rgb, np.isfinite(zb), SS)
    return RGBA(out, alpha, gx0, gy0, k)


def _line_samples(lines: list, grid, W: int, H: int) -> tuple[np.ndarray, np.ndarray]:
    """The points mesh_rgba stamps 2 x 2 for each detail line, all lines at
    once: (n, 3) x, y, depth and (n, 3) colours (for the GPU)."""
    pts, cols = [], []
    for (pa, pb), col in lines:
        seg = _clip_segment(grid(pa), grid(pb), W, H)
        if seg is None:
            continue
        a, b = seg
        n = int(max(abs(b[0] - a[0]), abs(b[1] - a[1]))) + 1
        t = np.linspace(0.0, 1.0, n + 1)
        p = np.empty((n + 1, 3), np.float64)
        p[:, 0] = (a[0] + (b[0] - a[0]) * t).astype(np.int32)
        p[:, 1] = (a[1] + (b[1] - a[1]) * t).astype(np.int32)
        p[:, 2] = a[2] + (b[2] - a[2]) * t
        pts.append(p)
        cols.append(np.broadcast_to(np.asarray(col, np.float64), (n + 1, 3)))
    if not pts:
        return np.zeros((0, 3)), np.zeros((0, 3))
    return np.concatenate(pts), np.concatenate(cols)


# --------------------------------------------------------------------------
# spheres (planets, stars, rocks) and billboards
# --------------------------------------------------------------------------
def sample_equirect(tex: np.ndarray, lon: np.ndarray, lat: np.ndarray) -> np.ndarray:
    """Bilinear lookup in an equirectangular (h, w, 3) texture; lon in
    radians (wraps), lat -pi/2 (south) .. pi/2."""
    h, w = tex.shape[:2]
    u = (lon / (2 * math.pi)) % 1.0 * w - 0.5
    v = (0.5 - lat / math.pi) * h - 0.5
    u0 = np.floor(u).astype(np.int32)
    v0 = np.clip(np.floor(v).astype(np.int32), 0, h - 1)
    fu = (u - u0)[..., None]
    fv = np.clip(v - v0, 0, 1)[..., None]
    u0 %= w
    u1 = (u0 + 1) % w
    v1 = np.clip(v0 + 1, 0, h - 1)
    top = tex[v0, u0] * (1 - fu) + tex[v0, u1] * fu
    bot = tex[v1, u0] * (1 - fu) + tex[v1, u1] * fu
    return top * (1 - fv) + bot * fv


def sphere_rgba(cx: float, cy: float, r: float, tex: np.ndarray, to_world: np.ndarray,
                light: np.ndarray | None, view_w: int, view_h: int, target: int = 128,
                atmosphere: tuple[int, int, int] | None = None, glow: float = 0.0,
                lumpy: np.ndarray | None = None) -> RGBA | None:
    """A textured sphere of screen radius r centred on (cx, cy).

    tex: equirectangular RGB texture in the body's own frame; to_world:
    3x3 matrix taking camera-space directions into that frame; light: unit
    vector (camera space) toward the light, None = self-lit (a star);
    glow: corona out to (1 + glow) r; lumpy: per-angle radius factors (a
    rock's outline)."""
    ext = r * (1.0 + glow) * (1.25 if lumpy is not None else 1.0)
    k = pick_scale(2 * ext, target)
    s = 1 << k
    gx0, gy0, gw, gh = visible_window(cx - ext, cy - ext, cx + ext, cy + ext, s, view_w, view_h)
    if gw <= 0 or gh <= 0:
        return None
    f = 2                                       # supersample the silhouette
    gpu = _gpu_ctx()
    if gpu is not None:
        hc = sample_equirect(tex, np.zeros(1), np.zeros(1))[0]
        out, a = gpu.sphere(gx0, gy0, s / f, cx, cy, r, tex, np.asarray(to_world),
                            light, atmosphere, glow, hc, lumpy, gw * f, gh * f, f)
        return RGBA(out, a, gx0, gy0, k)
    X = (gx0 + (np.arange(gw * f) + 0.5) * s / f - cx) / r
    Y = (gy0 + (np.arange(gh * f)[:, None] + 0.5) * s / f - cy) / r
    X, Y = np.broadcast_to(X, (gh * f, gw * f)), np.broadcast_to(Y, (gh * f, gw * f))
    d2 = X * X + Y * Y
    rad = np.ones_like(d2)
    if lumpy is not None:
        ang = (np.arctan2(Y, X) / (2 * math.pi) % 1.0) * len(lumpy)
        i0 = np.floor(ang).astype(np.int32) % len(lumpy)
        fr = ang - np.floor(ang)
        rad = lumpy[i0] * (1 - fr) + lumpy[(i0 + 1) % len(lumpy)] * fr
    q2 = d2 / (rad * rad)
    disc = q2 < 1.0
    z = -np.sqrt(np.clip(1.0 - q2, 0.0, 1.0))  # toward the viewer
    n = np.stack([X / rad, -Y / rad, z], -1)
    n /= np.maximum(np.linalg.norm(n, axis=-1, keepdims=True), 1e-6)
    w_ = n @ to_world.T
    lon = np.arctan2(w_[..., 1], w_[..., 0])
    lat = np.arcsin(np.clip(w_[..., 2], -1, 1))
    col = sample_equirect(tex, lon, lat)
    mu = -n[..., 2]                              # cos of the view angle
    if light is None:
        rgb = col * (0.55 + 0.45 * mu[..., None])         # limb darkening
    else:
        lam = (n * light).sum(-1)
        lit = np.clip(lam * 1.15 + 0.08, 0.0, 1.0)        # soft terminator
        rgb = col * (0.06 + 0.94 * lit[..., None])
        if atmosphere is not None:
            rim = np.clip(1.0 - mu, 0, 1) ** 3 * np.clip(lam + 0.35, 0, 1)
            rgb = rgb + np.asarray(atmosphere, np.float32) * rim[..., None] * 0.9
    alpha = disc.astype(np.float32)
    if glow > 0:
        dd = np.sqrt(d2)
        halo = np.clip(1.0 - (dd - 1.0) / glow, 0.0, 1.0) ** 2 * (~disc)
        hc = sample_equirect(tex, np.zeros(1), np.zeros(1))[0]
        rgb = np.where(disc[..., None], rgb, hc * halo[..., None] * 0.9)
        alpha = np.maximum(alpha, (halo > 0.12).astype(np.float32))
    cov = alpha >= 0.5
    out, a = _downsample(np.clip(rgb, 0, 255), cov, f)
    return RGBA(out, a, gx0, gy0, k)


_HOLE_HOT = (1.0, 0.85, 0.5)   # yellow-white photon ring colour
_B_CRIT   = 3.0 * math.sqrt(3)  # ≈ 5.196, b_crit in M=1 units


def blackhole_rgba(cx: float, cy: float, r_outer: float, r_shadow: float, r_isco: float,
                   disc_col: tuple[float, float, float],
                   view_w: int, view_h: int, target: int = 128,
                   bg_col: tuple[float, float, float] = (0.0, 0.0, 0.039)) -> RGBA | None:
    """A Schwarzschild black hole rendered via geodesic ray tracing.

    r_shadow: apparent shadow radius in pixels (= b_crit in the image plane)
    r_outer:  disc outer edge in pixels (geometric projection)
    disc_col: (r, g, b) 0..1 base colour of the accretion gas
    r_isco:   kept for API compatibility; the ISCO is always r_isco = 6M in
              Schwarzschild and is derived internally from r_shadow.
    bg_col:   (r, g, b) 0..1 ambient background colour; outer glow fades toward this.
    Returns an RGBA centred on (cx, cy), or None if off-screen.
    img.luminosity is set to the mean weighted brightness (0..1)."""
    ext = max(r_shadow * 2.5, 4.0)   # glow reaches ~2.5× shadow radius
    k = pick_scale(2 * ext, target)
    s = 1 << k
    gx0, gy0, gw, gh = visible_window(cx - ext, cy - ext, cx + ext, cy + ext, s, view_w, view_h)
    if gw <= 0 or gh <= 0:
        return None
    # Disc outer radius in M=1 units: r_outer_px / (r_shadow_px / b_crit)
    rs = max(r_shadow, 1.0)
    r_outer_M = float(max(r_outer, rs) * _B_CRIT / rs)
    f = 1
    gpu = _gpu_ctx()
    if gpu is not None:
        out, a = gpu.blackhole(gx0, gy0, s / f, cx, cy, rs, r_outer_M,
                               disc_col, _HOLE_HOT, bg_col, gw * f, gh * f, f)
    else:
        # CPU fallback: mirrors the GLSL geodesic shader (Newton root-finder)
        X = gx0 + (np.arange(gw * f) + 0.5) * s / f - cx
        Y = gy0 + (np.arange(gh * f)[:, None] + 0.5) * s / f - cy
        d = np.sqrt(X * X + Y * Y)
        ppm = rs / _B_CRIT                          # pixels per M unit
        b = np.maximum(d / ppm, 1e-8)               # impact parameter in M=1 units
        shadow = b < _B_CRIT

        # Newton root-finder: solve u²(1−2u) = 1/b² for u ∈ (0, 1/3]
        inv_b2 = 1.0 / (b * b)
        u = 1.0 / (b * 1.03)
        for _ in range(8):
            f_u  = u * u * (1.0 - 2.0 * u) - inv_b2
            fp_u = 2.0 * u - 6.0 * u * u
            u -= f_u / np.maximum(np.abs(fp_u), 1e-9)
            u = np.clip(u, 1e-7, 0.33332)
        r_min = np.where(shadow, 0.0, 1.0 / np.maximum(u, 1e-7))

        # Emission radius: floor at RISCO*1.5 so Novikov-Thorne stays nonzero
        # (NT is identically 0 at the ISCO itself)
        RISCO, RS, RPHOT = 6.0, 2.0, 3.0
        r_emit   = np.maximum(r_min, RISCO * 1.5)
        disc_fac = np.where(r_min > r_outer_M,
                            np.exp(-((r_min - r_outer_M) / (r_outer_M * 0.5)) ** 2), 1.0)

        gr      = np.sqrt(np.maximum(0.0, 1.0 - RS / np.maximum(r_emit, RS * 1.001)))
        v       = np.clip(np.sqrt(1.0 / r_emit) / np.maximum(1.0 - RS / r_emit, 0.05), 0.0, 0.25)
        cos_th  = X / np.maximum(d, 1.0)
        doppler = np.clip((1.0 + v * cos_th) ** 2.0, 0.05, 20.0)
        nt      = np.maximum(0.0, 1.0 - np.sqrt(RISCO / np.maximum(r_emit, RISCO)))
        emit    = nt * gr ** 4 * doppler / r_emit ** 2 * disc_fac

        ring_boost = np.exp(-((r_min - RPHOT) / (RPHOT * 0.18)) ** 2)
        emit *= (1.0 + ring_boost * 3.0)

        b_norm = b / _B_CRIT
        glow   = np.exp(-((b_norm - 1.0) / 2.5) ** 2) * 0.40
        bright = emit * 400.0 + glow

        dc  = np.array(disc_col, np.float32)
        hc  = np.array(_HOLE_HOT, np.float32)
        bc  = np.array(bg_col, np.float32)
        col = dc * np.clip(bright / 2.2, 0.0, 1.0)[..., None]
        hot = np.clip((bright - 1.3) / 1.7, 0.0, 1.0)[..., None]
        col = col * (1.0 - hot) + hc * hot
        bg_blend = np.clip(1.0 - bright / 0.5, 0.0, 1.0)[..., None]
        col = col * (1.0 - bg_blend) + bc * bg_blend
        rgb = np.where(shadow[..., None], 0.0, np.clip(col * 255.0, 0.0, 255.0))
        alpha = np.where(shadow, 1.0, np.clip(bright * 1.5, 0.0, 1.0))
        cov   = alpha >= 0.5
        out, a = _downsample(rgb, cov, f)

    # Luminosity: weighted mean brightness of visible pixels (0..1)
    lum = float(np.sum(a * out.mean(-1)) / max(gw * gh * 255.0, 1.0))
    img = RGBA(out, a, gx0, gy0, k)
    img.luminosity = lum
    return img


def billboard_rgba(tex_rgb: np.ndarray, tex_alpha: np.ndarray, cx: float, cy: float,
                   radius: float, view_w: int, view_h: int, target: int = 128) -> RGBA | None:
    """A flat picture scaled (bilinear) to a 2r x 2r square on (cx, cy)."""
    d = 2.0 * radius
    if d < 1.0:
        return None
    k = pick_scale(d, target)
    s = 1 << k
    gx0, gy0, gw, gh = visible_window(cx - radius, cy - radius, cx + radius, cy + radius,
                                      s, view_w, view_h)
    if gw <= 0 or gh <= 0:
        return None
    th, tw = tex_alpha.shape
    u = ((gx0 + (np.arange(gw) + 0.5) * s) - (cx - radius)) / d * tw - 0.5
    v = ((gy0 + (np.arange(gh) + 0.5) * s) - (cy - radius)) / d * th - 0.5
    inside = ((u >= -0.5) & (u <= tw - 0.5))[None, :] & ((v >= -0.5) & (v <= th - 0.5))[:, None]
    u = np.clip(u, 0, tw - 1)
    v = np.clip(v, 0, th - 1)
    u0 = np.minimum(np.floor(u).astype(np.int32), tw - 2) if tw > 1 else np.zeros(gw, np.int32)
    v0 = np.minimum(np.floor(v).astype(np.int32), th - 2) if th > 1 else np.zeros(gh, np.int32)
    fu = (u - u0)[None, :, None] if tw > 1 else np.zeros((1, gw, 1))
    fv = (v - v0)[:, None, None] if th > 1 else np.zeros((gh, 1, 1))
    u1 = np.minimum(u0 + 1, tw - 1)
    v1 = np.minimum(v0 + 1, th - 1)
    pre = tex_rgb * tex_alpha[..., None]                 # premultiplied
    full = np.concatenate([pre, tex_alpha[..., None]], -1)
    top = full[v0][:, u0] * (1 - fu) + full[v0][:, u1] * fu
    bot = full[v1][:, u0] * (1 - fu) + full[v1][:, u1] * fu
    px = top * (1 - fv) + bot * fv
    a = px[..., 3] * inside
    rgb = np.where(a[..., None] > 1e-6, px[..., :3] / np.maximum(px[..., 3:], 1e-6), 0)
    return RGBA(rgb, a, gx0, gy0, k)
