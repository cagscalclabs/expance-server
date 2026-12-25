"""Weapon fire and impact effects as glowing sprites.

Everything here is a light source on a black sky: laser bolts, rocket
motors, fireballs, shield flares. Sprites have 1-bit transparency, so the
soft glow around each one is an ordered dither: the halo's pixels thin out
with its brightness, which reads as light falling off over space (and as
the classic dithered glow over a planet or a hull).

Images are made in local pixels around a centre, cached by their quantised
parameters, and anchored anywhere on screen (the calculator clips sprites
at the view edges), so a bolt at any position or an explosion frame of a
given size is rendered and sent once per client, then redrawn from the
calculator's sprite pool.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from . import defaults as DF
from .clock import TICK_RATE, ticks
from . import raster as R

# 4x4 ordered dither thresholds
BAYER4 = (np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]],
                   np.float32) + 0.5) / 16.0

# effect kinds
SPARK = 1          # a laser bolt hitting a hull
BLAST = 2          # a rocket warhead
DEATH = 3          # a ship breaking up

TEAM_PLAYER, TEAM_VEX = 0, 1
WHITE = np.array([255, 255, 240], np.float32)

BOLT_ANGLES = 32
BOLT_LENGTHS = (0, 3, 4, 6, 8, 11, 15, 20, 27, 36, 48, 64)
MAX_LOCAL = 26     # local radius in sprite pixels; bigger effects use 2x/4x/8x pixels


@dataclass(frozen=True, eq=False)
class FxImage:
    """A local image: colour, 1-bit alpha, the centre pixel, the scale."""
    rgb: np.ndarray
    alpha: np.ndarray
    cx: int
    cy: int
    k: int

    def at(self, ax: int, ay: int) -> R.RGBA:
        """Positioned so the centre lands on screen point (ax, ay)."""
        s = 1 << self.k
        return R.RGBA(self.rgb, self.alpha, ax - self.cx * s, ay - self.cy * s, self.k)


def _dither(a: np.ndarray) -> np.ndarray:
    h, w = a.shape
    th = np.tile(BAYER4, (h // 4 + 1, w // 4 + 1))[:h, :w]
    return (a > th).astype(np.float32)


def _grid(n: int) -> tuple[np.ndarray, np.ndarray]:
    """Pixel-centre coordinates of an n x n image, relative to its centre."""
    y, x = np.mgrid[0:n, 0:n].astype(np.float32)
    c = n / 2.0
    return x + 0.5 - c, y + 0.5 - c


def _image(rgb: np.ndarray, a: np.ndarray, k: int = 0) -> FxImage:
    n = a.shape[0]
    return FxImage(np.clip(rgb, 0, 255), _dither(np.clip(a, 0, 1)), n // 2, n // 2, k)


def _ramp(t: np.ndarray, stops) -> np.ndarray:
    xs = [s for s, _ in stops]
    cols = np.array([c for _, c in stops], np.float32)
    return np.stack([np.interp(t, xs, cols[:, i]) for i in range(3)], -1)


def quantize_px(r: float) -> int:
    """Effect radii in ~20 % steps (few distinct sprites to cache)."""
    if r <= 4:
        return max(1, int(round(r)))
    return int(round(math.exp(round(math.log(r) / 0.18) * 0.18)))


def _local(rq: int) -> tuple[float, int]:
    """(local radius in sprite pixels, scale log2) for an on-screen radius."""
    k = 0
    rr = float(rq)
    while rr > MAX_LOCAL and k < 3:
        k += 1
        rr = rq / (1 << k)
    return rr, k


# --------------------------------------------------------------------------
# laser bolts
# --------------------------------------------------------------------------
def bolt_length(px: float) -> int:
    return min(BOLT_LENGTHS, key=lambda q: abs(q - px))


# laser looks (ships.LaserSpec.style): glow width, core width
BOLT_STYLES = {0: (2.6, 1.1),     # pulse
               1: (1.7, 0.8),     # burst: thin and quick
               2: (3.6, 1.7),     # beam: a thick, hot lance
               3: (4.6, 2.4),     # plasma: a fat, glowing slug
               4: (3.8, 1.9),     # disruptor: a green bolt of plasma
               5: (5.0, 2.2),     # solar pulse: a blinding white-gold flare
               6: (4.4, 1.5)}     # arc cannon: a violet discharge
DISRUPTOR_STYLE, SOLAR_STYLE, ARC_STYLE = 4, 5, 6
# a bolt's colour is its weapon's, whoever fires it: lasers red, the plasma
# cannon gold, disruptors green, solar pulses near white, arcs violet
LASER_RED, PLASMA_GOLD, DISRUPTOR_GREEN = (255, 64, 60), (255, 196, 64), (70, 255, 120)
SOLAR_WHITE, ARC_VIOLET = (255, 240, 200), (178, 110, 255)
BOLT_RGB = {0: LASER_RED, 1: LASER_RED, 2: LASER_RED, 3: PLASMA_GOLD,
            DISRUPTOR_STYLE: DISRUPTOR_GREEN, SOLAR_STYLE: SOLAR_WHITE,
            ARC_STYLE: ARC_VIOLET}


def bolt_rgb(team: int, style: int = 0) -> tuple[int, int, int]:
    """A bolt's colour, by its weapon's look (`team` no longer matters; it
    stays for recordings that carry it)."""
    return BOLT_RGB.get(style, LASER_RED)


@lru_cache(maxsize=2048)
def bolt(team: int, ang: int, length: int, style: int = 0) -> FxImage:
    """A bolt of light `length` px long, moving toward screen angle
    ang * 360/BOLT_ANGLES (0 = right, y down): a white-hot core tapering
    back from a bright head, in a coloured glow."""
    th = ang * 2 * math.pi / BOLT_ANGLES
    ux, uy = math.cos(th), math.sin(th)
    glow_w, core_w = BOLT_STYLES.get(style, BOLT_STYLES[0])
    n = int(math.ceil(length + 2 * glow_w + 4)) | 1
    px, py = _grid(n)
    L = max(length, 1e-3)
    t = np.clip((px * ux + py * uy) / L + 0.5, 0.0, 1.0)        # 0 tail .. 1 head
    q = (t - 0.5) * length
    d = np.hypot(px - q * ux, py - q * uy)
    taper = 0.3 + 0.7 * t ** 1.5
    hx, hy = 0.5 * length * ux, 0.5 * length * uy               # the head
    dh = np.hypot(px - hx, py - hy)
    core = np.clip(core_w * taper + 0.25 - d, 0, 1)
    head = np.exp(-(dh / 1.6) ** 2)
    glow = np.exp(-(d / (glow_w * (0.55 + 0.45 * t))) ** 2) * taper
    bloom = np.exp(-(dh / (glow_w * 1.2)) ** 2)
    a = np.maximum.reduce([core, head, 0.9 * glow, 0.75 * bloom])
    col = np.array(bolt_rgb(team, style), np.float32)
    hot = np.clip(np.maximum(core, head), 0, 1)[..., None]
    rgb = col * (0.45 + 0.55 * np.maximum(glow, bloom))[..., None] * (1 - hot) + WHITE * hot
    return _image(rgb, a)


# --------------------------------------------------------------------------
# rockets
# --------------------------------------------------------------------------
# launcher looks (ships.LauncherSpec.style): motor colour burning / burnt out
MOTOR_RGB = {0: ((255, 150, 40), (190, 60, 30)),      # rocket: orange
             1: ((120, 190, 255), (60, 80, 170)),     # torpedo: blue-white
             2: ((255, 235, 140), (200, 120, 40))}    # dart: hot white-yellow


@lru_cache(maxsize=256)
def motor(rq: int, burning: bool, style: int = 0) -> FxImage:
    """A rocket's head: a white point in an orange glow (dim red once the
    motor has burnt out); torpedoes glow blue, darts white-yellow."""
    rr = max(1.5, float(rq))
    n = int(math.ceil(rr * 2 + 3)) | 1
    px, py = _grid(n)
    r = np.hypot(px, py)
    core = np.clip(1.3 - r, 0, 1) if burning else np.clip(0.8 - r, 0, 1)
    glow = np.exp(-(r / (rr * 0.55)) ** 2)
    hot, cold = MOTOR_RGB.get(style, MOTOR_RGB[0])
    col = np.array(hot if burning else cold, np.float32)
    a = np.maximum(core, glow * (0.95 if burning else 0.6))
    rgb = col * (0.5 + 0.5 * glow)[..., None] * (1 - core[..., None]) + WHITE * core[..., None]
    return _image(rgb, a)


TRAIL_AGES = 6


@lru_cache(maxsize=64)
def cache(rq: int, phase: int) -> FxImage:
    """A credit cache (salvage from a Vex wreck): a gold chip, a diamond
    with a bright facet, in a soft glow that pulses (phase 0..3)."""
    rr = max(2.0, float(rq))
    n = int(math.ceil(rr * 2.6 + 3)) | 1
    px, py = _grid(n)
    dia = (np.abs(px) + np.abs(py)) / rr               # 1 at the diamond's edge
    r = np.hypot(px, py) / rr
    chip = np.clip((1.0 - dia) * rr, 0, 1)
    facet = np.clip(1.0 - np.hypot(px + rr * 0.25, py + rr * 0.25) / (rr * 0.35), 0, 1)
    pulse = 0.55 + 0.15 * phase
    glow = np.exp(-(r / 1.1) ** 2) * pulse
    gold = np.array((255, 200, 60), np.float32)
    rgb = (gold * (0.55 + 0.45 * chip)[..., None] * (1 - facet[..., None])
           + WHITE * facet[..., None])
    rgb = rgb * np.maximum(chip, 0.6)[..., None] + gold * 0.6 * glow[..., None] * (1 - chip[..., None])
    a = np.maximum(chip, glow * 0.8)
    return _image(rgb, a)


@lru_cache(maxsize=512)
def puff(rq: int, age: int, seed: int) -> FxImage:
    """One puff of a rocket's exhaust trail: flame-coloured when fresh,
    then grey smoke that thins out."""
    rr = max(1.0, float(rq))
    n = int(math.ceil(rr * 2 + 2)) | 1
    px, py = _grid(n)
    r = np.hypot(px, py) / rr
    p = np.stack([px / rr * 1.7, py / rr * 1.7, np.full_like(px, seed * 3.1 + age * 0.7)], -1)
    nz = DF.fbm(p, 77 + seed, 3)
    t = age / (TRAIL_AGES - 1)
    dens = np.clip((1.0 - r) * 1.6 + (nz - 0.5) * 1.1, 0, 1) * (1.0 - 0.8 * t)
    temp = np.clip(1.0 - t * 1.6 - r * 0.4, 0, 1)
    rgb = _ramp(temp, [(0.0, (70, 66, 72)), (0.35, (150, 60, 30)), (0.65, (255, 140, 40)),
                       (1.0, (255, 230, 150))])
    return _image(rgb, dens)


# --------------------------------------------------------------------------
# explosions
# --------------------------------------------------------------------------
FIRE = [(0.00, (52, 46, 48)), (0.18, (96, 40, 30)), (0.36, (190, 50, 20)),
        (0.55, (250, 110, 24)), (0.72, (255, 180, 50)), (0.86, (255, 236, 140)),
        (1.00, (255, 255, 240))]
ARC = [(0.0, (20, 50, 140)), (0.45, (40, 120, 255)), (0.8, (130, 210, 255)),
       (1.0, (235, 250, 255))]


FX_RATE = 10                  # explosion images a second (each is shown for 1/10 s)


def frames_for(kind: int) -> int:
    """Images in an explosion of `kind`."""
    return {SPARK: 5, BLAST: 9, DEATH: 14}[kind]


def life_ticks(kind: int) -> int:
    """Ticks an explosion of `kind` lasts (its images at FX_RATE)."""
    return ticks(frames_for(kind) / FX_RATE)


def frame_at(kind: int, age: int) -> int:
    """The image an explosion `age` ticks old shows."""
    return min(frames_for(kind) - 1, age * FX_RATE // TICK_RATE)


@lru_cache(maxsize=1024)
def explosion(kind: int, frame: int, rq: int, seed: int, shield: bool) -> FxImage:
    """Frame `frame` of an explosion of on-screen radius rq px: a white
    flash, a turbulent fireball that cools from yellow through orange and
    red to smoke, flying sparks, and (for a ship) a shock ring. With
    `shield`, it bursts against an electric-blue flare of crackling arcs
    behind it."""
    nframes = frames_for(kind)
    rr, k = _local(rq)
    ext = 1.7 if shield else (1.45 if kind == DEATH else 1.3)
    n = int(math.ceil(rr * ext)) * 2 + 3
    px, py = _grid(n)
    u, v = px / rr, py / rr                      # in fireball radii
    r = np.hypot(u, v)
    ang = np.arctan2(v, u)
    t = (frame + 0.5) / nframes

    # --- the fireball
    grow = 1.0 - (1.0 - t) ** 2.2
    front = 0.28 + 0.72 * grow
    p = np.stack([u * 2.1, v * 2.1, np.full_like(u, seed * 5.3 + t * 1.8)], -1)
    nz = DF.fbm(p, 1000 + seed, 4)
    edge = front * (0.72 + 0.56 * nz)
    inside = np.clip((edge - r) / (0.07 * front) + 0.5, 0, 1)
    cool = t * (1.25 if kind == SPARK else 1.05)
    temp = np.clip((1.15 - cool) * (1.0 - 0.75 * r / np.maximum(edge, 1e-3))
                   + (nz - 0.5) * 0.5, 0, 1)
    # late frames break up into smoke
    dens = np.clip((2.3 - t * 2.4 + (nz - 0.5) * 3.0) * 1.5, 0, 1)
    fa = inside * dens
    frgb = _ramp(temp, FIRE)

    # flash: a white-hot core with a wide bloom, gone after the first frames
    fl = (1.0 - t) ** 4
    flash = np.clip(np.exp(-(r / (0.4 + 0.3 * t)) ** 2) * fl * 1.6, 0, 1)
    bloom = np.exp(-(r / 0.7) ** 2) * fl * 0.7
    # glow of the fireball on the dark around it
    halo = np.exp(-(np.maximum(r - edge, 0) / 0.16) ** 2) * (1.0 - t) ** 2 * 0.45

    # sparks: streaks flying out along a few seeded rays
    rng = np.random.default_rng(seed * 7919 + kind)
    nsp = {SPARK: 7, BLAST: 10, DEATH: 16}[kind]
    sp = np.zeros_like(r)
    for _ in range(nsp):
        a0 = rng.uniform(-math.pi, math.pi)
        speed = rng.uniform(0.7, 1.35) * (1.2 if kind == DEATH else 1.0)
        head = 0.25 + speed * grow * 1.05
        dang = np.abs((ang - a0 + math.pi) % (2 * math.pi) - math.pi)
        width = 0.55 / np.maximum(r * rr, 1.0)              # ~half a pixel across
        along = np.clip(1.0 - np.abs(r - (head - 0.12)) / 0.14, 0, 1)
        sp = np.maximum(sp, along * np.clip(1.0 - dang / width, 0, 1) * (1.0 - t ** 1.4))
    srgb = _ramp(np.clip(0.75 + 0.25 * sp, 0, 1), FIRE)

    # shock ring for a ship breaking up
    ring = np.zeros_like(r)
    if kind == DEATH:
        rr_ring = 0.4 + 1.0 * grow
        ring = np.exp(-((r - rr_ring) / 0.05) ** 2) * (1.0 - t) * 0.7

    # composite (front to back): sparks, flash, fireball, ring/halo
    a = np.zeros_like(r)
    rgb = np.zeros(r.shape + (3,), np.float32)

    def over(rgb, a, crgb, ca):
        ca = np.clip(ca, 0, 1)[..., None]
        return rgb + crgb * ca * (1 - a[..., None]), a + ca[..., 0] * (1 - a)

    rgb, a = over(rgb, a, srgb, sp)
    rgb, a = over(rgb, a, WHITE, flash)
    rgb, a = over(rgb, a, frgb, fa)
    rgb, a = over(rgb, a, _ramp(np.full_like(r, 0.8), FIRE), bloom)
    rgb, a = over(rgb, a, np.array((255, 200, 150), np.float32), ring)
    rgb, a = over(rgb, a, _ramp(np.full_like(r, 0.6), FIRE), halo)

    if shield:
        # an electric-blue flare behind the fireball: a bright disc of
        # struck shield, crackling arcs, an expanding ring of the bubble
        st = (1.0 - t) ** 1.1
        rim_r = front * 1.22 + 0.12                          # struck patch of the bubble
        disc = np.clip((rim_r - r) / 0.05 + 0.5, 0, 1) * np.clip(st * 2.2 - 0.25, 0, 1)
        fringe = np.exp(-(np.maximum(r - rim_r, 0) / 0.12) ** 2) * st * 0.6
        q = np.stack([np.cos(ang) * 3.0, np.sin(ang) * 3.0, r * 2.2 - t * 5.0 + seed], -1)
        fil = DF.ridged(q, 500 + seed, 3)
        arcs = (fil > 0.975 - 0.015 * st) * (r > rim_r * 0.9) \
            * (r < rim_r + 0.5 * (0.5 + 0.5 * grow)) * (t < 0.5)
        e = np.clip(np.maximum.reduce([disc, fringe, arcs.astype(np.float32)]), 0, 1)
        shade = np.clip(np.where(arcs, 0.82, 0.3 + 0.6 * (r / rim_r) ** 2 * st), 0, 0.9)
        brgb = _ramp(shade, ARC)
        rgb, a = over(rgb, a, brgb, e)

    out = np.where(a[..., None] > 1e-4, rgb / np.maximum(a, 1e-4)[..., None], 0)
    return _image(out, a, k)
