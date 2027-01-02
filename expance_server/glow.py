"""The light that fills space near what shines: VIEW's glow (1.26).

Space is not black next to a star. What gives off light where a ship is
(SOURCES: a body kind -> how strong and what colour) tints the whole view, and
more the closer it is; toward the brightest one the glow deepens in a halo
round it. The halo is a sprite like any other (`halo`), rendered here once per
size and kept in the client's pool: the client only blits it. (It used to paint
rings across the whole view itself, all of it again at every move: 7 frames a
second in a turn, where this makes about twice that.) The tint and the
halo's colours are palette entries of the client's own (protocol.GLOW_COLORS),
so a change of light costs it nothing to show.

A new phenomenon that shines (a pulsar) is an entry in SOURCES; one that comes and
goes (a flare, a gamma-ray burst) raises the level of what it comes from (_sector_lights).
"""
from __future__ import annotations

import math
from functools import lru_cache
from typing import TYPE_CHECKING

import numpy as np

from . import defaults as D
from . import magnetar as MG
from . import pulsar as PU
from . import singularity as SG
from . import stellar as ST
from . import physics as PH
from . import protocol as P
from . import raster as R
from . import vec as V
from . import view as VW
from .protocol import BodyKind

if TYPE_CHECKING:                                   # pragma: no cover
    from .galaxy import SBody
    from .sim import Ship, Sim

DARK = (0, 0, 10)              # space with no light in it (raster.UI_RGB[0])
STAR_FAINT, STAR_FULL = 0.3, 150.0     # x Earth's sunlight: where a star's glow starts, and is full
HOLE_REACH = 30.0              # x a black hole's disc: its glow starts
NEBULA_LIGHT, NEBULA_REACH = 0.45, 1.6   # inside one; radii out where it is gone
AMBIENT, AMBIENT_FACING = 0.26, 0.08     # of the light's colour everywhere, and more looking at it
HALO_PX, HALO_PX_FULL = 24, 72           # the halo's width round the body: faint, full
HALO_STEPS = (0, 4, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256, 320, 400)   # px: the body's size, as the halo knows it
NEAR = 0.6                               # a level from which space itself lights up, toward 1:
AMBIENT_NEAR, HALO_NEAR = 0.18, 72       # ... so much more of the colour everywhere, and px of halo
AMBIENT_MAX = 115                        # (more, and the orange and grey text drowns)
KEY, KEY_NEAR = 0.80, 0.50               # what a star lights of a hull facing it: far, and more near it
FILL, FILL_NEAR = 0.45, 0.35             # what shows of the side in shadow: far, and so much of the ambient near
NEBULA_FILL = 0.8
HULL_STEP, HULL_REST = 24.0, 4.0         # deg the light swings before the pilot's hull is lit anew: turning, at rest
HULL_WAIT = 8                            # views between two of them at rest
HALO_CUT = 24                            # a disc this big hides the halo's middle: left out
MIN_LEVEL = 0.02
BURST_RGB = (190, 215, 255)              # a gamma-ray burst, as the eye has it
AMBIENT_DEEP, CORE_DEEP = 2.2, 1.5       # the colour's own depth: far from the source, near it


def _deep(rgb, power: float) -> tuple[float, ...]:
    """A colour as strong as it was, but fuller: pale light looks like dust when dim."""
    top = max(rgb)
    return tuple(top * (v / top) ** power for v in rgb)


def _near(level: float) -> float:
    return max(0.0, min(1.0, level) - NEAR) / (1.0 - NEAR)


def _star(b: SBody, seed: int, d: float) -> tuple[float, tuple, float]:
    f = PH.flux(b.lum, d) / PH.SOLAR_CONSTANT
    lo, hi = math.log10(STAR_FAINT), math.log10(STAR_FULL)
    level = (math.log10(f) - lo) / (hi - lo) if f > 0 else 0.0
    return level, D.star_kind(b.look).rgb, b.radius


def _hole(b: SBody, seed: int, d: float) -> tuple[float, tuple, float]:
    kind, disc = D.hole_kind(b.look), PH.disc_radius(b.radius)
    level = 1.0 - math.log10(max(1.0, d / disc)) / math.log10(HOLE_REACH)
    # (bare: no light at all. The halo starts at the shadow: from the disc's edge there would be a gap round it)
    return level * kind.gas if level > 0 else level, kind.rgb, disc * D.HOLE_SHADOW


def _nebula(b: SBody, seed: int, d: float) -> tuple[float, tuple, float]:
    one, two = D.NEBULA_TINTS[seed % len(D.NEBULA_TINTS)]
    out = (NEBULA_REACH - d / b.radius) / (NEBULA_REACH - 1.0)
    return NEBULA_LIGHT * min(1.0, out), tuple((x + y) / 2 for x, y in zip(one, two)), 0.0


# kind -> (body, its seed, distance) -> (level 0..1, colour, the shining thing's radius in m;
# 0: no rings, it is all round)
SOURCES = {BodyKind.STAR: _star, BodyKind.BLACK_HOLE: _hole, BodyKind.NEBULA: _nebula}


def body_seed(info, i: int) -> int:
    """What a body's look is drawn from (Sim._draw_body)."""
    return (info.seed16 * 131 + i * 7919) & 0xFFFF


def lights(bodies) -> list[tuple[float, tuple, float, V.Vec, int]]:
    """What shines, of `bodies`: (body, its seed, the way to it in m) each. Returns
    (level, colour, radius, way, kind) rows; a level under 0 is too far to tint space."""
    out = []
    for b, seed, rel in bodies:
        source = SOURCES.get(b.kind)
        if source is not None:
            level, rgb, radius = source(b, seed, max(1.0, V.length(rel)))
            out.append((min(1.0, level), rgb, radius, rel, b.kind))
    return out


def _sector_lights(sim: Sim, s: Ship) -> list:
    info = sim.galaxy.sector(s.sx, s.sy)
    if not any(b.kind in SOURCES for b in info.bodies):
        return []
    where = sim.where(s.sx, s.sy)
    out = lights((b, body_seed(info, i), sim.rel_to(s, s.sx, s.sy, where[i]))
                 for i, b in enumerate(info.bodies) if b.kind in SOURCES)
    burst = MG.flash(sim, info.env)
    if burst > 0:                                    # a magnetar's flare: seen all over its sector
        out = [(min(1.0, max(level, 0.0) + 0.6 * burst), *rest) if rest[-1] == BodyKind.STAR
               else (level, *rest) for level, *rest in out]
    burst = SG.flash(sim, info.env)
    if burst > 0:                                    # a black hole's gamma-ray burst: likewise
        out = [(min(1.0, max(level, 0.0) + 0.8 * burst), tuple(c + (w - c) * burst for c, w in zip(rgb, BURST_RGB)),
                *rest) if rest[-1] == BodyKind.BLACK_HOLE else (level, rgb, *rest) for level, rgb, *rest in out]
    burst = PU.flash(sim, s)
    if burst > 0:                                    # a pulsar's beam sweeping past this ship
        out = [(min(1.0, max(level, 0.0) + 0.7 * burst), *rest) if rest[-1] == BodyKind.STAR
               else (level, *rest) for level, *rest in out]
    burst = ST.flash(sim, s)
    if burst > 0:                                    # a solar flare from an ordinary star
        out = [(min(1.0, max(level, 0.0) + 0.5 * burst), *rest) if rest[-1] == BodyKind.STAR
               else (level, *rest) for level, *rest in out]
    burst = sim.novae.glow_boost(s.sx, s.sy)
    if burst > 0:                                    # imminent collapse or supernova flash
        out = [(min(1.0, max(level, 0.0) + 0.85 * burst),
                tuple(c + (255.0 - c) * 0.65 * burst for c in rgb), *rest)
               if rest[-1] in (BodyKind.STAR, BodyKind.NEBULA)
               else (level, rgb, *rest) for level, rgb, *rest in out]
    return out


def tint(shining, forward: V.Vec) -> tuple[tuple[int, int, int], tuple | None] | None:
    """The colour of space (0..255) looking along `forward`, and the row of `shining`
    (lights()) that has the halo, if one does. None: dark."""
    rgb3 = [0.0, 0.0, 0.0]
    best = None
    for row in shining:
        level, rgb, radius, rel, _ = row
        if level < MIN_LEVEL:
            continue
        facing = V.dot(forward, rel) / max(1.0, V.length(rel))
        deep = _deep(rgb, AMBIENT_DEEP)
        share = level * (AMBIENT + AMBIENT_FACING * facing) + AMBIENT_NEAR * _near(level) * (radius > 0)
        for k in range(3):
            rgb3[k] += share * deep[k]
        if radius and (best is None or level > best[0]):
            best = row
    if best is None and not any(rgb3):
        return None
    ambient = [DARK[k] + rgb3[k] for k in range(3)]
    over = max(1.0, max(ambient) / AMBIENT_MAX)          # (all three less, or the colour shifts)
    return tuple(int(round(c / over)) for c in ambient), best


def halo_width(level: float) -> float:
    """px of the calculator's view (VW.FOCAL), round the body."""
    return HALO_PX + (HALO_PX_FULL - HALO_PX) * level + HALO_NEAR * _near(level)


def core(level: float, rgb, ambient) -> tuple[int, int, int]:
    """The halo's colour where it is deepest."""
    k = 0.30 + 0.60 * level
    return tuple(max(a, int(k * v)) for a, v in zip(ambient, _deep(rgb, CORE_DEEP)))


def _shift_rgb(rgb: tuple[int, int, int], shift: float) -> tuple[int, int, int]:
    """Shift an ambient/core colour toward blueshift (shift > 0) or redshift (shift < 0)."""
    r, g, b = rgb
    if shift > 0.0:
        t = min(1.0, shift)
        lum = max(r, g, b, 1) / 255.0
        target = (90.0 * lum + 20.0, 175.0 * lum + 35.0, 255.0 * lum + 40.0)
        return (int(round(min(255, r * (1.0 - t) + target[0] * t))),
                int(round(min(255, g * (1.0 - t) + target[1] * t))),
                int(round(min(255, b * (1.0 - t) + target[2] * t))))
    t = min(1.0, -shift)
    return (int(round(min(255, r * (1.0 + 0.35 * t) + 30 * t))),
            int(round(g * (1.0 - 0.75 * t))),
            int(round(b * (1.0 - 0.90 * t))))


def glow(sim: Sim, s: Ship, cam: VW.Camera, hole: VW.HoleView | None = None) -> P.Glow | None:
    """The light where s is, as `cam` sees it; None: dark."""
    got = tint(_sector_lights(sim, s), cam.f.fwd)
    ambient = got[0] if got is not None else DARK
    best = got[1] if got is not None else None
    if hole is not None:
        facing_in = V.dot(cam.f.fwd, hole.dir_world)
        # Inside the visual shadow/horizon: outer space fades to pitch-black DARK,
        # while looking away reveals a filled (r0=0) blueshifted sky-window disc.
        if hole.beta > 0.25:
            in_t = min(1.0, (hole.beta - 0.25) / 0.73)
            fade = max(0.0, 1.0 - in_t * 1.4)
            ambient = tuple(int(round(DARK[k] + (ambient[k] - DARK[k]) * fade)) for k in range(3))
            u_out = (-hole.dir_world[0], -hole.dir_world[1], -hole.dir_world[2])
            c_out = cam.dir_to_cam(u_out)
            if c_out[2] > 0.05:
                px_out = VW.CX + VW.FOCAL * c_out[0] / c_out[2]
                py_out = VW.CY - VW.FOCAL * c_out[1] / c_out[2]
                cone_r = VW.FOCAL * math.sqrt(max(0.0, 1.0 - hole.beta * hole.beta)) / max(0.2, hole.beta)
                r = max(16, min(P.GLOW_R_MAX // 2, int(cone_r * 1.15 + 8) // 8 * 8))
                x, y = int(round(px_out)), int(round(py_out))
                if -r < x < P.VIEW_W + r and -r < y < P.VIEW_H + r:
                    win_core = (min(255, int(65 + 110 * in_t)),
                                min(255, int(130 + 95 * in_t)),
                                min(255, int(210 + 45 * in_t)))
                    return P.Glow(x, y, 0, r, win_core, DARK)
            return P.Glow(0, 0, 0, 0, ambient, ambient)
        if hole.z_shift > 0.0 and abs(facing_in) > 0.1:
            ambient = _shift_rgb(ambient, -hole.z_shift * facing_in * 0.9)
    if got is None:
        return None
    if best is not None:
        level, rgb, radius, rel, _ = best
        if hole is not None and hole.z_shift > 0.0:
            facing_in = V.dot(cam.f.fwd, hole.dir_world)
            if abs(facing_in) > 0.1:
                rgb = _shift_rgb(tuple(int(round(c)) for c in rgb), -hole.z_shift * facing_in * 0.9)
        c = cam.to_cam(rel)
        p = VW.project(c)
        if p is not None:
            r0 = int(min(P.GLOW_R_MAX // 2, VW.FOCAL * radius / c[2])) & ~3
            r0 = max(k for k in HALO_STEPS if k <= r0)
            r = r0 + int(halo_width(level) + 4) // 8 * 8
            x, y = int(round(p[0])), int(round(p[1]))
            if -r < x < P.VIEW_W + r and -r < y < P.VIEW_H + r:
                return P.Glow(x, y, r0, r, core(level, rgb, ambient), ambient)
    return P.Glow(0, 0, 0, 0, ambient, ambient)


def starlight(sim: Sim, s: Ship) -> tuple[V.Vec, tuple, tuple] | None:
    """What lights the hulls round s: the way to it (world), and how much of r, g, b
    it lights and leaves in shadow (raster.lamp). The brightest thing in the
    sector, however far: eyes get used to little light. None: nothing here shines."""
    return hull_light(_sector_lights(sim, s))


def hull_light(shining) -> tuple[V.Vec, tuple, tuple] | None:
    """starlight() from the rows of lights()."""
    best = None
    haze = [0.0, 0.0, 0.0]
    for level, rgb, radius, rel, kind in shining:
        level = max(0.0, level)
        if not radius:
            for k in range(3):
                haze[k] += NEBULA_FILL * level * rgb[k] / 255
        elif (level > 0.0 or kind == BodyKind.STAR) and (best is None or level > best[0]):
            best = level, rgb, rel
    if best is None:
        return (None, (0.95,) * 3, tuple(0.22 + h for h in haze)) if any(haze) else None
    level, rgb, rel = best
    top = max(rgb)
    hue = D.cast(rgb)
    key = tuple((KEY + KEY_NEAR * level) * h for h in hue)
    fill = tuple(FILL + FILL_NEAR * _near(level) * c / top + z for c, z in zip(rgb, haze))
    return V.norm(rel), key, fill


def lamps(sim: Sim, s: Ship, cam: VW.Camera, sprites, turning: bool) -> tuple:
    """The lamps for this view: (the pilot's own ship's, the others').

    A hull that holds still on the screen is sent once; lit by a star it changes
    as the ship turns under it. So its light swings in steps of HULL_STEP, and
    comes to where it belongs when the turn ends. Everything else is drawn anew
    in a turn anyway."""
    lit = starlight(sim, s)
    if lit is None:
        return None, None
    d, key, fill = lit
    d = VW.LIGHT if d is None else cam.dir_to_cam(d)
    if sprites is None:
        return (VW.Lamp(d, key, fill),) * 2
    own, at = sprites.hull_light or (None, 0)
    off = 180.0 if own is None else math.degrees(math.acos(max(-1.0, min(1.0, V.dot(own, d)))))
    if off > HULL_STEP or not turning and off > HULL_REST and sprites.frame - at >= HULL_WAIT:
        own = d
        sprites.hull_light = own, sprites.frame
    return VW.Lamp(own, key, fill), VW.Lamp(d, key, fill)


@lru_cache(maxsize=64)
def _halo(r0: int, r: int, hollow: bool) -> tuple[list[int], np.ndarray, np.ndarray, int]:
    k = 1 if r <= 100 else 2 if r <= 240 else 3          # each pixel 2 x 2, 4 x 4 or 8 x 8 on the screen
    n = 2 * r >> k
    c = (np.arange(n) + 0.5) * (1 << k) - r
    d = np.hypot(c[:, None], c[None, :])
    ring = np.clip((d - r0) * P.GLOW_RINGS / max(1, r - r0), 0, P.GLOW_RINGS - 1).astype(np.uint8)
    mask = d < r
    if hollow:
        mask &= d > r0 - 8
    return list(P.GLOW_COLORS[1:]), ring, mask, k


def halo(dl: VW.DrawList, g: P.Glow | None, hollow: bool = True) -> bool:
    """Draw g's halo: under everything else, so after it. `hollow`: something covers its middle."""
    if g is None or not g.r or dl.sprites is None:
        return False
    hollow = hollow and g.r0 >= HALO_CUT
    colors, nib, mask, k = _halo(g.r0, g.r, hollow)
    pl = dl.sprites.place(("halo",), ("halo", g.r0, g.r, hollow), (g.x, g.y),
                          lambda: R.Sprite4(colors, nib, mask, g.x - g.r, g.y - g.r, k), cache=True)
    return dl.sprite(pl)


def wire(g: P.Glow | None) -> P.Glow | None:
    """What VIEW says of it: the colours. No rings: the halo is a sprite."""
    return None if g is None else P.Glow(0, 0, 0, 0, g.core, g.ambient)


def light_at(g: P.Glow | None, x: float, y: float) -> float:
    """How bright the background is there, 0..255 (a star dimmer than that is lost in it)."""
    if g is None:
        return 0.0
    k = g.weight(math.hypot(x - g.x, y - g.y)) if g.r else 0.0
    rgb = [a + (c - a) * k for c, a in zip(g.core, g.ambient)]
    return 0.3 * rgb[0] + 0.59 * rgb[1] + 0.11 * rgb[2]


__all__ = ["SOURCES", "body_seed", "core", "glow", "halo", "halo_width", "hull_light", "lamps", "light_at",
           "lights", "starlight", "tint", "wire"]
