"""Server-side rendering: camera, projection, wireframes -> VIEW draw list.

The calculator has no 3-D math budget, so the server projects everything
into the 320x192 viewport and sends 2-D primitives (lines, dots, discs,
target brackets). The client only clips and draws them, and adds its own
HUD underneath.

Camera modes:
* first person: eye at the ship, looking along the nose.
* third person: chase camera behind and above, looking at a point ahead.

Space is huge (sectors are 65 536 light-seconds across), so the sim renders
in the viewer's frame: the viewing ship sits at the origin and every other
position is passed in relative to it, which keeps the floats small.

Clients may upload their own models and textures (``model_from_wire``).
Solid meshes and textures are rendered here into sprites (raster.py) that
the client caches and blits (sprites.py, the SPRITE primitive).
"""
from __future__ import annotations

import math
import random
from contextlib import contextmanager
from dataclasses import dataclass

import numpy as np

from . import defaults as DF
from . import fx as FX
from . import protocol as P
from . import raster as R
from . import vec as V
from .protocol import Color, Op, Prim
from .sprites import Placed, SpriteCache

FOV_DEG = 60.0
FOCAL = (P.VIEW_W / 2) / math.tan(math.radians(FOV_DEG / 2))   # ~277 px
CX, CY = P.VIEW_W // 2, P.VIEW_H // 2
NEAR = 1.0                      # m
CHASE_BACK = 75.0               # m behind the ship (further for a bigger one: CHASE_FITS)
CHASE_UP = 20.0                 # m above
CHASE_AIM = 250.0               # camera looks at this point ahead of the ship
CHASE_FITS = 20.0               # m: the radius of the biggest ship seen from there (a Corvette)
AIM_DIST = 1000.0               # m, crosshair projection distance in 3rd person
BYTE_BUDGET = P.MAX_FRAME - 1 - 9 - P.GLOW_SIZE - 2 * P.MAX_SLIDES  # frame less type byte, VIEW header, glow, slides
STAR_COUNT = 480
STARFIELD_SEED = 0xE5CE
STAR_DISTANCE = 1.0e7       # m, for projecting star directions
DUST_CELL = 120.0               # m, space-dust lattice spacing (speed cue)
DUST_RANGE = 260.0

VIEW_THIRD = 0x01
VIEW_TARGET_ON_SCREEN = 0x02
VIEW_WARP = 0x04

# Wireframe models in body coordinates (fwd, right, up), metres.
# Each edge carries the section it belongs to, so a hot or breached section
# can be coloured on the model.
F, A, PO, ST, D, VE = range(6)
MODELS: dict[int, dict] = {
    1: {  # Skiff, ~24 m
        "radius": 12.0,
        "verts": [(12, 0, 0), (-8, -8, 0), (-8, 8, 0), (-6, 0, 3.5), (-6, 0, -2.5),
                  (-11, 0, 0)],
        "edges": [(0, 1, PO), (0, 2, ST), (0, 3, F), (0, 4, F), (1, 3, D), (2, 3, D),
                  (1, 4, VE), (2, 4, VE), (1, 5, A), (2, 5, A), (3, 5, A), (4, 5, A)],
        "engines": [(-11.5, 0, 0)],
    },
    2: {  # Corvette, ~40 m
        "radius": 20.0,
        "verts": [(20, 0, 0), (8, -6, 0), (8, 0, 4), (8, 6, 0), (8, 0, -4),
                  (-18, -7, 0), (-18, 0, 5), (-18, 7, 0), (-18, 0, -5)],
        "edges": [(0, 1, F), (0, 2, F), (0, 3, F), (0, 4, F),
                  (1, 2, F), (2, 3, F), (3, 4, F), (4, 1, F),
                  (1, 5, PO), (2, 6, D), (3, 7, ST), (4, 8, VE),
                  (5, 6, A), (6, 7, A), (7, 8, A), (8, 5, A)],
        "engines": [(-18.5, -3, 0), (-18.5, 3, 0)],
    },
    3: {  # Vex raider, ~22 m, forward-swept claws
        "radius": 11.0,
        "verts": [(10, 0, 0), (12, -9, 0), (12, 9, 0), (-8, -6, 0), (-8, 6, 0),
                  (-4, 0, 4), (-4, 0, -3)],
        "edges": [(0, 1, PO), (0, 2, ST), (1, 3, PO), (2, 4, ST), (3, 4, A),
                  (0, 5, F), (0, 6, F), (5, 3, D), (5, 4, D), (6, 3, VE), (6, 4, VE)],
        "engines": [(-8.5, 0, 0)],
    },
}
# the heavy ships: the corvette's lines, long and slim (the cruiser, 56 m) or broad and deep (the
# heavy corvette, 60 m)
for _m, _r, _kx, _ky, _kz in ((6, 28.0, 1.4, 1.1, 0.9), (7, 30.0, 1.5, 1.5, 1.7)):
    MODELS[_m] = {"radius": _r, "verts": [(x * _kx, y * _ky, z * _kz) for x, y, z in MODELS[2]["verts"]],
                  "edges": MODELS[2]["edges"],
                  "engines": [(x * _kx, y * _ky, z * _kz) for x, y, z in MODELS[2]["engines"]]}
del _kx, _ky, _kz
# the Vex bosses: the raider's shape, bigger (Pluto's champion, the Sun's corona)
for _m, _r in ((4, 18.0), (5, 30.0)):
    _k = _r / MODELS[3]["radius"]
    MODELS[_m] = {"radius": _r, "verts": [(x * _k, y * _k, z * _k) for x, y, z in MODELS[3]["verts"]],
                  "edges": MODELS[3]["edges"],
                  "engines": [(x * _k, y * _k, z * _k) for x, y, z in MODELS[3]["engines"]]}
del _m, _r, _k


def model_radius(model: int) -> float:
    return MODELS[model]["radius"]


def model_from_wire(wm: P.WireModel) -> dict:
    """Asset model -> unit-radius render model (scaled per use). Meshes keep
    their faces with a precomputed model-space normal and per-corner
    normals (smooth under a 35 degree crease); detail edges that lie on
    faces remember them, so they hide when every such face is turned
    away."""
    big = max(math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2) for v in wm.verts) or 1.0
    verts = [(v[0] / big, v[1] / big, v[2] / big) for v in wm.verts]
    faces = []
    for a, b, c, sec, col in wm.faces:
        n = V.cross(V.sub(verts[b], verts[a]), V.sub(verts[c], verts[a]))
        if V.length(n) < 1e-9:
            continue                         # degenerate: nothing to fill
        faces.append((a, b, c, sec if sec < 6 else None, col & P.FACE_COLOR_MASK,
                      bool(col & P.FACE_TWO_SIDED), V.norm(n)))
    corner = DF.smooth_normals(np.array(verts), [f[:3] for f in faces], [f[6] for f in faces],
                              35.0) if faces else []
    faces = [(*f, corner[i]) for i, f in enumerate(faces)]
    edges = []
    for a, b, sec, col in wm.edges:
        on = tuple(i for i, f in enumerate(faces) if a in f[:3] and b in f[:3])
        edges.append((a, b, sec if sec < 6 else None, col, on))
    aft = min(v[0] for v in verts)
    engines = [v for v in verts if v[0] <= aft + 0.05][:2]
    return {"radius": 1.0, "verts": verts, "edges": edges, "engines": engines,
            "faces": faces}


_SCALED: dict[tuple[int, float], tuple[dict, dict]] = {}


def scaled(model: dict, radius: float) -> dict:
    """A copy of a render model scaled so its radius is `radius` m. The same
    copy each time (every view asks for every ship's): don't change it."""
    hit = _SCALED.get((id(model), radius))
    if hit is not None and hit[0] is model:
        return hit[1]
    if len(_SCALED) >= 512:                  # custom models come and go with players
        _SCALED.clear()
    out = _scaled(model, radius)
    _SCALED[id(model), radius] = (model, out)    # holding `model` keeps its id unique
    return out


def _scaled(model: dict, radius: float) -> dict:
    k = radius / model["radius"]
    return {"radius": radius,
            "verts": [(v[0] * k, v[1] * k, v[2] * k) for v in model["verts"]],
            "edges": model["edges"],
            "engines": [(e[0] * k, e[1] * k, e[2] * k) for e in model["engines"]],
            "faces": model.get("faces", [])}


class Camera:
    def __init__(self, eye: V.Vec, frame: V.Frame, back: float = 0.0) -> None:
        self.eye = eye
        self.f = frame
        self.back = back                     # m the ship it turns with is ahead of it
        self._m: np.ndarray | None = None

    def matrix(self) -> np.ndarray:
        """Rows (right, up, fwd): camera coordinates of a world vector are
        `matrix() @ v` (to_cam / dir_to_cam for many points at once)."""
        if self._m is None:
            self._m = np.array((self.f.right, self.f.up, self.f.fwd), np.float64)
        return self._m

    def model_xform(self, pos: V.Vec, frame: V.Frame) -> tuple[np.ndarray, np.ndarray]:
        """(A, t) taking model-space points (rows) of a model at `pos` with
        orientation `frame` to camera space: `pts @ A + t`. Directions
        (normals) take `@ A` alone."""
        C = self.matrix()
        W = np.array((frame.fwd, frame.right, frame.up), np.float64)
        return W @ C.T, np.subtract(pos, self.eye) @ C.T

    @classmethod
    def for_ship(cls, pos: V.Vec, frame: V.Frame, third: bool, radius: float = 0.0) -> "Camera":
        if not third:
            return cls(pos, frame)
        k = max(1.0, radius / CHASE_FITS)
        eye = V.add(V.add(pos, V.mul(frame.fwd, -CHASE_BACK * k)), V.mul(frame.up, CHASE_UP * k))
        look = V.add(pos, V.mul(frame.fwd, CHASE_AIM * k))
        cam = cls(eye, V.Frame(V.sub(look, eye), frame.up))
        cam.back = cam.to_cam(pos)[2]
        return cam

    @classmethod
    def behind(cls, frame: V.Frame, back: float, up: float, look: V.Vec) -> "Camera":
        """`back` m behind the centre of things and `up` above it, looking at `look`."""
        eye = V.add(V.mul(frame.fwd, -back), V.mul(frame.up, up))
        cam = cls(eye, V.Frame(V.sub(look, eye), frame.up))
        cam.back = cam.to_cam(V.ZERO)[2]
        return cam

    def slide(self, p: V.Vec) -> float:
        """How far a world point moves on screen when the ship turns, as a
        share of what a star does. The camera swings round the ship, not on
        the spot: a thing beside the ship hardly moves (0), one beyond it
        nearly as much as the stars (1), one behind it the other way."""
        z = self.to_cam(p)[2]
        return (z - self.back) / z if z >= NEAR else 1.0

    def to_cam(self, p: V.Vec) -> V.Vec:
        """World point -> camera (x right, y up, z forward)."""
        b = self.f.to_body(V.sub(p, self.eye))
        return (b[1], b[2], b[0])

    def dir_to_cam(self, d: V.Vec) -> V.Vec:
        b = self.f.to_body(d)
        return (b[1], b[2], b[0])


def project(c: V.Vec) -> tuple[float, float] | None:
    x, y, z = c
    if z < NEAR:
        return None
    return CX + FOCAL * x / z, CY - FOCAL * y / z


def _clip2d(x0, y0, x1, y1):
    """Liang-Barsky against the viewport. Returns clipped ints or None."""
    xmin, ymin, xmax, ymax = 0.0, 0.0, P.VIEW_W - 1.0, P.VIEW_H - 1.0
    dx, dy = x1 - x0, y1 - y0
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x0 - xmin), (dx, xmax - x0), (-dy, y0 - ymin), (dy, ymax - y0)):
        if p == 0:
            if q < 0:
                return None
            continue
        t = q / p
        if p < 0:
            if t > t1:
                return None
            t0 = max(t0, t)
        else:
            if t < t0:
                return None
            t1 = min(t1, t)
    return (round(x0 + t0 * dx), round(y0 + t0 * dy),
            round(x0 + t1 * dx), round(y0 + t1 * dy))


def line3(a: V.Vec, b: V.Vec, color: int) -> Prim | None:
    """Camera-space segment -> clipped LINE prim (near-plane clip first)."""
    if a[2] < NEAR and b[2] < NEAR:
        return None
    if a[2] < NEAR or b[2] < NEAR:
        t = (NEAR - a[2]) / (b[2] - a[2])
        m = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, NEAR)
        a, b = (m, b) if a[2] < NEAR else (a, m)
    pa, pb = project(a), project(b)
    c = _clip2d(pa[0], pa[1], pb[0], pb[1])
    if c is None:
        return None
    return Prim(Op.LINE, (color, *c))


def _on_view(x: float, y: float, margin: float = 0.0) -> bool:
    return -margin <= x < P.VIEW_W + margin and -margin <= y < P.VIEW_H + margin


def _i16(v: float) -> int:
    return max(-32768, min(32767, int(round(v))))


class DrawList:
    """VIEW primitives in priority order, within MAX_PRIMS and the byte
    budget. Room can be reserved for things added later (reserve/release):
    a sun or planet is one or two primitives and must not be crowded out by
    detailed ship and station models drawn before it.

    With a sprite cache, models and textures become sprites quantised to
    `palette` (the viewer's); without one they fall back to outlines."""

    def __init__(self, sprites: SpriteCache | None = None,
                 palette: R.Palette | None = None) -> None:
        self.sprites = sprites
        self.palette = palette or DF.PALETTE
        self.prims: list[Prim] = []
        self.size = 0
        self.full = False
        self.reserved_prims = 0
        self.reserved_bytes = 0
        self._insert: int | None = None
        self.meshes: R.MeshBatch | None = None
        self.lamp: Lamp | None = None        # what lights the ships and stations (None: LIGHT)
        self.slides: list[int] = []          # a primitive each: P.SLIDE_ONE x its share
        self._slide = P.SLIDE_ONE
        self._hole_lum: dict[tuple, float] = {}   # luminosity cache for black holes

    @contextmanager
    def sliding(self, share: float):
        """What is added now moves `share` as far as the stars when the pilot
        turns (Camera.slide; View.slide)."""
        old, self._slide = self._slide, P.slide_of(share)
        try:
            yield
        finally:
            self._slide = old

    def flush_meshes(self):
        if self.meshes is not None:
            self.meshes.flush()

    @contextmanager
    def inserting_at(self, index: int):
        """Add primitives at `index` (in order) instead of at the end: drawn
        later (so they get the sprite budget after what came before), but
        layered as if added there."""
        old, self._insert = self._insert, index
        try:
            yield
        finally:
            self._insert = old

    def reserve(self, prims: int, nbytes: int) -> None:
        self.reserved_prims += prims
        self.reserved_bytes += nbytes

    def release(self, prims: int, nbytes: int) -> None:
        self.reserved_prims = max(0, self.reserved_prims - prims)
        self.reserved_bytes = max(0, self.reserved_bytes - nbytes)

    def add(self, p: Prim | None) -> bool:
        if p is None or self.full:
            return False
        n = 1 + P.OP_SIZES[Op(p.op)]
        if (self.size + n > BYTE_BUDGET - self.reserved_bytes
                or len(self.prims) >= P.MAX_PRIMS - self.reserved_prims):
            if not self.reserved_prims and not self.reserved_bytes:
                self.full = True         # nothing held back: the list is done
            return False
        if self._insert is None:
            self.prims.append(p)
            self.slides.append(self._slide)
        else:
            self.prims.insert(self._insert, p)
            self.slides.insert(self._insert, self._slide)
            self._insert += 1
        self.size += n
        return True

    def dot(self, x: float, y: float, color: int, size: int = 1) -> bool:
        if not _on_view(x, y):
            return False
        return self.add(Prim(Op.DOT, (color, _i16(x), _i16(y), size)))

    def disc(self, x: float, y: float, r: float, color: int, ring: bool = False) -> bool:
        r = max(1, min(P.VIEW_R_MAX, int(round(r))))
        if not _on_view(x, y, r):
            return False
        return self.add(Prim(Op.RING if ring else Op.DISC, (color, _i16(x), _i16(y), r)))

    def sprite(self, pl: Placed | None) -> bool:
        if pl is None:
            return False
        return self.add(Prim(Op.SPRITE, (pl.slot, _i16(pl.x), _i16(pl.y))))

    def place(self, obj, key, anchor: tuple[int, int], render, cache: bool = False
              ) -> Placed | None:
        """Look up / render (an RGBA) / quantise / send a sprite."""
        pal = self.palette

        def make():
            img = render()
            return None if img is None else R.quantize_sprite(img, pal)
        return self.sprites.place(obj, key, anchor, make, cache)

    def texture(self, look: DF.FlatLook | None, x: float, y: float, r: float, obj=None,
                fallback: int = Color.GREY) -> bool:
        """A flat picture as a 2r x 2r billboard centred on (x, y), in a
        cached sprite. Its look depends only on the (quantised) size, so it
        stays in the client's pool while it moves around the screen."""
        r = max(1.0, min(float(P.VIEW_R_MAX), r))
        if not _on_view(x, y, r):
            return False
        if self.sprites is None or look is None:
            return self.disc(x, y, r, fallback, ring=True)
        rq = quantize_radius(r)
        ax, ay = int(round(x)), int(round(y))
        key = ("tex", look.name, rq) + (() if _whole(ax, ay, rq) else (ax, ay))
        pl = self.place(obj if obj is not None else ("tex", look.name, ax // 64, ay // 64),
                        key, (ax, ay),
                        lambda: R.billboard_rgba(look.rgb, look.alpha, ax, ay, rq,
                                                 P.VIEW_W, P.VIEW_H, BILLBOARD_PX),
                        cache=True)
        if pl is None:
            return self.disc(x, y, r, fallback, ring=True)
        return self.sprite(pl)

    def sphere(self, look: DF.SphereLook, x: float, y: float, r: float, cam: "Camera",
               light: V.Vec | None, obj=None, fallback: int = Color.GREY) -> bool:
        """A textured, lit sphere of screen radius r on (x, y). `light` is
        the world direction toward the light (None: the key light). The
        camera's orientation and the light are quantised (~4 degrees) so a
        steady view reuses the sprite."""
        r = max(1.0, min(float(P.VIEW_R_MAX), r))
        ext = r * (1.0 + look.glow)
        if not _on_view(x, y, ext):
            return False
        if self.sprites is None:
            return self.disc(x, y, r, fallback)
        rq = quantize_radius(r)
        ax, ay = int(round(x)), int(round(y))
        if look.self_lit or look.lumpy is not None:
            m, lq = np.eye(3), None          # stars, rocks: no orientation
            okey: tuple = ()
        else:
            m, mk = _quant_basis(cam)
            lq, lk = _quant_dir(cam.dir_to_cam(light) if light is not None else LIGHT)
            okey = (mk, lk)
        if look.lumpy is not None:
            lq, lk = _quant_dir(LIGHT)
        ex = int(math.ceil(rq * (1.0 + look.glow) * (1.25 if look.lumpy is not None else 1)))
        key = ("sph", look.name, rq, okey) + (() if _whole(ax, ay, ex) else (ax, ay))
        pl = self.place(obj if obj is not None else ("sph", look.name, ax // 64, ay // 64),
                        key, (ax, ay),
                        lambda: R.sphere_rgba(ax, ay, rq, look.tex, m,
                                              None if look.self_lit else lq,
                                              P.VIEW_W, P.VIEW_H, SPHERE_PX, look.atmosphere,
                                              look.glow, look.lumpy),
                        cache=look.lumpy is None)
        if pl is None:
            return self.disc(x, y, r, fallback)
        return self.sprite(pl)

    def blackhole(self, look, x: float, y: float, r_outer: float,
                  r_shadow: float, r_isco: float, obj=None,
                  fallback: int = 0) -> bool:
        """A GPU/numpy-rendered Schwarzschild black hole with its accretion
        disc.  look is a HoleKind (from defaults.hole_kind()).  r_outer,
        r_shadow, r_isco are screen-space pixel radii.

        After this call, self._hole_lum[key] holds the rendered luminosity
        (mean weighted brightness 0..1) for ambient-effect use by the caller."""
        r_outer = max(1.0, min(float(P.VIEW_R_MAX), r_outer))
        if not _on_view(x, y, r_outer):
            return False
        if self.sprites is None:
            if look.gas:
                self.disc(x, y, r_outer, look.core, ring=True)
            return self.disc(x, y, max(2.0, r_shadow), Color.SPACE)
        rq  = quantize_radius(r_outer)
        rqs = quantize_radius(max(1.0, r_shadow))
        rqi = quantize_radius(max(1.0, r_isco))
        ax, ay = int(round(x)), int(round(y))
        key = ("hole", look.rgb, rq, rqs, rqi) + (() if _whole(ax, ay, rq) else (ax, ay))
        disc_col: tuple[float, float, float] = (look.rgb[0] / 255.0, look.rgb[1] / 255.0, look.rgb[2] / 255.0)
        rs, ri = r_shadow, r_isco     # capture for lambda
        lum_box: list[float] = [self._hole_lum.get(key, 0.0)]

        def render_hole():
            img = R.blackhole_rgba(ax, ay, rq, rs, ri, disc_col, P.VIEW_W, P.VIEW_H)
            if img is not None:
                lum_box[0] = img.luminosity
                self._hole_lum[key] = img.luminosity
            return img

        pl = self.place(obj if obj is not None else ("hole", look.rgb, ax // 64, ay // 64),
                        key, (ax, ay), render_hole, cache=True)
        if pl is None:
            if look.gas:
                self.disc(x, y, r_outer, look.core, ring=True)
            return self.disc(x, y, max(2.0, r_shadow), Color.SPACE)
        # Ambient glow ring: a dim corona ring outside the rendered sprite,
        # scaled by luminosity.  Drawn before the sprite so it sits behind it.
        lum = lum_box[0]
        if lum > 0.02:
            glow_r = r_shadow * (2.0 + lum * 20.0)
            self.disc(x, y, glow_r, look.core, ring=True)
        return self.sprite(pl)


def _whole(ax: int, ay: int, r: int) -> bool:
    """Is the square of half-size r on (ax, ay) entirely on the view? (If
    not, the sprite is cropped and only valid at this position.)"""
    return ax - r >= -2 and ay - r >= -2 and ax + r <= P.VIEW_W + 2 and ay + r <= P.VIEW_H + 2


def _quant_dir(v: V.Vec, steps: int = 12) -> tuple[np.ndarray, tuple]:
    q = tuple(int(round(c * steps)) for c in v)
    a = np.array(q, np.float64)
    n = np.linalg.norm(a)
    return (a / n if n else np.array([0.0, 0.0, -1.0])), q


def _quant_basis(cam: "Camera", steps: int = 16) -> tuple[np.ndarray, tuple]:
    """Camera axes (right, up, fwd) in world space as matrix columns,
    rounded to 1/steps and made orthonormal again."""
    z = cam.f.to_world((1.0, 0.0, 0.0))
    y = cam.f.to_world((0.0, 0.0, 1.0))
    qz = tuple(int(round(c * steps)) for c in z)
    qy = tuple(int(round(c * steps)) for c in y)
    fz = np.array(qz, np.float64)
    fz /= np.linalg.norm(fz) or 1.0
    fy = np.array(qy, np.float64)
    fy -= fz * fy.dot(fz)
    if np.linalg.norm(fy) < 1e-6:
        fy = np.array([0.0, 0.0, 1.0]) - fz * fz[2]
    fy /= np.linalg.norm(fy) or 1.0
    fx = np.cross(fy, fz)
    if np.dot(fx, cam.f.to_world((0.0, 1.0, 0.0))) < 0:
        fx = -fx
    return np.stack([fx, fy, fz], 1), (qz, qy)


BILLBOARD_PX = 112        # flat pictures: larger ones are drawn at half/quarter res
SPHERE_PX = 96            # larger spheres are rendered at half/quarter res (cheaper to send and to blit)


def quantize_radius(r: float) -> int:
    """Sprite sizes in ~6 % steps above 16 px, so a slowly approaching
    planet is re-sent every few frames rather than every frame."""
    if r <= 16:
        return max(1, int(round(r)))
    return int(round(math.exp(round(math.log(r) / 0.06) * 0.06)))


# key light in camera space (x right, y up, z forward): from the upper left,
# behind the viewer
LIGHT = V.norm((-0.45, 0.65, -0.6))


class Lamp:
    """What lights a view's meshes: raster.lamp's arguments (`d` in camera space),
    rounded, so that a sprite is still the same one when the light barely moved."""
    __slots__ = ("key", "rows")

    def __init__(self, d: V.Vec, key, fill, steps: int = 10) -> None:
        self.key = (tuple(round(c * steps) for c in d), *(tuple(round(c * 16) for c in x) for x in (key, fill)))
        q, k, f = self.key
        self.rows = R.lamp(V.norm(q), [c / 16 for c in k], [c / 16 for c in f])


_KEY_LIGHT = R.lamp(LIGHT)


def edge_color(base: int, heat: int, structure: int, tick: int) -> int:
    if structure <= 0:
        return Color.DIM
    if heat > 100:
        return Color.YELLOW if tick & 1 else Color.RED
    if heat > 60:
        return Color.ORANGE
    return base


def face_material(col, base: int, heat: int | None, structure: int | None,
                  tick: int) -> R.Material:
    """A face's material: its own, a UI palette colour (client meshes), or
    the faction colour (0), tinted by its section's heat and damage."""
    if isinstance(col, R.Material):
        mat = col
    else:
        mat = R.Material(R.UI_RGB[col or base], 0.3)
    if heat is None:
        return mat
    rgb = np.array(mat.rgb, np.float32)
    if structure is not None and structure <= 0:
        rgb = rgb * 0.35
    elif heat > 100:
        rgb = rgb * 0.3 + np.array((255, 220, 60) if tick & 1 else (255, 60, 40)) * 0.7
    elif heat > 60:
        rgb = rgb * 0.5 + np.array((255, 140, 30)) * 0.5
    else:
        return mat
    return R.Material(tuple(int(c) for c in rgb), mat.spec, max(mat.emit, 0.3))


def draw_model(dl: DrawList, cam: Camera, model: int | dict, pos: V.Vec, frame: V.Frame,
               base: int, sect_heat=None, sect_struct=None, thrust: bool = False,
               tick: int = 0, min_px: float = 3.0,
               texture: DF.FlatLook | None = None, obj=None,
               grow_to: float = 0.0) -> tuple[float, float] | None:
    """A model (built-in id or a render-model dict): a solid mesh becomes a
    sprite, a wireframe becomes lines; a dot when it would be under min_px;
    or a flat picture (`texture`) as a billboard. `obj` identifies the
    object across frames (sprite fallback). `grow_to` (px, radius): draw it
    at least this big however far it is (ships in a fight stay visible).
    Returns the projected centre (or None if behind the camera)."""
    m = MODELS[model] if isinstance(model, int) else model
    c = cam.to_cam(pos)
    centre = project(c)
    if centre is None:
        return None
    size_px = FOCAL * m["radius"] / c[2]
    if size_px < grow_to:
        k = m["radius"] * grow_to / size_px / m["radius"]    # (as scaled(), for this view only)
        m = dict(m, vert_array=_vert_array(m) * k,
                 engines=[(e[0] * k, e[1] * k, e[2] * k) for e in m["engines"]])
        size_px = grow_to
    if size_px < min_px:
        dl.flush_meshes()
        dl.dot(centre[0], centre[1], base, 2 if size_px > 1.0 else 1)
        return centre
    if not _on_view(centre[0], centre[1], size_px + 2):
        return centre
    if texture is not None:
        dl.flush_meshes()
        dl.texture(texture, centre[0], centre[1], size_px, obj=obj)
        return centre
    # every vertex at once (numpy); the per-line code works on lists (_points)
    A, t = cam.model_xform(pos, frame)
    pnp = _vert_array(m) @ A + t
    faces = m.get("faces") or []
    fa = _face_arrays(faces) if faces else None
    side = _face_sides(fa, pnp, A) if faces else None
    front = fa.two | (side < 0.0) if faces else None
    sprite = None
    if faces and dl.sprites is not None:
        sprite = _mesh_sprite(dl, m, fa, pnp, side, front, A, base, sect_heat, sect_struct,
                              tick, centre, obj if obj is not None else ("mesh", id(faces)))
    if callable(sprite):
        share = dl._slide / P.SLIDE_ONE          # (drawn later: as it is now)

        def finish(data):
            with dl.sliding(share):
                _emit_model(dl, sprite(data), cam, m, pos, frame, base, sect_heat, sect_struct,
                            thrust, tick, size_px, pnp, faces, front)
        dl.meshes.add(finish)
    else:
        dl.flush_meshes()
        _emit_model(dl, sprite, cam, m, pos, frame, base, sect_heat, sect_struct,
                    thrust, tick, size_px, pnp, faces, front)
    return centre


def _emit_model(dl, sprite, cam, m, pos, frame, base, sect_heat, sect_struct,
                thrust, tick, size_px, pnp, faces, front):
    if thrust:                               # over the hull: added first
        for e in m["engines"]:
            p = project(cam.to_cam(V.add(pos, frame.to_world(e))))
            if p:
                dl.dot(p[0], p[1], Color.ORANGE if tick & 1 else Color.YELLOW,
                       max(1, min(4, int(size_px / 6))))
    if sprite is not None:
        dl.sprite(sprite)
        return
    pts = _points(pnp)
    front = front.tolist() if faces else None
    if faces:                                # no sprite: the visible face outlines
        seen = set()
        for i, f in enumerate(faces):
            if not front[i]:
                continue
            col = f[4] if isinstance(f[4], int) and f[4] else base
            for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
                if (min(a, b), max(a, b)) not in seen:
                    seen.add((min(a, b), max(a, b)))
                    dl.add(line3(pts[a], pts[b], col))
    for e in m["edges"]:
        a, b, sec = e[0], e[1], e[2]
        if front is not None and len(e) > 4 and e[4] and not any(front[i] for i in e[4]):
            continue                         # on faces that are all turned away
        col = e[3] if len(e) > 3 and e[3] else base
        if sect_heat is not None and sec is not None:
            col = edge_color(col, sect_heat[sec], sect_struct[sec], tick)
        dl.add(line3(pts[a], pts[b], col))


def _vert_array(m: dict) -> np.ndarray:
    """A model's vertices as an (n, 3) array (kept with the model)."""
    v = m.get("vert_array")
    if v is None:
        v = m["vert_array"] = np.asarray(m["verts"], np.float64).reshape(-1, 3)
    return v


def _points(pnp: np.ndarray) -> list[V.Vec]:
    return [tuple(p) for p in pnp.tolist()]


class _FaceArrays:
    """A face list as arrays: corner indices, model-space normals, corner
    normals and the two-sided flags (built once per model)."""
    __slots__ = ("idx", "fn", "corner", "two", "i0", "indices", "faces", "looks")

    def __init__(self, faces) -> None:
        self.idx = np.array([f[:3] for f in faces], np.intp).reshape(-1, 3)
        self.i0 = self.idx[:, 0]
        self.indices = np.arange(self.idx.size, dtype=np.uint32).reshape(-1, 3)
        self.fn = np.array([f[6] for f in faces], np.float64).reshape(-1, 3)
        self.corner = np.array([f[7] for f in faces], np.float64).reshape(-1, 3, 3)
        self.two = np.array([bool(f[5]) for f in faces], bool)
        self.faces = faces
        self.looks: dict[tuple, tuple[np.ndarray, np.ndarray]] = {}

    def look(self, base: int, tints: tuple | None) -> tuple[np.ndarray, np.ndarray]:
        """Every face's material, in a base colour and the sections' _tint()s:
        its number (_material_id) and its row (raster.material_rows)."""
        hit = self.looks.get((base, tints))
        if hit is None:
            if len(self.looks) >= 64:
                self.looks.clear()
            mats = [_material(f[4], base, tints[f[3]] if tints is not None and f[3] is not None
                              else 0) for f in self.faces]
            hit = self.looks[base, tints] = (np.array([_material_id(m) for m in mats], np.int64),
                                             R.material_rows(mats))
        return hit


_FACE_ARRAYS: dict[int, tuple[list, _FaceArrays]] = {}


def _face_arrays(faces) -> _FaceArrays:
    hit = _FACE_ARRAYS.get(id(faces))
    if hit is not None and hit[0] is faces:
        return hit[1]
    if len(_FACE_ARRAYS) >= 512:             # custom models come and go with players
        _FACE_ARRAYS.clear()
    fa = _FaceArrays(faces)
    _FACE_ARRAYS[id(faces)] = (faces, fa)    # holding `faces` keeps its id unique
    return fa


def _face_sides(fa: _FaceArrays, pts: np.ndarray, A: np.ndarray) -> np.ndarray:
    """Per face: negative if its outward side faces the camera, positive if
    it is turned away. The model-space normal is carried into camera space
    as a direction, which keeps it outward whatever the frame's handedness."""
    return ((fa.fn @ A) * pts[fa.i0]).sum(1)


def _clip_tri(vs: list) -> list:
    """Clip a camera-space triangle [(point, normal)] x 3 to z >= NEAR;
    returns 0-2 triangles (normals interpolated)."""
    out = []
    for i, (p, n) in enumerate(vs):
        q, m = vs[(i + 1) % 3]
        if p[2] >= NEAR:
            out.append((p, n))
        if (p[2] >= NEAR) != (q[2] >= NEAR):
            t = (NEAR - p[2]) / (q[2] - p[2])
            x = V.add(p, V.mul(V.sub(q, p), t))
            out.append(((x[0], x[1], NEAR),          # exactly on the plane (no round-off
                        V.norm(V.add(n, V.mul(V.sub(m, n), t)))))   # just behind it)
    return [(out[0], out[i], out[i + 1]) for i in range(1, len(out) - 1)]


def _tint(heat: int | None, structure: int | None, tick: int) -> int:
    """Which of face_material's tints a section gets (0: none)."""
    if heat is None:
        return 0
    if structure is not None and structure <= 0:
        return 1
    if heat > 100:
        return 2 + (tick & 1)
    return 4 if heat > 60 else 0


# face_material arguments that give each tint
_TINT_ARGS = {0: (None, None, 0), 1: (0, 0, 0), 2: (101, 1, 0), 3: (101, 1, 1), 4: (61, 1, 0)}
_MATERIALS: dict[tuple, R.Material] = {}


def _material(col, base: int, tint: int) -> R.Material:
    key = (col, base, tint)
    mat = _MATERIALS.get(key)
    if mat is None:
        if len(_MATERIALS) >= 4096:
            _MATERIALS.clear()
        mat = _MATERIALS[key] = face_material(col, base, *_TINT_ARGS[tint])
    return mat


_MATERIAL_IDS: dict[R.Material, int] = {}


def _material_id(mat: R.Material) -> int:
    """A number for a material: equal materials have the same one, for good
    (sprite keys hold them). There are only so many: the built-in models'
    and the UI colours, times the tints."""
    return _MATERIAL_IDS.setdefault(mat, len(_MATERIAL_IDS))


def _mesh_sprite(dl: DrawList, m: dict, fa: _FaceArrays, pnp: np.ndarray, side: np.ndarray,
                 front: np.ndarray, A: np.ndarray, base: int, sect_heat, sect_struct, tick: int,
                 centre, obj):
    """Render the visible faces (smooth-lit, z-buffered, anti-aliased) and
    detail edges into a sprite. The cache key is the projected shape at
    sprite resolution plus the face materials, so a model that holds still
    on screen (your own ship in the chase view) is rendered and sent once;
    the triangles themselves are only built when it has to be rendered."""
    zs = pnp[:, 2]
    behind = zs < NEAR
    if behind.all():
        return None                          # wholly behind the camera
    clip = bool(behind.any())                # straddles it: clip at the near plane
    with np.errstate(divide="ignore", invalid="ignore"):
        px = CX + FOCAL * pnp[:, 0] / zs
        py = CY - FOCAL * pnp[:, 1] / zs
    ax, ay = int(round(centre[0])), int(round(centre[1]))
    lamp = dl.lamp
    light = _KEY_LIGHT if lamp is None else lamp.rows
    tints = (tuple(_tint(h, sect_struct[k] if sect_struct is not None else None, tick)
                   for k, h in enumerate(sect_heat)) if sect_heat is not None else None)
    shown = np.flatnonzero(front)
    nface = len(shown)
    mat_ids, mat_rows = fa.look(base, tints)

    def camera_normals():
        cn = fa.corner @ A
        cn[side > 0.0] *= -1.0               # light the side facing the viewer
        return cn

    def triangles() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        idx, normals = fa.idx[shown], camera_normals()[shown]
        if not clip:
            return np.stack((px, py, zs), 1)[idx], normals, mat_rows[shown]
        corners, ns, rows = [], [], []
        for p, n, row in zip(pnp[idx].tolist(), normals.tolist(), mat_rows[shown]):
            vs = list(zip(p, n))
            for t in [vs] if all(c[2] >= NEAR for c in p) else _clip_tri(vs):
                corners.append([(*project(c), c[2]) for c, _ in t])
                ns.append([n for _, n in t])
                rows.append(row)
        T = len(rows)
        return (np.array(corners, np.float64).reshape(T, 3, 3),
                np.array(ns, np.float64).reshape(T, 3, 3),
                np.array(rows, np.float64).reshape(T, 5))

    lines, line_cols = [], []
    if m["edges"]:
        pts, facing = _points(pnp), front.tolist()
    for e in m["edges"]:
        if len(e) > 4 and e[4] and not any(facing[i] for i in e[4]):
            continue
        col = e[3] if len(e) > 3 and e[3] else base
        if sect_heat is not None and e[2] is not None:
            col = edge_color(col, sect_heat[e[2]], sect_struct[e[2]], tick)
        a, b = pts[e[0]], pts[e[1]]
        if a[2] < NEAR or b[2] < NEAR:
            seg = _clip_near(a, b)
            if seg is None:
                continue
            a, b = seg
        lines.append(((project(a) + (a[2],), project(b) + (b[2],)), R.UI_RGB[col]))
        line_cols.append(col)
    if clip:   # the key and the size come from what is actually drawn
        tris = triangles()
        drawn = np.concatenate((tris[0][:, :, :2].reshape(-1, 2),
                                np.array([p[:2] for ln in lines for p in ln[0]],
                                         np.float64).reshape(-1, 2)))
        if not len(drawn):
            return None
        sx, sy = drawn[:, 0], drawn[:, 1]
    else:
        if not nface and not lines:
            return None
        tris = None
        sx, sy = px, py
    x0, y0 = float(sx.min()), float(sy.min())
    x1, y1 = float(sx.max()), float(sy.max())
    extent = R.clipped_extent(x0, y0, x1, y1, P.VIEW_W, P.VIEW_H)
    s = 1 << R.pick_scale(extent, MESH_SPRITE_PX)
    whole = x0 >= -2 and y0 >= -2 and x1 <= P.VIEW_W + 2 and y1 <= P.VIEW_H + 2
    q = 2.0 / s                              # half-pixel steps at sprite resolution
    shape = np.rint(np.concatenate((sx - ax, sy - ay)) * q).astype(np.int64).tobytes()
    key = ("mesh", id(fa.faces), s, shape, mat_ids[shown].tobytes(), tuple(line_cols),
           lamp and lamp.key, *(() if whole else (ax, ay)))

    def render():
        return R.mesh_rgba(tris if tris is not None else triangles(), lines,
                           light, P.VIEW_W, P.VIEW_H, MESH_SPRITE_PX)

    batch = dl.meshes
    if batch is not None and not clip and not lines and batch.gpu.fits(len(px), len(fa.faces)):
        unpack = None
        if key not in dl.sprites.by_key and dl.sprites.sent < dl.sprites.budget:
            # Keep the CPU's exact visibility and normal rounding. The shader
            # fetches each corner through the resident model's vertex indices.
            model_key = fa, base, tints or ()
            unpack = batch.tile(model_key, fa, mat_rows, shown, px, py, zs, camera_normals(),
                                light, MESH_SPRITE_PX)

        def finish(data):
            # Recheck the live cache: an earlier sprite may have evicted
            # this key, or consumed the remaining bandwidth.
            return dl.place(obj, key, (ax, ay), render if unpack is None else lambda: unpack(data))
        return finish
    dl.flush_meshes()
    return dl.place(obj, key, (ax, ay), render)


MESH_SPRITE_PX = 96          # larger meshes are rendered at half/quarter res (cheaper to send and to blit)


STATION_SPIN_STEP = 2 * math.pi / 64


def draw_station(dl: DrawList, cam: Camera, pos: V.Vec, radius_m: float, tick: int,
                 model: dict | None = None) -> None:
    c = cam.to_cam(pos)
    p = project(c)
    if p is None:
        return
    size_px = FOCAL * radius_m / c[2]
    if size_px < 4:
        dl.flush_meshes()
        dl.dot(p[0], p[1], Color.CYAN, 2)
        return
    if not _on_view(p[0], p[1], size_px + 2):
        return
    if model is not None:
        # spin the station model slowly about its up axis
        # (in 64 steps a turn, so its sprite changes about once a second)
        spin = round(tick * 0.01 / STATION_SPIN_STEP) * STATION_SPIN_STEP
        f = V.Frame((math.cos(spin), math.sin(spin), 0.0))
        draw_model(dl, cam, scaled(model, radius_m), pos, f, Color.CYAN, min_px=0.0,
                   obj=("station", id(model)))
        return
    # ring in a plane whose normal is skewed off every axis, so it never
    # reads as a flat line from the usual approach directions; slowly
    # spinning, with spokes and an axial spine
    n = 12
    spin = tick * 0.01
    u, w = _STATION_U, _STATION_W
    ring = []
    for i in range(n):
        a = spin + i * math.tau / n
        ca, sa = radius_m * math.cos(a), radius_m * math.sin(a)
        ring.append(V.add(pos, V.add(V.mul(u, ca), V.mul(w, sa))))
    rc = [cam.to_cam(q) for q in ring]
    for i in range(n):
        dl.add(line3(rc[i], rc[(i + 1) % n], Color.CYAN))
    hub = cam.to_cam(pos)
    for i in range(0, n, 3):
        dl.add(line3(hub, rc[i], Color.DKCYAN))
    axis = V.mul(_STATION_N, radius_m * 0.6)
    top = cam.to_cam(V.add(pos, axis))
    bot = cam.to_cam(V.sub(pos, axis))
    dl.add(line3(top, bot, Color.DKCYAN))
    dl.disc(p[0], p[1], max(1.0, size_px * 0.12), Color.GREEN if tick & 8 else Color.DKGREEN)


_STATION_N = V.norm((0.55, 0.45, 0.70))                 # ring axis
_STATION_U = V.norm(V.cross(_STATION_N, (0.0, 0.0, 1.0)))
_STATION_W = V.cross(_STATION_N, _STATION_U)


STAR_LOST = {Color.WHITE: 150.0, Color.GREY: 80.0, Color.DIM: 32.0}   # background light that hides one


@dataclass(frozen=True)
class HoleView:
    """Black-hole lensing, redshift/blueshift, and horizon sky collapse for one frame."""
    dir_world: V.Vec   # unit vector from viewer toward the black hole center
    theta_e: float     # Einstein angular radius (rad) outside the visual shadow
    beta: float        # relativistic sky-collapse parameter (0..0.98)
    z_shift: float     # gravitational color shift strength (0..1)


def _shift_star_color(col: int, shift: float) -> int | None:
    """Gravitational blueshift (shift > 0) or redshift (shift < 0) of a star."""
    if shift > 0.15:
        if col == Color.DIM:
            return Color.BLUE if shift > 0.55 else Color.GREY
        if col == Color.GREY:
            return Color.CYAN if shift > 0.6 else Color.LTBLUE
        return Color.WHITE if shift > 0.65 else Color.CYAN
    if shift < -0.15:
        if col == Color.DIM:
            return None if shift < -0.6 else Color.DKRED
        if col == Color.GREY:
            return Color.DKRED if shift < -0.6 else Color.RED
        return Color.DKRED if shift < -0.75 else Color.RED if shift < -0.45 else Color.ORANGE
    return col


class Starfield:
    """Fixed background stars (directions only) for one sector."""

    def __init__(self, seed: int) -> None:
        rng = random.Random(seed)
        self.stars: list[tuple[V.Vec, int, int]] = []
        for _ in range(STAR_COUNT):
            z = rng.uniform(-1.0, 1.0)
            a = rng.uniform(0.0, math.tau)
            r = math.sqrt(1.0 - z * z)
            b = rng.random()
            col, size = ((Color.WHITE, 2) if b > 0.93 else (Color.WHITE, 1) if b > 0.7
                         else (Color.GREY, 1) if b > 0.35 else (Color.DIM, 1))
            self.stars.append(((r * math.cos(a), r * math.sin(a), z), col, size))
        self.dirs = np.array([d for d, _, _ in self.stars], np.float64)

    def draw(self, dl: DrawList, cam: Camera, light=None, hole: HoleView | None = None) -> None:
        """`light`: (x, y) -> how bright the background is there (glow.light_at):
        the stars dimmer than that are lost in it."""
        # directions are unit vectors: push them out to "infinity" so the
        # near-plane test does not cull them; all stars projected at once
        u = self.dirs @ cam.matrix().T
        shifts = None
        if hole is not None:
            u_bh = np.asarray(cam.dir_to_cam(hole.dir_world), np.float64)
            u_out = -u_bh
            cos_out = np.clip(u @ u_out, -1.0, 1.0)
            if hole.z_shift > 0.0:
                shifts = (hole.z_shift * cos_out).tolist()
            if hole.theta_e > 0.0:
                u_b = np.clip(-cos_out, -1.0, 1.0)
                beta_ang = np.arccos(u_b)
                theta = 0.5 * (beta_ang + np.sqrt(beta_ang * beta_ang + 4.0 * hole.theta_e * hole.theta_e))
                perp = u - u_b[:, None] * u_bh
                pnorm = np.linalg.norm(perp, axis=1, keepdims=True)
                ok_p = pnorm[:, 0] > 1e-6
                u_lens = np.cos(theta)[:, None] * u_bh + np.sin(theta)[:, None] * (
                    perp / np.maximum(pnorm, 1e-6))
                u = np.where(ok_p[:, None], u_lens, u)
            if hole.beta > 0.0:
                cos_p = np.clip(u @ u_out, -1.0, 1.0)
                cos_new = np.clip((cos_p + hole.beta) / (1.0 + hole.beta * cos_p), -1.0, 1.0)
                sin_new = np.sqrt(np.maximum(0.0, 1.0 - cos_new * cos_new))
                perp = u - cos_p[:, None] * u_out
                pnorm = np.linalg.norm(perp, axis=1, keepdims=True)
                ok_p = pnorm[:, 0] > 1e-6
                u_ab = cos_new[:, None] * u_out + sin_new[:, None] * (
                    perp / np.maximum(pnorm, 1e-6))
                u = np.where(ok_p[:, None], u_ab, u)
        c = u * STAR_DISTANCE
        z = c[:, 2]
        with np.errstate(divide="ignore", invalid="ignore"):
            x = CX + FOCAL * c[:, 0] / z
            y = CY - FOCAL * c[:, 1] / z
        ok = (z >= NEAR) & (x >= 0) & (x < P.VIEW_W) & (y >= 0) & (y < P.VIEW_H)
        idx = np.flatnonzero(ok).tolist()
        xs, ys = x[idx].tolist(), y[idx].tolist()
        for i, sx, sy in zip(idx, xs, ys):
            _, orig_col, size = self.stars[i]
            if (hole is None or hole.beta <= 0.25) and light is not None and light(sx, sy) > STAR_LOST[orig_col]:
                continue
            col = _shift_star_color(orig_col, shifts[i]) if shifts is not None else orig_col
            if col is None:
                continue
            if not dl.dot(sx, sy, col, size) and dl.full:
                break
        if hole is not None and hole.beta > 0.25:
            # Horizon / photon-sphere rim enclosing the compressed sky window
            ref = (0.0, 1.0, 0.0) if abs(u_out[1]) < 0.9 else (1.0, 0.0, 0.0)
            e1 = V.norm(V.cross(tuple(u_out), ref))
            e2 = V.cross(tuple(u_out), e1)
            sin_r = math.sqrt(max(0.0, 1.0 - hole.beta * hole.beta))
            ring_col = Color.ORANGE if hole.beta >= 0.7 else Color.RED
            for k in range(32):
                a = k * (math.tau / 32.0)
                ca, sa = math.cos(a), math.sin(a)
                pt = (hole.beta * float(u_out[0]) + sin_r * (ca * e1[0] + sa * e2[0]),
                      hole.beta * float(u_out[1]) + sin_r * (ca * e1[1] + sa * e2[1]),
                      hole.beta * float(u_out[2]) + sin_r * (ca * e1[2] + sa * e2[2]))
                if pt[2] <= 1e-4:
                    continue
                rx = CX + FOCAL * pt[0] / pt[2]
                ry = CY - FOCAL * pt[1] / pt[2]
                if 0 <= rx < P.VIEW_W and 0 <= ry < P.VIEW_H:
                    if not dl.dot(rx, ry, ring_col, 1) and dl.full:
                        break


def _hash3(i: int, j: int, k: int) -> int:
    h = (i * 73856093) ^ (j * 19349663) ^ (k * 83492791)
    h = (h ^ (h >> 13)) * 0x5BD1E995
    return (h ^ (h >> 15)) & 0xFFFFFFFF


def draw_dust(dl: DrawList, cam: Camera, origin: V.Vec) -> None:
    """Sparse lattice of dust motes around the ship, so motion is visible
    even in empty space. `origin` is the ship's sector position (it fixes
    the lattice); the camera is relative to the ship."""
    ci = [int(math.floor(origin[a] / DUST_CELL)) for a in range(3)]
    for i in range(ci[0] - 2, ci[0] + 3):
        for j in range(ci[1] - 2, ci[1] + 3):
            for k in range(ci[2] - 2, ci[2] + 3):
                h = _hash3(i, j, k)
                if h & 3:
                    continue           # ~1 in 4 cells has a mote
                q = ((i + ((h >> 4) & 255) / 256) * DUST_CELL,
                     (j + ((h >> 12) & 255) / 256) * DUST_CELL,
                     (k + ((h >> 20) & 255) / 256) * DUST_CELL)
                rel = V.sub(q, origin)
                if V.length(rel) > DUST_RANGE:
                    continue
                p = project(cam.to_cam(rel))
                if p is not None:
                    dl.dot(p[0], p[1], Color.DIM, 1)


ROCK_CELL = 3000.0              # m, asteroid lattice inside a field
ROCK_RANGE = 9000.0


def draw_rocks(dl: DrawList, cam: Camera, origin: V.Vec, seed: int) -> None:
    """Asteroids around a ship inside a field: a hashed lattice (like the
    dust), rocks of 30-200 m. `origin` is the ship's sector position."""
    ci = [int(math.floor(origin[a] / ROCK_CELL)) for a in range(3)]
    n = int(ROCK_RANGE / ROCK_CELL)
    rocks = []
    for i in range(ci[0] - n, ci[0] + n + 1):
        for j in range(ci[1] - n, ci[1] + n + 1):
            for k in range(ci[2] - n, ci[2] + n + 1):
                h = _hash3(i ^ seed, j, k)
                if h & 3:
                    continue
                q = ((i + ((h >> 4) & 255) / 256) * ROCK_CELL,
                     (j + ((h >> 12) & 255) / 256) * ROCK_CELL,
                     (k + ((h >> 20) & 255) / 256) * ROCK_CELL)
                rel = V.sub(q, origin)
                d = V.length(rel)
                if d <= ROCK_RANGE:
                    rocks.append((d, rel, 30.0 + ((h >> 28) & 15) * 11.0, h))
    rocks.sort(key=lambda r: r[0])
    for _, rel, size, h in rocks:
        c = cam.to_cam(rel)
        p = project(c)
        if p is None:
            continue
        r = FOCAL * size / c[2]
        if r < 1.5:
            dl.dot(p[0], p[1], Color.GREY, 1)
        elif dl.sprites is not None:
            dl.sphere(DF.rock((h >> 8) % DF.ROCK_VARIANTS), p[0], p[1], r, cam, None,
                      obj=("rock", h), fallback=Color.BROWN)
        else:
            dl.disc(p[0], p[1], r, Color.BROWN)
            dl.disc(p[0], p[1], r, Color.GREY, ring=True)


# --------------------------------------------------------------------------
# weapons fire and explosions (fx.py makes the pictures)
# --------------------------------------------------------------------------
BOLT_MAX_PX = 64.0
_BOLT_LINE = {3: Color.YELLOW, FX.DISRUPTOR_STYLE: Color.GREEN,
              FX.SOLAR_STYLE: Color.WHITE, FX.ARC_STYLE: Color.PURPLE}   # else a laser: red


def _bolt_line(team: int, style: int) -> int:
    """The plain line for a bolt (no sprite): its weapon's colour, as fx.BOLT_RGB."""
    return _BOLT_LINE.get(style, Color.RED)


def _clip_near(a: V.Vec, b: V.Vec) -> tuple[V.Vec, V.Vec] | None:
    """Camera-space segment a-b cut at the near plane (None: all behind)."""
    if a[2] < NEAR and b[2] < NEAR:
        return None
    if a[2] < NEAR:
        t = (NEAR - a[2]) / (b[2] - a[2])
        x = V.add(a, V.mul(V.sub(b, a), t))
        a = (x[0], x[1], NEAR)               # exactly on the plane (see _clip_tri)
    elif b[2] < NEAR:
        t = (NEAR - b[2]) / (a[2] - b[2])
        x = V.add(b, V.mul(V.sub(a, b), t))
        b = (x[0], x[1], NEAR)
    return a, b


def draw_bolt(dl: DrawList, cam: Camera, tail: V.Vec, head: V.Vec, team: int, obj=None,
              style: int = 0, own: tuple | None = None, stream: bool = False) -> None:
    """A laser bolt streaking from tail to head (positions relative to the
    viewer): a glowing sprite along its screen direction. `own`: the
    viewer's own shot (Sim._bolt_seen), drawn between its gun, which stays put
    on screen as the ship turns, and its aim point, which does not. `stream`:
    several shots as one (Sim._streams), so what is past BOLT_MAX_PX is a plain line."""
    seg = _clip_near(cam.to_cam(tail), cam.to_cam(head))
    if seg is None:
        return
    ct, ch = seg
    pt, ph = project(ct), project(ch)
    if pt is None or ph is None:
        return
    if own is None:
        st, sh = ((c[2] - cam.back) / c[2] for c in seg)
    else:
        z = cam.dir_to_cam(own[0])[2]
        st, sh = own[1] * z / ct[2], own[2] * z / ch[2]
    n = math.hypot(ph[0] - pt[0], ph[1] - pt[1])
    st = sh + (st - sh) * min(1.0, BOLT_MAX_PX / max(n, 1.0))      # (a long streak is cut)
    with dl.sliding((max(-2.0, min(2.0, st)) + max(-2.0, min(2.0, sh))) / 2):
        if stream and n > BOLT_MAX_PX and dl.sprites is not None:
            f = 1.0 - BOLT_MAX_PX / n                    # of the way on screen from tail to head
            k = f * ct[2] / (ch[2] + f * (ct[2] - ch[2]))    # ... and in space
            dl.add(line3(ct, V.add(ct, V.mul(V.sub(ch, ct), k)), _bolt_line(team, style)))
        _bolt_sprite(dl, ct, ch, pt, ph, team, obj, style)


def _bolt_sprite(dl: DrawList, ct: V.Vec, ch: V.Vec, pt, ph, team: int, obj, style: int) -> None:
    if dl.sprites is None:
        dl.add(line3(ct, ch, _bolt_line(team, style)))
        return
    dx, dy = ph[0] - pt[0], ph[1] - pt[1]
    n = math.hypot(dx, dy)
    if n > BOLT_MAX_PX:                         # keep the head end of a long streak
        pt = (ph[0] - dx * BOLT_MAX_PX / n, ph[1] - dy * BOLT_MAX_PX / n)
        n = BOLT_MAX_PX
    lq = FX.bolt_length(n)
    ang = int(round(math.atan2(dy, dx) / (2 * math.pi) * FX.BOLT_ANGLES)) % FX.BOLT_ANGLES \
        if n >= 1 else 0
    mx, my = (ph[0] + pt[0]) / 2, (ph[1] + pt[1]) / 2
    if not _on_view(mx, my, n / 2 + 4):
        return
    ax, ay = int(round(mx)), int(round(my))
    # the look is the weapon's, not the shooter's: one sprite whoever fires it
    pl = dl.place(obj or ("bolt", ax, ay), ("bolt", ang, lq, style), (ax, ay),
                  lambda: FX.bolt(0, ang, lq, style).at(ax, ay))
    if pl is None:
        dl.add(line3(ct, ch, _bolt_line(team, style)))
    else:
        dl.sprite(pl)


MOTOR_SIZE_M = {0: 9.0, 1: 16.0, 2: 6.0}     # glow radius by launcher style


def draw_rocket(dl: DrawList, cam: Camera, head: V.Vec, trail: list[V.Vec], burning: bool,
                rid: int, style: int = 0) -> None:
    """A rocket: a glowing motor and a trail of exhaust puffs thinning into
    smoke (trail: older positions relative to the viewer, oldest first)."""
    c = cam.to_cam(head)
    p = project(c)
    if dl.sprites is None:
        with dl.sliding(cam.slide(head)):
            if trail:
                dl.add(line3(cam.to_cam(trail[-1]), c, Color.ORANGE))
            if p:
                dl.dot(p[0], p[1], Color.YELLOW, 2)
        return
    if p is not None and _on_view(p[0], p[1], 8):
        size = MOTOR_SIZE_M.get(style, 9.0)
        rq = max(2, min(int(size), FX.quantize_px(FOCAL * size / c[2])))
        ax, ay = int(round(p[0])), int(round(p[1]))
        pl = dl.place(("rk", rid), ("motor", rq, burning, style), (ax, ay),
                      lambda: FX.motor(rq, burning, style).at(ax, ay))
        with dl.sliding(cam.slide(head)):
            if pl is None or not dl.sprite(pl):
                dl.dot(p[0], p[1], Color.YELLOW, 2)
    # puffs at the recorded positions and half way between them
    pts = trail + [head]
    puffs = []
    for i in range(len(pts) - 1):
        puffs += [pts[i], V.mul(V.add(pts[i], pts[i + 1]), 0.5)]
    nq = len(puffs)
    for i, q in enumerate(reversed(puffs)):    # newest first
        age = min(FX.TRAIL_AGES - 1, i * FX.TRAIL_AGES // max(1, nq))
        cq = cam.to_cam(q)
        pq = project(cq)
        if pq is None or not _on_view(pq[0], pq[1], 6):
            continue
        r = FOCAL * (3.0 + 2.0 * age) / cq[2]
        if r < 1.2:
            if i < 2:                          # far away: just the hot end
                with dl.sliding(cam.slide(q)):
                    dl.dot(pq[0], pq[1], Color.ORANGE, 1)
            continue
        rq = min(12, FX.quantize_px(r))
        ax, ay = int(round(pq[0])), int(round(pq[1]))
        seed = (rid + i) % 3
        pl = dl.place(("rkp", rid, i), ("puff", rq, age, seed), (ax, ay),
                      lambda rq=rq, age=age, seed=seed, ax=ax, ay=ay:
                      FX.puff(rq, age, seed).at(ax, ay))
        if pl is not None:
            with dl.sliding(cam.slide(q)):
                dl.sprite(pl)


def draw_explosion(dl: DrawList, cam: Camera, pos: V.Vec, kind: int, size_m: float,
                   frame: int, shield: bool, eid: int, max_px: float) -> None:
    """One frame of an explosion of radius size_m (relative position pos)."""
    c = cam.to_cam(pos)
    p = project(c)
    if p is None:
        return
    r = min(max_px, FOCAL * size_m / c[2])
    ext = r * (1.7 if shield else 1.4)
    if not _on_view(p[0], p[1], ext):
        return
    nfr = FX.frames_for(kind)
    if dl.sprites is None or r < 1.5:
        col = Color.LTBLUE if shield and frame < nfr // 2 else (
            Color.WHITE if frame == 0 else Color.YELLOW if frame < nfr // 3 else Color.ORANGE)
        if r < 1.5:
            dl.dot(p[0], p[1], col, 2 if frame < nfr // 2 else 1)
        else:
            dl.disc(p[0], p[1], max(2.0, r * 0.6), col)
        return
    rq = FX.quantize_px(r)
    seed = eid % 3
    ax, ay = int(round(p[0])), int(round(p[1]))
    pl = dl.place(("fx", eid), ("fx", kind, frame, rq, seed, shield), (ax, ay),
                  lambda: FX.explosion(kind, frame, rq, seed, shield).at(ax, ay))
    if pl is None:
        dl.disc(p[0], p[1], max(2.0, r * 0.6), Color.ORANGE)
    else:
        dl.sprite(pl)


MARK_MAX_PX = 45.0             # a mission's place this large needs no mark


def bracket_or_arrow(dl: DrawList, cam: Camera, pos: V.Vec, radius: float,
                     color: int, min_px: float = 0.0) -> bool:
    """Target marker. Returns True if the target is on screen. `min_px`:
    the least radius it is drawn at (draw_model grow_to), so the bracket
    goes round it."""
    c = cam.to_cam(pos)
    p = project(c)
    if p is not None and _on_view(p[0], p[1]):
        half = max(5, min(60, int(max(FOCAL * radius / c[2], min_px)) + 4))
        dl.add(Prim(Op.BRACKET, (color, _i16(p[0]), _i16(p[1]), half)))
        return True
    # off screen: arrow on the view edge pointing toward it (screen angle,
    # 0 = right, 64 = down, like a u8 heading)
    ang = math.atan2(-c[1], c[0]) if (c[0] or c[1]) else 0.0
    dl.add(Prim(Op.ARROW, (color, int(round(ang * 256 / math.tau)) & 0xFF)))
    return False


def mission_mark(dl: DrawList, cam: Camera, pos: V.Vec, radius: float, color: int) -> None:
    """bracket_or_arrow for a place or ship a mission leads to; nothing once it
    fills a good part of the view."""
    c = cam.to_cam(pos)
    p = project(c)
    if p is None or not _on_view(p[0], p[1]) or FOCAL * radius / c[2] <= MARK_MAX_PX:
        bracket_or_arrow(dl, cam, pos, radius, color)


def crosshair(dl: DrawList, cam: Camera, pos: V.Vec, frame: V.Frame, third: bool,
              color: int = Color.GREEN) -> None:
    """The aim point: green, red while the selected weapon has a firing
    solution (it would hit the locked target / lock a round on)."""
    if third:
        p = project(cam.to_cam(V.add(pos, V.mul(frame.fwd, AIM_DIST))))
    else:
        p = (CX, CY)
    if p is not None and _on_view(p[0], p[1]):
        dl.add(Prim(Op.CROSS, (color, _i16(p[0]), _i16(p[1]), 6)))


def radar(rel: V.Vec, frame: V.Frame, rng_m: float) -> tuple[int, int, int]:
    """Body-frame radar plot (-63..63 per axis), square-root range scale."""
    d = V.length(rel)
    if d < 1e-6:
        return 0, 0, 0
    b = frame.to_body(rel)
    k = 63.0 * min(1.0, math.sqrt(d / rng_m)) / d
    clamp = lambda v: max(-63, min(63, int(round(v * k))))   # noqa: E731
    return clamp(b[1]), clamp(b[0]), clamp(b[2])
