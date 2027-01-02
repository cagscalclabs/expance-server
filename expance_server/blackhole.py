"""What a black hole looks like: light traced through Schwarzschild space.

Units: G = c = M = 1 (horizon 2, photon sphere 3, last stable orbit 6). A ray
seen `b` from the hole's centre stays in one plane and obeys u'' = 3u^2 - u for
u = 1/r, so one table of u(b, angle) holds every ray there is. Where a ray's
plane cuts the disc's, the table says how far out: once in front or bent over
the top, and again half a turn on (the far side's underneath). Any view of the disc is then a few lookups per pixel.
"""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np

B_CRIT = 3.0 * math.sqrt(3.0)      # closer than this a ray falls in: the shadow's radius
R_IN, R_FULL = 3.3, 7.0            # the gas thins out as it plunges from the last stable orbit
R_FADE, R_OUT = 7.0, 19.0          # fades from here to its rim
IMAGES = 2                         # (the third is a hair's breadth: `ring` stands for it)
STARLIGHT = np.array((196.0, 208.0, 236.0), np.float32)
STEPS = 200                        # of the angle, per half turn
EXPOSURE = 3.4
BAYER = (np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]) + 0.5) / 16


@lru_cache(maxsize=1)
def _orbits() -> tuple[np.ndarray, np.ndarray]:
    """(b, u[b, step]): every ray, from far away (angle 0) on; 0 once it has
    left again, 1 once it has fallen in."""
    near = np.geomspace(1e-4, 20.0, 260)
    b = np.concatenate([np.linspace(0.05, B_CRIT - 1e-3, 120), B_CRIT + near])
    h = math.pi / STEPS
    u, v = np.zeros_like(b), 1.0 / b
    out = np.zeros((len(b), IMAGES * STEPS + 2), np.float32)
    alive = np.ones(len(b), bool)

    def bend(w):
        return 3.0 * w * w - w
    for k in range(1, out.shape[1]):
        k1, l1 = v, bend(u)
        k2, l2 = v + h / 2 * l1, bend(u + h / 2 * k1)
        k3, l3 = v + h / 2 * l2, bend(u + h / 2 * k2)
        k4, l4 = v + h * l3, bend(u + h * k3)
        u = np.where(alive, u + h / 6 * (k1 + 2 * k2 + 2 * k3 + k4), u)
        v = np.where(alive, v + h / 6 * (l1 + 2 * l2 + 2 * l3 + l4), v)
        fell, left = alive & (u > 0.5), alive & (u <= 0.0)
        u[fell], u[left] = 1.0, 0.0
        alive &= ~(fell | left)
        out[:, k] = u
    return b, out


def _smooth(x: np.ndarray) -> np.ndarray:
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def trace(x: np.ndarray, y: np.ndarray, tilt: float, gas: float, rgb) -> tuple[np.ndarray, np.ndarray]:
    """Colour (0..255) and opacity (0..1) at (x, y), in M from the hole's centre,
    y toward the disc's far side. tilt: radians the viewer is above the disc."""
    b = np.maximum(np.hypot(x, y), 1e-6)
    bs, table = _orbits()
    i = np.clip(np.searchsorted(bs, b) - 1, 0, len(bs) - 2)
    fb = np.clip((b - bs[i]) / (bs[i + 1] - bs[i]), 0.0, 1.0)
    shadow = b < B_CRIT
    nv, npix = math.sin(tilt), math.cos(tilt) * y / b
    first = np.arctan2(nv, -npix) % math.pi
    spin = -math.cos(tilt) * x                      # the ray's angular momentum about the disc's axis
    light, heat = np.zeros_like(b), np.zeros_like(b)
    clear = np.ones_like(b)                         # what the gas in front lets through
    for image in range(IMAGES):
        a = (first + image * math.pi) * STEPS / math.pi
        j = a.astype(np.int32)
        fa = a - j
        u = ((table[i, j] * (1 - fa) + table[i, j + 1] * fa) * (1 - fb)
             + (table[i + 1, j] * (1 - fa) + table[i + 1, j + 1] * fa) * fb)
        r = 1.0 / np.maximum(u, 1e-3)
        there = (r > R_IN) & (r < R_OUT)
        r = np.clip(r, R_IN, R_OUT)
        gap = _smooth((r - R_IN) / (R_FULL - R_IN)) * (1.0 - _smooth((r - R_FADE) / (R_OUT - R_FADE)))
        # gravity and the orbit's speed, toward us or away, in one: frequency seen / sent
        g = np.sqrt(1.0 - 3.0 / r) / (1.0 - spin * r ** -1.5)
        bands = 1.0 + 0.14 * np.sin(4.1 * r)
        glow = there * gap * bands * (R_FULL / r) ** 2.2 * (g / 0.75) ** 2 * clear
        light += glow
        # (mostly gravity's share, so that the rim of the hole is red all round)
        heat += glow * (0.3 * np.clip(g, 0.0, 1.1) + 0.7 * np.sqrt(1.0 - 3.0 / r)) / 0.75
        clear = clear * (1.0 - 0.85 * there * gap)
    heat = heat / np.maximum(light, 1e-6)
    lit = light * gas * EXPOSURE
    # starlight that went round the hole: all there is to see of a bare one
    ring = 0.7 * np.exp(-((b - B_CRIT - 0.2) / 0.3) ** 2) * ~shadow
    bent = ring > lit
    lit = np.maximum(lit, ring)
    hue = np.asarray(rgb, np.float32)
    ember = np.array((255.0, 46.0, 12.0), np.float32)
    warm = _smooth((heat - 0.72) / 0.28)[..., None]
    body = ember * (1.0 - warm) + hue * warm
    white = _smooth((lit * heat ** 3 - 0.75) / 1.1)[..., None]
    body = np.where(bent[..., None], STARLIGHT if gas == 0 else ember * 0.4 + hue * 0.6, body)
    col = body * np.clip(0.8 + 0.2 * lit, 0.0, 1.0)[..., None]
    col = col * (1.0 - white) + np.array((255.0, 252.0, 244.0), np.float32) * white
    alpha = np.clip(lit * 1.6, 0.0, 1.0)
    dark = shadow & (lit < 0.25)
    col = np.where(dark[..., None], 0.0, col)
    return col.astype(np.float32), np.where(shadow, 1.0, alpha).astype(np.float32)


def reach(tilt: float) -> float:
    """How far from the hole's centre its picture goes toward the disc's far or near side (M)."""
    return min(R_OUT + 2.0, 10.0 + R_OUT * math.sin(tilt))


# ---- falling in
NEAR_RS = 3.0                      # horizon radii: nearer than this it is as big as it really looks
FAR_CAP = math.radians(17.0)       # what it is drawn as from afar grows to this, then slowly on


def river(x: float) -> float:
    """How fast (c) space itself falls past x horizon radii from the centre:
    the speed of a ship that fell from far away. Past 1 inside the horizon."""
    return math.sqrt(1.0 / max(x, 1e-3))


def half_angle(x: float) -> float:
    """Half the angle (radians) a hole fills for who falls freely, x horizon
    radii from its centre: 42 degrees at the horizon, and never quite half the
    sky. (sin a = k (1 - v cos a), k = B_CRIT / r: the light that just gets away.)"""
    k, v = 0.5 * B_CRIT / max(x, 1e-3), river(x)
    lean = math.atan2(1.0, k * v)
    off = math.acos(min(1.0, k / math.hypot(1.0, k * v)))
    return lean + off if x < 1.5 else lean - off


def shown_half_angle(d: float, horizon: float, drawn: float) -> float:
    """The same as the game draws it, d from the centre: far away the shadow is
    `drawn` in radius, many times the horizon's, or nobody would see it. It
    never shrinks on the way in, and ends up as what it really is."""
    x = d / horizon
    real = half_angle(x)
    top = half_angle(NEAR_RS)
    span = math.log(max(drawn / horizon / NEAR_RS, 1.001))
    t = min(1.0, max(0.0, math.log(max(x, 1e-3) / NEAR_RS) / span))
    cap = top + (min(FAR_CAP, top) - top) * t
    far = math.atan(drawn / max(d, 1.0))
    return max(real, (far ** -4 + cap ** -4) ** -0.25)


def shift(angle, v: float):
    """Light's frequency seen / sent, arriving from `angle` off the hole's centre."""
    return 1.0 / np.maximum(1.0 - v * np.cos(angle), 0.05)


def bend(angle, half: float, v: float):
    """Where a thing `angle` off the hole's centre is seen: never in front of
    the hole. Deep in, the whole sky crowds to the hole's edge."""
    def einstein(a):
        return 0.5 * (a + np.sqrt(a * a + 4.0 * half * half))
    t = (einstein(angle) - half) / (einstein(math.pi) - half)
    return half + (math.pi - half) * t ** (1.0 + min(1.5, max(0.0, v - 0.6)))


def sky(angle: np.ndarray, side: np.ndarray, far: np.ndarray, half: float, v: float, tilt: float, gas: float,
        rgb) -> tuple[np.ndarray, np.ndarray]:
    """trace() for who is close: colour and opacity at `angle` off the hole's
    centre, (side, far) the unit way round it there. The sky's light, crowded and
    blue-shifted, makes a band round the hole."""
    b = B_CRIT * np.tan(np.minimum(angle, 3.1) / 2) / math.tan(half / 2)
    col, alpha = trace(b * side, b * far, tilt, gas, rgb)
    power = float(_smooth(np.float64((v - 0.45) / 0.6))) * min(1.6, 0.6 + 0.5 * v)
    wide = math.radians(2.0 + 3.0 * min(v, 3.0))
    off = angle - half
    band = np.where(off > 0, power * np.exp(-np.maximum(off, 0.0) / wide), 0.0)
    white = _smooth((band - 0.45) / 0.5)[..., None]
    hue = np.array((96.0, 150.0, 255.0), np.float32) * (1 - white) + 255.0 * white
    # a red rim where light only just gets away
    rim = np.exp(-(off / math.radians(1.3)) ** 2)[..., None] * min(1.0, power)
    hue = hue * (1 - rim) + np.array((255.0, 60.0, 20.0), np.float32) * rim
    lead = (band > alpha * 0.8)[..., None]
    return np.where(lead & (off > 0)[..., None], hue, col).astype(np.float32), \
        np.where(off > 0, np.maximum(alpha, np.clip(band * 1.45 - 0.25, 0, 1)), 1.0).astype(np.float32)
