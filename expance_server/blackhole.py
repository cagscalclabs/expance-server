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
