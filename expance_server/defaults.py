"""The default ExpanCE art set: palette, ships, station, planets, stars,
asteroids and nebulae, all generated here from code (no image files).

Everything is original to ExpanCE and released under CC0 1.0 (see
DEFAULT_ART.md). It is what every player sees unless their own asset pack
replaces a piece of it for them, and it is the only art the server uses
for anything other players or recordings could see.

Models are (fwd, right, up) like client meshes; faces carry a Material or
0 (the ship's faction colour). Textures for round bodies are
equirectangular RGB maps that raster.sphere_rgba wraps onto a lit sphere.
"""
from __future__ import annotations

import colorsys
import dataclasses
import math
import random
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable

import numpy as np

from . import protocol as P
from .raster import Material, Palette

# --------------------------------------------------------------------------
# palette: 16 ramps of 14 shades (dark to light) + 12 neutral greys = 236
# --------------------------------------------------------------------------
RAMPS = (   # hue (deg), saturation
    (0, 0.70), (16, 0.80), (30, 0.85), (44, 0.85), (56, 0.80), (85, 0.55),
    (125, 0.50), (160, 0.55), (186, 0.60), (204, 0.65), (222, 0.60), (248, 0.55),
    (275, 0.50), (310, 0.50), (30, 0.25), (215, 0.18),
)
SHADES = 14
GREYS = 12


def _art_palette() -> np.ndarray:
    out = []
    for hue, sat in RAMPS:
        for i in range(SHADES):
            t = i / (SHADES - 1)
            light = 0.05 + 0.88 * t
            s = sat * (1.0 - 0.55 * abs(2 * t - 1) ** 2)     # paler at the ends
            r, g, b = colorsys.hls_to_rgb(hue / 360.0, light, s)
            out.append((round(r * 255), round(g * 255), round(b * 255)))
    for i in range(GREYS):
        v = round(8 + 247 * i / (GREYS - 1))
        out.append((v, v, v))
    assert len(out) == P.ART_COLORS
    return np.array(out, np.int32)


ART_PALETTE = _art_palette()
PALETTE = Palette(ART_PALETTE)


def palette_from_asset(value: bytes) -> tuple[Palette | None, str | None]:
    """An asset pack's palette (format 4: u8 count, count x RGB): entries
    20.. replaced, the rest default. Returns (palette, problem)."""
    if len(value) < 2 or value[0] != P.AssetFormat.PALETTE:
        return None, "not a palette"
    n = value[1]
    if not 1 <= n <= P.ART_COLORS or len(value) != 2 + 3 * n:
        return None, "bad palette size"
    art = ART_PALETTE.copy()
    art[:n] = np.frombuffer(value[2:], np.uint8).reshape(n, 3)
    return Palette(art), None


# --------------------------------------------------------------------------
# noise
# --------------------------------------------------------------------------
def _hash(ix: np.ndarray, iy: np.ndarray, iz: np.ndarray, seed: int) -> np.ndarray:
    h = (ix.astype(np.uint32) * np.uint32(0x8DA6B343) ^ iy.astype(np.uint32) * np.uint32(0xD8163841)
         ^ iz.astype(np.uint32) * np.uint32(0xCB1AB31F) ^ np.uint32(seed * 0x27D4EB2D & 0xFFFFFFFF))
    h ^= h >> np.uint32(15)
    h *= np.uint32(0x2C1B3C6D)
    h ^= h >> np.uint32(12)
    return (h & np.uint32(0xFFFFFF)).astype(np.float32) / float(0x1000000)


def vnoise(p: np.ndarray, seed: int) -> np.ndarray:
    """3-D value noise in [0, 1) at points p (..., 3)."""
    f = np.floor(p)
    t = p - f
    t = t * t * (3 - 2 * t)
    i = f.astype(np.int64)
    out = 0.0
    for dx in (0, 1):
        wx = t[..., 0] if dx else 1 - t[..., 0]
        for dy in (0, 1):
            wy = t[..., 1] if dy else 1 - t[..., 1]
            for dz in (0, 1):
                wz = t[..., 2] if dz else 1 - t[..., 2]
                out = out + wx * wy * wz * _hash(i[..., 0] + dx, i[..., 1] + dy,
                                                 i[..., 2] + dz, seed)
    return out


def fbm(p: np.ndarray, seed: int, octaves: int = 5, gain: float = 0.5) -> np.ndarray:
    tot, amp, norm = 0.0, 1.0, 0.0
    for o in range(octaves):
        tot = tot + amp * vnoise(p * (2.0 ** o), seed + 101 * o)
        norm += amp
        amp *= gain
    return tot / norm


def ridged(p: np.ndarray, seed: int, octaves: int = 4) -> np.ndarray:
    return 1.0 - np.abs(2.0 * fbm(p, seed, octaves) - 1.0)


def _sphere_dirs(w: int, h: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    lon = (np.arange(w) + 0.5) / w * 2 * math.pi
    lat = (0.5 - (np.arange(h) + 0.5) / h) * math.pi
    lon, lat = np.meshgrid(lon, lat)
    d = np.stack([np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)], -1)
    return d.astype(np.float32), lat, lon


def _ramp(t: np.ndarray, stops: list[tuple[float, tuple[int, int, int]]]) -> np.ndarray:
    xs = [s[0] for s in stops]
    cols = np.array([s[1] for s in stops], np.float32)
    return np.stack([np.interp(t, xs, cols[:, k]) for k in range(3)], -1)


# --------------------------------------------------------------------------
# round bodies
# --------------------------------------------------------------------------
@dataclass(frozen=True, eq=False)
class SphereLook:
    """A textured sphere: planets, stars, rocks."""
    name: str
    tex: np.ndarray                          # (h, w, 3) uint8 equirectangular
    atmosphere: tuple[int, int, int] | None = None
    glow: float = 0.0                        # corona width, in radii
    lumpy: np.ndarray | None = None          # outline radius factors
    self_lit: bool = False


def _rgb8(col: np.ndarray) -> np.ndarray:
    """A texture as kept: uint8, a quarter of float32's memory (samplers
    and the GPU upload work in float from it)."""
    return np.rint(np.clip(col, 0, 255)).astype(np.uint8)


@dataclass(frozen=True, eq=False)
class FlatLook:
    """A flat picture (nebulae, a client's own textures)."""
    name: str
    rgb: np.ndarray                          # (h, w, 3)
    alpha: np.ndarray                        # (h, w)


TEX_W, TEX_H = 256, 128

# ---- planet kinds: a registry -----------------------------------------------------
# Each kind is a record (PlanetKind) with its texture as a function reference;
# adding a world type is adding one entry. A texture function takes the
# texture grid (Grid) and the seed and returns float RGB (h, w, 3).


@dataclass(frozen=True)
class Grid:
    d: np.ndarray            # unit directions (h, w, 3)
    lat: np.ndarray
    lon: np.ndarray
    alat: np.ndarray         # |latitude| / 90 deg


def _tex_terran(g: Grid, seed: int) -> np.ndarray:
    d = g.d
    hgt = fbm(d * 2.2 + seed % 97, seed, 6)
    sea = 0.53
    ocean = _ramp(hgt / sea, [(0.0, (8, 24, 70)), (0.85, (20, 60, 140)), (1.0, (50, 120, 180))])
    land = _ramp((hgt - sea) / (1 - sea), [(0.0, (70, 120, 50)), (0.25, (60, 100, 40)),
                                           (0.5, (130, 110, 70)), (0.8, (120, 110, 100)),
                                           (1.0, (230, 230, 235))])
    col = np.where((hgt < sea)[..., None], ocean, land)
    ice = g.alat + 0.25 * (fbm(d * 5, seed + 7, 3) - 0.5) > 0.8
    col[ice] = (225, 235, 245)
    cloud = np.clip((fbm(d * np.array([3.0, 3.0, 6.0]), seed + 13, 5) - 0.52) * 4, 0, 0.85)
    return col * (1 - cloud[..., None]) + 240 * cloud[..., None]


def _tex_desert(g: Grid, seed: int) -> np.ndarray:
    d = g.d
    n = fbm(d * 3 + 11, seed, 6)
    col = _ramp(n, [(0.25, (110, 60, 30)), (0.45, (190, 120, 60)), (0.6, (220, 170, 100)),
                    (0.75, (200, 140, 80)), (0.9, (240, 210, 160))])
    cr = ridged(d * 7, seed + 3, 3)
    col = col * (0.75 + 0.25 * cr[..., None])
    cap = g.alat > 0.88
    col[cap] = col[cap] * 0.4 + 140
    return col


def _gas(warm: bool | None, pale: bool = False):
    """A banded giant with one big storm; warm None: warm or cool by the seed."""
    def tex(g: Grid, seed: int) -> np.ndarray:
        d, lat, lon = g.d, g.lat, g.lon
        warp = fbm(d * np.array([2.0, 2.0, 1.0]) * 2.5, seed, 5)
        band = np.sin(lat * (9 + seed % 5) + warp * 5.0) * 0.5 + 0.5
        hot = (seed % 2 == 0) if warm is None else warm
        if pale:                                            # Saturn: soft butterscotch
            band = band * 0.6 + 0.2
        stops = ([(0.0, (120, 70, 40)), (0.35, (200, 140, 90)), (0.6, (235, 205, 160)),
                  (0.8, (180, 110, 70)), (1.0, (240, 225, 200))] if hot else
                 [(0.0, (40, 70, 120)), (0.35, (90, 140, 190)), (0.6, (190, 215, 235)),
                  (0.8, (70, 110, 160)), (1.0, (225, 235, 245))])
        col = _ramp(band, stops)
        c_lon, c_lat = (seed % 360) * math.pi / 180, -0.35
        dd = ((lon - c_lon + math.pi) % (2 * math.pi) - math.pi) ** 2 / 0.09 \
            + (lat - c_lat) ** 2 / 0.012
        storm = np.clip(1.2 - dd, 0, 1)[..., None]
        return col * (1 - storm) + np.array((230, 120, 80) if hot else (240, 250, 255)) * storm
    return tex


def _tex_barren(g: Grid, seed: int) -> np.ndarray:          # grey, cratered (the Moon)
    d = g.d
    n = fbm(d * 2.6, seed, 5)
    col = _ramp(n, [(0.2, (70, 70, 72)), (0.5, (125, 123, 120)), (0.8, (185, 182, 176))])
    cr = ridged(d * 6, seed + 3, 4)
    col = col * (0.7 + 0.3 * cr[..., None])
    maria = fbm(d * 1.3, seed + 17, 3) < 0.42
    col[maria] = col[maria] * 0.6
    return col


def _tex_venus(g: Grid, seed: int) -> np.ndarray:           # thick pale-yellow cloud
    warp = fbm(g.d * 2.0, seed, 4)
    band = np.sin(g.lat * 5 + warp * 4.0) * 0.5 + 0.5
    return _ramp(band, [(0.0, (190, 160, 100)), (0.5, (230, 205, 150)), (1.0, (245, 230, 190))])


def _tex_ice(g: Grid, seed: int) -> np.ndarray:
    n = fbm(g.d * 2.5, seed, 5)
    col = _ramp(n, [(0.2, (150, 190, 215)), (0.5, (205, 228, 240)), (0.8, (245, 250, 255))])
    cr = ridged(g.d * 4, seed + 5, 4)
    return col * (1 - 0.45 * (cr[..., None] > 0.9))


def _tex_ember(g: Grid, seed: int) -> np.ndarray:
    n = fbm(g.d * 2.8, seed, 5)
    col = _ramp(n, [(0.2, (30, 22, 24)), (0.5, (60, 45, 45)), (0.8, (95, 80, 75))])
    cr = ridged(g.d * 3.5, seed + 9, 4)
    glow = np.clip((cr - 0.86) * 9, 0, 1)[..., None]
    return col * (1 - glow) + np.array((255, 130, 40)) * glow


def _tex_verdant(g: Grid, seed: int) -> np.ndarray:         # violet flora, teal seas
    d = g.d
    hgt = fbm(d * 2.4 + 5, seed, 6)
    sea = 0.47
    ocean = _ramp(hgt / sea, [(0.0, (10, 50, 60)), (1.0, (40, 150, 150))])
    land = _ramp((hgt - sea) / (1 - sea), [(0.0, (120, 60, 140)), (0.4, (90, 40, 110)),
                                           (0.8, (150, 120, 150)), (1.0, (220, 210, 225))])
    col = np.where((hgt < sea)[..., None], ocean, land)
    cloud = np.clip((fbm(d * 4, seed + 31, 4) - 0.58) * 4, 0, 0.7)
    return col * (1 - cloud[..., None]) + 235 * cloud[..., None]


def _tex_relic(g: Grid, seed: int) -> np.ndarray:           # a machine: plates, lit seams
    d = g.d
    rows, cols = 14, 28
    v, u = g.lat / math.pi * rows, g.lon / math.tau * cols
    v, u = v - v.min(), u - u.min()
    iv = np.floor(v)
    u = u + 0.5 * (iv % 2)
    plate = np.sin(iv * 12.9898 + np.floor(u) % cols * 78.233 + seed % 97) * 43758.5453
    plate = plate - np.floor(plate)
    col = np.array((74, 78, 88)) * (0.65 + 0.7 * plate[..., None])
    col = col * (0.75 + 0.5 * fbm(d * 6, seed, 4)[..., None])
    fv, fu = v - np.floor(v), u - np.floor(u)
    seam = (np.minimum(fv, 1 - fv) < 0.07) | (np.minimum(fu, 1 - fu) < 0.05)
    col[seam] = col[seam] * 0.35
    lit = seam & (fbm(d * 3 + 9, seed + 5, 4) > 0.55)
    col[lit] = (70, 230, 210)
    scar = ridged(d * 2.0, seed + 11, 4) > 0.93             # old wounds
    col[scar] = (28, 24, 26)
    return col


@dataclass(frozen=True)
class PlanetKind:
    name: str                                  # galaxy.SBody.look
    texture: Callable[[Grid, int], np.ndarray]
    atmosphere: tuple[int, int, int] | None
    random: bool = True                        # dealt to unnamed planets by the seed


PLANETS: dict[str, PlanetKind] = {k.name: k for k in (
    PlanetKind("terran", _tex_terran, (110, 170, 255)),
    PlanetKind("desert", _tex_desert, (240, 170, 110)),
    PlanetKind("gas", _gas(None), (230, 210, 180)),
    PlanetKind("ice", _tex_ice, (190, 230, 255)),
    PlanetKind("ember", _tex_ember, None),
    PlanetKind("verdant", _tex_verdant, (120, 230, 210)),
    # looks only named bodies use (galaxy.SBody.look): the solar system
    PlanetKind("barren", _tex_barren, None, random=False),
    PlanetKind("venus", _tex_venus, (250, 225, 160), random=False),
    PlanetKind("gas_warm", _gas(True), (230, 210, 180), random=False),
    PlanetKind("gas_cool", _gas(False), (170, 210, 240), random=False),
    PlanetKind("gas_pale", _gas(True, pale=True), (240, 220, 170), random=False),
    PlanetKind("relic", _tex_relic, None, random=False),
)}
PLANET_KINDS = tuple(k for k, v in PLANETS.items() if v.random)
NAMED_KINDS = tuple(k for k, v in PLANETS.items() if not v.random)
ATMOSPHERE = {k: v.atmosphere for k, v in PLANETS.items()}


def _planet_tex(kind: str, seed: int) -> np.ndarray:
    d, lat, lon = _sphere_dirs(TEX_W, TEX_H)
    g = Grid(d, lat, lon, np.abs(lat) / (math.pi / 2))
    return _rgb8(PLANETS[kind].texture(g, seed))


@lru_cache(maxsize=48)
def planet(seed: int, kind: str = "", sun: str = "") -> SphereLook:
    """A planet's look: `kind` (a PLANETS entry) or one dealt from the seed,
    in the light of a star of kind `sun` (a STARS entry)."""
    if kind not in PLANETS:
        kind = PLANET_KINDS[seed % len(PLANET_KINDS)]
    tex, air = _planet_tex(kind, seed), PLANETS[kind].atmosphere
    if sun in STARS and sun != "yellow":     # (the art is painted for sunlight)
        k = np.array(cast(STARS[sun].rgb), np.float32)
        tex = _rgb8(tex * k)
        air = air and tuple(int(c * x) for c, x in zip(air, k))
        kind = f"{kind}:{sun}"
    return SphereLook(f"planet:{kind}:{seed}", tex, air)


@dataclass(frozen=True)
class StarKind:
    """What a star looks like, and what colour its light is."""
    rgb: tuple[int, int, int]                # its light
    core: int                                # as a dot: UI palette colours
    ring: int
    pale: float = 0.35                       # how near white its disc is: the hotter, the more


# galaxy.SBody.look of a star; the first five are ordinary ones, by temperature (galaxy.STAR_TEMPS)
STARS = {
    "red": StarKind((255, 128, 72), P.Color.ORANGE, P.Color.RED, 0.12),
    "orange": StarKind((255, 168, 84), P.Color.ORANGE, P.Color.YELLOW, 0.25),
    "yellow": StarKind((255, 226, 150), P.Color.YELLOW, P.Color.ORANGE),
    "white": StarKind((255, 240, 208), P.Color.WHITE, P.Color.YELLOW, 0.5),
    "blue": StarKind((176, 204, 255), P.Color.WHITE, P.Color.LTBLUE, 0.45),
    "white dwarf": StarKind((214, 228, 255), P.Color.WHITE, P.Color.LTBLUE, 0.7),
    "red giant": StarKind((255, 142, 88), P.Color.ORANGE, P.Color.RED, 0.10),
    "blue giant": StarKind((136, 176, 255), P.Color.LTBLUE, P.Color.BLUE, 0.4),
    "magnetar": StarKind((186, 120, 255), P.Color.WHITE, P.Color.PURPLE, 0.7),
    "pulsar": StarKind((150, 236, 255), P.Color.WHITE, P.Color.CYAN, 0.7),
}


@dataclass(frozen=True)
class HoleKind:
    """A black hole by what falls into it (galaxy.hole_look)."""
    gas: float                               # 0: nothing .. 1
    rgb: tuple[int, int, int]                # the light of its disc
    core: int                                # as a dot


HOLE_GAS = (0.0, 0.35, 0.7, 1.0)
HOLE_HEAT = (((255, 122, 58), P.Color.ORANGE), ((255, 196, 112), P.Color.YELLOW), ((168, 200, 255), P.Color.LTBLUE))
HOLE_SHADOW = 0.24                           # of the disc's radius: far more than it is, or it could not be seen


def hole_kind(look: str) -> HoleKind:
    """("": one from before they had looks: a dull disc)"""
    gas, heat = (int(c) for c in look[-2:]) if look.startswith("hole ") else (2, 0)
    return HoleKind(HOLE_GAS[gas], *HOLE_HEAT[heat])


@lru_cache(maxsize=16)
def hole(look: str = "") -> FlatLook:
    """A black hole and its disc, seen a little from above. The pull bends the
    light of the disc's far side up over the shadow and down under it. With
    nothing falling in, only a thin ring of bent starlight gives it away."""
    kind = hole_kind(look)
    n = 160
    y, x = (np.mgrid[0:n, 0:n].astype(np.float32) + 0.5) / n * 2 - 1
    r = np.hypot(x, y)
    s = HOLE_SHADOW
    ring = np.exp(-((r - s * 1.08) / 0.018) ** 2)        # light that went round it
    shadow = r < s
    flat = np.hypot(x, y / 0.17)                         # the disc itself, almost edge on
    streak = 0.75 + 0.5 * fbm(np.stack([flat * 14, np.full_like(x, 3.0), np.full_like(x, 1.0)], -1), 77, 3)
    near = np.clip((flat - s * 1.25) / 0.06, 0, 1) * np.clip(1 - flat, 0, 1) ** 0.9 * 1.5 * streak
    near = np.where(shadow & (y < 0), 0.0, near)         # (the far half goes behind it)
    up = np.clip(-y / np.maximum(r, 1e-6) * 1.6, 0, 1)
    arc = np.exp(-((r - s * 1.32) / 0.055) ** 2) * up + 0.35 * np.exp(-((r - s * 1.18) / 0.03) ** 2) * (1 - up)
    side = 1.0 - 0.45 * x                                # the side that comes toward us is brighter
    light = (near + 0.9 * arc * ~shadow) * side * kind.gas
    bright = np.clip(light + ring * (0.25 + 0.75 * kind.gas), 0, 1.6)
    white = np.clip(bright - 0.75, 0, 1)[..., None]
    col = np.array(kind.rgb, np.float32) * np.clip(bright, 0, 1)[..., None] + 255 * white * 0.8
    alpha = np.where(shadow, 1.0, np.clip(bright * 1.5, 0, 1))
    return FlatLook(f"hole:{look}", np.clip(col / np.maximum(np.where(shadow, 1.0, alpha), 0.05)[..., None], 0, 255), alpha)


_reddened: dict[tuple[str, int], object] = {}


def reddened(look, shift: float):
    """A look (SphereLook, FlatLook) whose light climbs out of a black hole's pull,
    or falls in after the ship: redder and dimmer, in quarters of `shift` (-1..0)."""
    step = min(4, round(-4 * shift))
    if look is None or step <= 0:
        return look
    key = (look.name, step)
    if key not in _reddened:
        if len(_reddened) >= 32:
            _reddened.clear()
        k = min(1.0, step / 3)               # (whatever its own colour: blue light ends up red too)
        field = "tex" if isinstance(look, SphereLook) else "rgb"
        col = getattr(look, field)
        ember = col.mean(-1, keepdims=True) * np.array((1.25, 0.30, 0.18), np.float32)
        red = np.clip(col * (1 - k) + ember * k, 0, 255) * (1 - 0.3 * k)
        _reddened[key] = dataclasses.replace(look, name=f"{look.name}:red{step}",
                                             **{field: red.astype(col.dtype)})
    return _reddened[key]


def star_kind(look: str) -> StarKind:
    return STARS.get(look) or STARS["yellow"]


def cast(rgb) -> tuple[float, float, float]:
    """How a star's colour shows on what it lights: 1 is all of it. (Its full
    colour would drown the thing's own paint.)"""
    top = max(rgb)
    return tuple((1.0 + c / top) / 2 for c in rgb)


@lru_cache(maxsize=16)
def star(seed: int, look: str = "") -> SphereLook:
    kind = star_kind(look)
    base = np.array(kind.rgb, np.float32)
    d, _, _ = _sphere_dirs(128, 64)
    g = fbm(d * 9, seed, 4)
    col = base * (0.8 + 0.3 * g[..., None])
    col = col + (255 - col) * kind.pale
    return SphereLook(f"star:{look}:{seed}", _rgb8(col),
                      glow=0.35, self_lit=True)


@lru_cache(maxsize=16)
def bare_star(seed: int, look: str = "") -> SphereLook:
    """A star without its own corona (which fades to black): for a view it lights up (glow.py)."""
    return dataclasses.replace(star(seed, look), name=f"bare star:{look}:{seed}", glow=0.0)


ROCK_VARIANTS = 4


@lru_cache(maxsize=ROCK_VARIANTS)
def rock(variant: int) -> SphereLook:
    d, _, _ = _sphere_dirs(96, 48)
    n = fbm(d * 3, 500 + variant, 5)
    pits = ridged(d * 6, 600 + variant, 3)
    tone = (128, 116, 100) if variant % 2 else (112, 112, 118)
    col = np.array(tone, np.float32) * (0.55 + 0.7 * n[..., None]) * (1 - 0.35 * (pits[..., None] > 0.88))
    rng = random.Random(700 + variant)
    k = 24
    base = [rng.uniform(0.74, 1.0) for _ in range(k // 3)]
    lumpy = np.array([base[i // 3] * (1 - (i % 3) / 3) + base[(i // 3 + 1) % len(base)] * ((i % 3) / 3)
                      + rng.uniform(-0.03, 0.03) for i in range(k)], np.float32)
    return SphereLook(f"rock:{variant}", _rgb8(col), lumpy=lumpy)


NEBULA_TINTS = (((150, 70, 200), (60, 160, 200)), ((210, 80, 120), (240, 170, 90)),
                ((60, 170, 150), (90, 90, 210)))


@lru_cache(maxsize=8)
def nebula(seed: int) -> FlatLook:
    n = 128
    y, x = np.mgrid[0:n, 0:n].astype(np.float32)
    p = np.stack([x / n * 4, y / n * 4, np.full_like(x, seed * 0.37)], -1)
    dens = fbm(p, seed, 6)
    r = np.hypot(x / n * 2 - 1, y / n * 2 - 1)
    dens = np.clip((dens - 0.32) * 2.4, 0, 1) * np.clip(1.25 - r * 1.15, 0, 1)
    a, b = NEBULA_TINTS[seed % len(NEBULA_TINTS)]
    mix = fbm(p * 0.7 + 9, seed + 1, 3)[..., None]
    col = np.array(a, np.float32) * (1 - mix) + np.array(b, np.float32) * mix
    col = col * (0.55 + 0.7 * dens[..., None])
    return FlatLook(f"nebula:{seed}", np.clip(col, 0, 255), np.clip(dens * 3.0, 0, 1))


# --------------------------------------------------------------------------
# models
# --------------------------------------------------------------------------
F, A, PO, ST, D, VE = range(6)
CREASE_DEG = 50.0

HULL = Material((150, 158, 172), 0.35)
HULL_DARK = Material((84, 90, 104), 0.25)
PANEL = Material((118, 124, 138), 0.3)
GLASS = Material((40, 80, 120), 0.9)
NOZZLE = Material((255, 150, 60), 0.0, 0.85)
METAL = Material((70, 72, 80), 0.5)
SOLAR = Material((30, 52, 110), 0.7)
GOLD = Material((200, 160, 70), 0.6)
DOCK = Material((80, 230, 120), 0.0, 0.9)
BEACON = Material((255, 70, 60), 0.0, 1.0)
WINDOW = Material((255, 220, 140), 0.0, 0.9)
VEX_SHELL = Material((78, 34, 60), 0.8)
VEX_DARK = Material((40, 20, 34), 0.5)
VEX_EYE = Material((255, 196, 70), 0.0, 1.0)
CHAMPION_SHELL = Material((150, 112, 40), 0.85)     # Pluto's champion: dark gold ...
CHAMPION_DARK = Material((34, 26, 18), 0.5)
CHAMPION_EYE = Material((255, 60, 40), 0.0, 1.0)     # ... with a red eye
CORONA_SHELL = Material((235, 220, 190), 0.9)       # the Sun's corona: white-hot ...
CORONA_DARK = Material((150, 70, 30), 0.5)
CORONA_EYE = Material((150, 210, 255), 0.0, 1.0)     # ... with a blue-white eye
ACCENT = 0


class Builder:
    """Collects vertices and triangles, then normalises to unit radius and
    works out face and per-corner normals (smooth across edges under the
    crease angle)."""

    def __init__(self) -> None:
        self.verts: list[tuple[float, float, float]] = []
        self.faces: list[tuple[int, int, int, int | None, object, bool]] = []
        self.engines: list[tuple[float, float, float]] = []

    def v(self, p) -> int:
        self.verts.append(tuple(float(c) for c in p))
        return len(self.verts) - 1

    def tri(self, a, b, c, mat, inside=None, two=False, sec=None) -> None:
        if inside is not None:
            pa, pb, pc = (np.array(self.verts[i]) for i in (a, b, c))
            n = np.cross(pb - pa, pc - pa)
            if np.dot(n, (pa + pb + pc) / 3 - np.asarray(inside)) < 0:
                b, c = c, b
        self.faces.append((a, b, c, sec, mat, two))

    def quad(self, a, b, c, d, mat, inside=None, two=False, sec=None) -> None:
        self.tri(a, b, c, mat, inside, two, sec)
        self.tri(a, c, d, mat, inside, two, sec)

    def loft(self, rings: list[list[int]], mats, inside, cap0=None, cap1=None) -> None:
        """Join rings of equal size with quads. mats(i, k) is the material
        of segment i, side k. cap0/cap1: material to close the first/last
        ring with a fan (None = open)."""
        for i in range(len(rings) - 1):
            r0, r1 = rings[i], rings[i + 1]
            n = len(r0)
            for k in range(n):
                cen = inside(i) if callable(inside) else inside
                self.quad(r0[k], r0[(k + 1) % n], r1[(k + 1) % n], r1[k], mats(i, k), cen)
        for ring, mat in ((rings[0], cap0), (rings[-1], cap1)):
            if mat is None:
                continue
            pts = np.array([self.verts[i] for i in ring])
            c = self.v(pts.mean(0))
            n = len(ring)
            out = np.asarray(inside(0) if callable(inside) else inside)
            for k in range(n):
                self.tri(ring[k], ring[(k + 1) % n], c, mat, out)

    def ring(self, centre, u, w, su, sw, n=8, phase=0.5, square=0.0) -> list[int]:
        """n points around centre in the plane of unit axes u, w with radii
        su, sw; `square` > 0 pushes the outline toward a rounded box."""
        out = []
        for k in range(n):
            a = (k + phase) * 2 * math.pi / n
            cu, cw = math.cos(a), math.sin(a)
            if square:
                e = 1.0 - square
                cu = math.copysign(abs(cu) ** e, cu)
                cw = math.copysign(abs(cw) ** e, cw)
            out.append(self.v(np.asarray(centre) + np.asarray(u) * su * cu + np.asarray(w) * sw * cw))
        return out

    def finish(self, crease_deg: float = CREASE_DEG) -> dict:
        vs = np.array(self.verts, np.float64)
        big = float(np.linalg.norm(vs, axis=1).max()) or 1.0
        vs /= big
        length = vs[:, 0].max() - vs[:, 0].min()
        mid = (vs[:, 0].max() + vs[:, 0].min()) / 2
        faces = []
        for a, b, c, sec, mat, two in self.faces:
            n = np.cross(vs[b] - vs[a], vs[c] - vs[a])
            if np.linalg.norm(n) < 1e-12:
                continue
            if sec is None:
                cen = (vs[a] + vs[b] + vs[c]) / 3
                if cen[0] - mid > 0.3 * length:
                    sec = F
                elif cen[0] - mid < -0.3 * length:
                    sec = A
                elif abs(cen[1]) >= abs(cen[2]):
                    sec = ST if cen[1] > 0 else PO
                else:
                    sec = D if cen[2] > 0 else VE
            faces.append([a, b, c, sec, mat, two, tuple(n / np.linalg.norm(n))])
        corner = smooth_normals(vs, [(f[0], f[1], f[2]) for f in faces],
                                [f[6] for f in faces], crease_deg)
        return {"radius": 1.0, "verts": [tuple(v) for v in vs], "edges": [],
                "engines": [tuple(np.asarray(e) / big) for e in self.engines],
                "faces": [(*f, corner[i]) for i, f in enumerate(faces)]}


def smooth_normals(verts: np.ndarray, tris: list[tuple[int, int, int]],
                   normals: list[tuple[float, float, float]], crease_deg: float
                   ) -> list[tuple[tuple[float, float, float], ...]]:
    """Per-corner normals: the area-weighted average of the face normals
    around the vertex that are within the crease angle of this face's.
    Faces are matched by position, so a ring that repeats a vertex still
    shades smoothly."""
    verts = np.asarray(verts, np.float64)
    key = [tuple(np.round(v, 5)) for v in verts]
    around: dict[tuple, list[int]] = {}
    area = []
    for i, (a, b, c) in enumerate(tris):
        area.append(np.linalg.norm(np.cross(verts[b] - verts[a], verts[c] - verts[a])))
        for v in (a, b, c):
            around.setdefault(key[v], []).append(i)
    cos_c = math.cos(math.radians(crease_deg))
    nn = np.asarray(normals, np.float64)
    out = []
    for i, f in enumerate(tris):
        cn = []
        for v in f:
            acc = np.zeros(3)
            for j in around[key[v]]:
                if np.dot(nn[i], nn[j]) >= cos_c:
                    acc += nn[j] * area[j]
            ln = np.linalg.norm(acc)
            cn.append(tuple(acc / ln) if ln > 1e-12 else tuple(nn[i]))
        out.append(tuple(cn))
    return out


X, Y, Z = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)


def _hull(b: Builder, stations, mats, square=0.35, n=8) -> list[list[int]]:
    """A fuselage lofted along fwd: stations are (fwd, half width, half
    height, up offset); a single-point station is a tip."""
    rings = []
    for fwd, sw, sh, up in stations:
        if sw <= 0:
            rings.append([b.v((fwd, 0.0, up))] * n)
        else:
            rings.append(b.ring((fwd, 0.0, up), Y, Z, sw, sh, n, square=square))
    cen = (np.mean([s[0] for s in stations]), 0.0, np.mean([s[3] for s in stations]))

    def inside(i):
        return (0.5 * (stations[i][0] + stations[i + 1][0]) if i + 1 < len(stations)
                else stations[i][0], 0.0, cen[2])
    b.loft(rings, mats, inside)
    return rings


def _pod(b: Builder, right: float, up: float, f0: float, f1: float, r: float,
         mat, nozzle=NOZZLE, n=6) -> None:
    rings = [b.ring((f0 + 0.6 * r, right, up), Y, Z, r * 0.45, r * 0.45, n),
             b.ring((f0, right, up), Y, Z, r, r, n),
             b.ring((f1, right, up), Y, Z, r, r, n),
             b.ring((f1 - 0.05, right, up), Y, Z, r * 0.7, r * 0.7, n)]
    b.loft(rings, lambda i, k: mat if i < 2 else METAL, lambda i: ((f0 + f1) / 2, right, up))
    c = b.v((f1 - 0.05, right, up))
    last = rings[-1]
    for k in range(n):
        b.tri(last[k], last[(k + 1) % n], c, nozzle, (f0, right, up))
    b.engines.append((f1 - 0.2, right, up))


def _plate(b: Builder, pts, mat) -> None:
    ids = [b.v(p) for p in pts]
    for k in range(1, len(ids) - 1):
        b.tri(ids[0], ids[k], ids[k + 1], mat, two=True)


def _fin(b: Builder, root, tip, thick: float, mat, edge=None) -> None:
    """A solid fin: root and tip are (leading, trailing) edge points; `thick` is the
    half thickness at the root, across the fin; it tapers to nothing at the edges."""
    (r0, r1), (t0, t1) = [[np.array(p, float) for p in e] for e in (root, tip)]
    n = np.cross(r1 - r0, t0 - r0)
    n /= np.linalg.norm(n)
    mid, tmid = r0 * 0.55 + r1 * 0.45, t0 * 0.55 + t1 * 0.45
    cen = (r0 + r1 + t0 + t1) / 4
    ids = {k: b.v(p) for k, p in (("r0", r0), ("r1", r1), ("t0", t0), ("t1", t1))}
    for way in (1, -1):
        m, tm = b.v(mid + n * thick * way), b.v(tmid + n * thick * 0.3 * way)
        b.quad(ids["r0"], ids["t0"], tm, m, edge if edge is not None else mat, cen)
        b.quad(m, tm, ids["t1"], ids["r1"], mat, cen)
        b.tri(ids["t0"], ids["t1"], tm, mat, cen)


@lru_cache(maxsize=None)
def skiff() -> dict:
    """Skiff: thin and fast. A needle of a hull with a long low canopy, one
    engine, and three narrow blades along it that end in spikes past the nozzle."""
    b = Builder()
    st = [(13.6, 0, 0, -0.25), (9.0, 0.55, 0.6, -0.15), (4.0, 1.05, 1.15, 0.0), (-1.0, 1.35, 1.6, 0.1),
          (-6.0, 1.3, 1.5, 0.1), (-9.5, 0.95, 1.05, 0.05)]

    def mats(i, k):
        if i == 3 and k in (0, 3):
            return ACCENT
        return HULL if k < 4 else HULL_DARK
    rings = _hull(b, st, mats, square=0.1)
    c = b.v((-9.5, 0.0, 0.05))
    for k in range(8):
        b.tri(rings[-1][k], rings[-1][(k + 1) % 8], c, METAL, (-6.0, 0.0, 0.0))
    # a long low canopy, faired into the spine
    cr = [b.ring((f, 0.0, u), Y, Z, w, h, 6, phase=0.0) for f, u, w, h in
          ((6.6, 0.45, 0.1, 0.1), (4.6, 0.95, 0.5, 0.55), (1.8, 1.4, 0.62, 0.7), (-1.6, 1.65, 0.2, 0.2))]
    b.loft(cr, lambda i, k: GLASS, lambda i: ((6.6, 4.6, 1.8, -1.6)[i] - 1.0, 0.0, 0.6))
    # one engine, and the blades
    _pod(b, 0.0, 0.05, -7.0, -11.4, 1.05, METAL, n=8)
    for a, reach in ((0.5, 4.4), (math.pi - 0.5, 4.4), (-math.pi / 2, 3.4)):
        # (angle below the horizon: one each side, and one up the spine)
        y, z = math.cos(a), -math.sin(a)
        at = lambda f, r, y=y, z=z: (f, r * y, 0.05 + r * z)      # noqa: E731
        _fin(b, (at(3.4, 0.9), at(-8.6, 0.9)), (at(-6.6, reach), at(-9.6, reach)), 0.3, HULL, ACCENT)
        # its tip runs on aft as a spike
        tip = [b.ring(at(f, reach), Y, Z, r, r, 4) for f, r in ((-6.0, 0.05), (-8.4, 0.34), (-10.6, 0.26))]
        end = b.v(at(-13.2, reach))
        b.loft(tip, lambda i, k: HULL_DARK, at(-8.5, reach))
        for k in range(4):
            b.tri(tip[-1][k], tip[-1][(k + 1) % 4], end, HULL_DARK, at(-9.5, reach))
    return b.finish()


@lru_cache(maxsize=None)
def corvette() -> dict:
    """Corvette: bigger and stocky. A blunt block of a hull between two slabs of
    shoulder armour, a wide low bridge set well back and two huge engines."""
    b = Builder()
    st = [(15.5, 3.6, 1.9, -0.7), (12.5, 5.6, 3.1, -0.3), (6.0, 7.0, 4.0, 0.0), (-9.0, 7.2, 4.2, 0.0),
          (-13.5, 6.0, 3.5, 0.0)]

    def mats(i, k):
        if i == 1 and k in (1, 2):
            return ACCENT
        return HULL if k < 4 else HULL_DARK
    rings = _hull(b, st, mats, square=0.6)
    for ring, f, up, inner in ((rings[0], 15.5, -0.7, 8.0), (rings[-1], -13.5, 0.0, -8.0)):
        c = b.v((f, 0.0, up))
        for k in range(8):
            b.tri(ring[k], ring[(k + 1) % 8], c, METAL, (inner, 0.0, 0.0))
    for side in (1, -1):
        # shoulder armour: a chamfered block down each flank
        blk = [b.ring((f, 7.4 * side, 0.3), Y, Z, w, h, 8, square=0.6) for f, w, h in
               ((8.0, 1.2, 1.7), (5.5, 2.3, 3.1), (-5.0, 2.5, 3.3), (-7.5, 1.6, 2.2))]
        b.loft(blk, lambda i, k: ACCENT if i == 1 and k in (1, 2) else PANEL,
               (0.0, 7.4 * side, 0.3), cap0=HULL_DARK, cap1=HULL_DARK)
        # the engines: a big one each side, a small one inboard
        _pod(b, 6.0 * side, 0.0, -8.0, -18.0, 2.7, HULL_DARK, n=8)
        _pod(b, 1.9 * side, -0.6, -11.0, -16.0, 1.4, HULL, n=8)
    # a wide low bridge set well back, windows across its brow
    brg = [b.ring((f, 0.0, u), Y, Z, w, h, 8, square=0.6) for f, u, w, h in
           ((2.5, 4.0, 2.6, 0.7), (0.8, 4.6, 3.6, 1.5), (-5.5, 4.6, 3.6, 1.5), (-8.0, 4.0, 2.8, 0.8))]
    b.loft(brg, lambda i, k: WINDOW if i == 0 and k in (0, 1, 2, 3) else PANEL, (-2.5, 0.0, 4.0),
           cap0=PANEL, cap1=PANEL)
    # deck armour forward of it
    dk = [b.ring((f, 0.0, u), Y, Z, w, 0.6, 4, square=0.0) for f, u, w in
          ((11.5, 2.6, 2.4), (9.5, 3.4, 4.2), (4.5, 3.9, 4.6))]
    b.loft(dk, lambda i, k: PANEL, (8.0, 0.0, 2.6), cap0=PANEL, cap1=PANEL)
    return b.finish()


@lru_cache(maxsize=None)
def vex_raider() -> dict:
    """Vex raider: a glossy seed-shaped body clasped by two crescent
    blades that sweep forward past its single amber eye."""
    return _vex(VEX_SHELL, VEX_DARK, VEX_EYE)


@lru_cache(maxsize=None)
def vex_champion() -> dict:
    """Pluto's champion: the raider's shape in dark gold, a red eye."""
    return _vex(CHAMPION_SHELL, CHAMPION_DARK, CHAMPION_EYE)


@lru_cache(maxsize=None)
def vex_corona() -> dict:
    """The Sun's corona: the raider's shape, white-hot, a blue-white eye."""
    return _vex(CORONA_SHELL, CORONA_DARK, CORONA_EYE)


def _vex(VEX_SHELL, VEX_DARK, VEX_EYE) -> dict:
    b = Builder()
    st = [(4.5, 0, 0, 0.0), (3.4, 2.4, 2.0, 0.0), (0.0, 4.2, 3.3, 0.0), (-4.0, 3.9, 3.0, 0.0),
          (-7.0, 2.4, 1.8, 0.0), (-8.5, 0, 0, 0.0)]
    _hull(b, st, lambda i, k: VEX_SHELL if k < 4 else VEX_DARK, square=0.0)
    eye = b.ring((3.6, 0.0, 1.1), Y, Z, 0.9, 0.6, 6)
    ec = b.v((4.2, 0.0, 1.1))
    for k in range(6):
        b.tri(eye[k], eye[(k + 1) % 6], ec, VEX_EYE, (0.0, 0.0, 0.0))
    for side in (1, -1):
        rings = []
        for t in np.linspace(0.0, 1.0, 7):
            ang = -0.3 + t * 1.6
            cf = -5.0 + 15.5 * math.sin(ang * 0.9) * t + 3.0 * t
            cr = side * (2.4 + 8.0 * math.sin(t * math.pi * 0.8))
            th = 1.6 * (1 - t) + 0.1
            wd = 2.4 * (1 - t * 0.85) + 0.15
            rings.append(b.ring((cf, cr, 0.0), X, Z, wd, th, 4, phase=0.0))
        b.loft(rings, lambda i, k: VEX_SHELL if k in (0, 1) else VEX_DARK,
               lambda i: (np.mean([b.verts[v][0] for v in rings[i]]),
                          np.mean([b.verts[v][1] for v in rings[i]]), 0.0),
               cap1=VEX_SHELL)
    b.engines.append((-8.6, 0.0, 0.0))
    return b.finish(40.0)


@lru_cache(maxsize=None)
def station() -> dict:
    """Waypoint station: a stack of hexagonal decks on a central column,
    a long truss carrying two solar wings, a green-lit docking collar
    below and a red beacon mast above."""
    b = Builder()
    col = [b.ring((0.0, 0.0, u), X, Y, r, r, 6) for u, r in ((-40, 6), (44, 6))]
    b.loft(col, lambda i, k: METAL, (0.0, 0.0, 0.0))
    for u0, u1, r in ((-14, -4, 26), (2, 14, 34), (20, 28, 20)):
        rings = [b.ring((0.0, 0.0, u), X, Y, rr, rr, 6) for u, rr in
                 ((u0, r * 0.8), (u0 + 1.5, r), (u1 - 1.5, r), (u1, r * 0.8))]
        b.loft(rings, lambda i, k: (WINDOW if (i == 1 and k % 2 == 0) else HULL) if i == 1
               else HULL_DARK, (0.0, 0.0, (u0 + u1) / 2), cap0=HULL_DARK, cap1=HULL)
    # truss and solar wings
    tr = [b.ring((0.0, s, 8.0), X, Z, 1.6, 1.6, 4) for s in (-96, 96)]
    b.loft(tr, lambda i, k: METAL, (0.0, 0.0, 8.0))
    for side in (1, -1):
        for f0, f1 in ((4.0, 30.0), (-30.0, -4.0)):
            _plate(b, [(f0, 42 * side, 8.0), (f1, 42 * side, 8.0), (f1, 94 * side, 8.0),
                       (f0, 94 * side, 8.0)], SOLAR)
        _plate(b, [(-30.0, 40 * side, 8.2), (30.0, 40 * side, 8.2), (30.0, 42 * side, 8.2),
                   (-30.0, 42 * side, 8.2)], GOLD)
    # docking collar and beacon
    dk = [b.ring((0.0, 0.0, u), X, Y, r, r, 8) for u, r in ((-40, 10), (-46, 10), (-48, 7))]
    b.loft(dk, lambda i, k: DOCK if (i == 0 and k % 2 == 0) else HULL_DARK, (0.0, 0.0, -44.0),
           cap1=METAL)
    mast = [b.ring((0.0, 0.0, u), X, Y, r, r, 4) for u, r in ((44, 1.2), (62, 0.6))]
    b.loft(mast, lambda i, k: METAL, (0.0, 0.0, 50.0))
    bc = b.ring((0.0, 0.0, 64.0), X, Y, 2.2, 2.2, 6)
    top, bot = b.v((0.0, 0.0, 66.5)), b.v((0.0, 0.0, 61.5))
    for k in range(6):
        b.tri(bc[k], bc[(k + 1) % 6], top, BEACON, (0.0, 0.0, 64.0))
        b.tri(bc[(k + 1) % 6], bc[k], bot, BEACON, (0.0, 0.0, 64.0))
    # tilt the whole station so its decks read from the usual approach
    t = math.radians(24)
    rot = np.array([[math.cos(t), 0, -math.sin(t)], [0, 1, 0], [math.sin(t), 0, math.cos(t)]])
    b.verts = [tuple(rot @ np.array(v)) for v in b.verts]
    return b.finish(40.0)


@lru_cache(maxsize=None)
def heavy_cruiser() -> dict:
    """Heavy Cruiser: built for speed. A long needle with a swept wing each
    side, a low glass bridge and three big engines abreast."""
    b = Builder()
    st = [(28.0, 0, 0, 0.0), (22.0, 1.6, 1.0, 0.0), (12.0, 3.6, 2.0, 0.1), (0.0, 5.0, 2.6, 0.2),
          (-12.0, 5.4, 2.6, 0.2), (-21.0, 4.4, 2.1, 0.0), (-24.0, 3.4, 1.6, 0.0)]

    def mats(i, k):
        if i in (1, 3) and k in (1, 2):
            return ACCENT
        return HULL if k < 4 else HULL_DARK
    rings = _hull(b, st, mats, square=0.25)
    c = b.v((-24.0, 0.0, 0.0))
    for k in range(8):
        b.tri(rings[-1][k], rings[-1][(k + 1) % 8], c, METAL, (-16.0, 0.0, 0.0))
    cr = [b.ring((f, 0.0, 2.0 + h), Y, X, w, l, 6) for f, w, l, h in
          ((7.0, 1.6, 4.0, 0.0), (6.0, 1.0, 2.8, 1.2))]
    b.loft(cr, lambda i, k: GLASS, (6.0, 0.0, 0.5), cap1=GLASS)
    for side in (1, -1):
        _pod(b, 6.4 * side, 0.0, -7.0, -27.0, 1.8, HULL)
        _plate(b, [(4.0, 4.6 * side, 0.2), (-10.0, 5.0 * side, 0.2), (-22.0, 15.0 * side, -1.0),
                   (-16.0, 15.0 * side, -1.0)], PANEL)
        _plate(b, [(-15.0, 15.0 * side, -1.0), (-23.0, 15.0 * side, -1.0), (-24.0, 15.6 * side, 1.8),
                   (-20.0, 15.6 * side, 1.8)], ACCENT)
    _pod(b, 0.0, 1.9, -12.0, -27.5, 1.7, HULL_DARK)
    return b.finish()


@lru_cache(maxsize=None)
def heavy_corvette() -> dict:
    """Heavy Corvette: a battleship. A broad slab of a hull with armoured
    cheeks, a stepped citadel, gun turrets fore and aft and six engines."""
    b = Builder()
    st = [(30.0, 3.0, 1.6, -0.6), (24.0, 6.4, 3.4, -0.2), (10.0, 9.0, 4.6, 0.0), (-10.0, 9.4, 4.8, 0.0),
          (-22.0, 8.2, 4.2, 0.0), (-26.0, 6.8, 3.4, 0.0)]

    def mats(i, k):
        if i == 1 and k in (1, 2):
            return ACCENT
        return HULL if k < 4 else HULL_DARK
    rings = _hull(b, st, mats, square=0.7)
    for ring, f, inner in ((rings[0], 30.0, 20.0), (rings[-1], -26.0, -18.0)):
        c = b.v((f, 0.0, st[0][3] if f > 0 else 0.0))
        for k in range(8):
            b.tri(ring[k], ring[(k + 1) % 8], c, METAL, (inner, 0.0, 0.0))
    # the citadel, in two steps, windows on the upper one
    for fwd, half, wide, up, tall, win in ((-4.0, 10.0, 5.0, 5.0, 1.6, False), (-6.0, 5.0, 3.0, 7.6, 1.5, True)):
        blk = [b.ring((fwd + half * k, 0.0, up), Y, Z, wide * w, tall * w, 4, square=0.0)
               for k, w in ((1.0, 0.7), (0.7, 1.0), (-0.8, 1.0), (-1.0, 0.7))]
        b.loft(blk, lambda i, k, win=win: WINDOW if win and i == 0 and k in (1, 2) else PANEL,
               (fwd, 0.0, up), cap0=PANEL, cap1=PANEL)
    for fwd in (15.0, -20.0):                    # turrets, a pair of barrels each
        t = [b.ring((fwd, 0.0, 4.0 + h), X, Y, r, r, 6) for h, r in ((0.0, 3.0), (1.8, 2.3))]
        b.loft(t, lambda i, k: HULL_DARK, (fwd, 0.0, 4.5), cap1=HULL)
        way = 1.0 if fwd > 0 else -1.0
        for side in (1, -1):
            _plate(b, [(fwd + 1.5 * way, 0.7 * side, 5.0), (fwd + 9.0 * way, 0.7 * side, 5.4),
                       (fwd + 9.0 * way, 1.2 * side, 5.4), (fwd + 1.5 * way, 1.4 * side, 5.0)], METAL)
    for side in (1, -1):                         # armoured cheeks, and the engines
        _plate(b, [(18.0, 9.0 * side, 2.4), (-16.0, 10.8 * side, 2.8), (-16.0, 10.8 * side, -2.8),
                   (18.0, 9.0 * side, -2.4)], PANEL)
        for right, up in ((7.2, 2.6), (7.2, -2.6), (2.6, 0.0)):
            _pod(b, right * side, up, -18.0, -29.5, 1.9, HULL if up > 0 else HULL_DARK)
    return b.finish()


SHIP_MODELS = {1: skiff, 2: corvette, 3: vex_raider, 4: vex_champion, 5: vex_corona,
               6: heavy_cruiser, 7: heavy_corvette}


def ship_model(model_id: int) -> dict | None:
    fn = SHIP_MODELS.get(model_id)
    return fn() if fn else None
