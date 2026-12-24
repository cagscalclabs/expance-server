"""The light that fills space near what shines: VIEW's glow (1.26).

Space is not black next to a star. What gives off light where a ship is
(SOURCES: a body kind -> how strong and what colour) tints the whole view, and
more the closer it is; toward the brightest one the glow deepens in rings
round it. The client draws only the rings: their colours, and the tint, are
palette entries of its own (protocol.GLOW_COLORS), so a change of light costs
it nothing to show.

A new phenomenon that shines (a pulsar, a gamma-ray burst) is an entry in
SOURCES.
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from . import defaults as D
from . import physics as PH
from . import protocol as P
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
RING_PX, RING_PX_FULL = 40, 320          # the glow's width round the body: faint, full
MIN_LEVEL = 0.02
HOLE_RGB = (255, 150, 70)
AMBIENT_DEEP, CORE_DEEP = 2.2, 1.5       # the colour's own depth: far from the source, near it


def _deep(rgb, power: float) -> tuple[float, ...]:
    """A colour as strong as it was, but fuller: pale light looks like dust when dim."""
    top = max(rgb)
    return tuple(top * (v / top) ** power for v in rgb)


def _star(b: SBody, seed: int, d: float) -> tuple[float, tuple, float]:
    f = PH.flux(b.lum, d) / PH.SOLAR_CONSTANT
    lo, hi = math.log10(STAR_FAINT), math.log10(STAR_FULL)
    level = (math.log10(f) - lo) / (hi - lo) if f > 0 else 0.0
    return level, D.STAR_KINDS[seed % len(D.STAR_KINDS)], b.radius


def _hole(b: SBody, seed: int, d: float) -> tuple[float, tuple, float]:
    from .sim import ACCRETION_RADII
    disc = b.radius * ACCRETION_RADII
    return 1.0 - math.log10(max(1.0, d / disc)) / math.log10(HOLE_REACH), HOLE_RGB, disc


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


def glow(sim: Sim, s: Ship, cam: VW.Camera) -> P.Glow | None:
    """The light where s is, as `cam` sees it; None: dark."""
    info = sim.galaxy.sector(s.sx, s.sy)
    where = None
    tint = [0.0, 0.0, 0.0]
    best = None
    for i, b in enumerate(info.bodies):
        source = SOURCES.get(b.kind)
        if source is None:
            continue
        where = sim.where(s.sx, s.sy) if where is None else where
        rel = sim.rel_to(s, s.sx, s.sy, where[i])
        d = max(1.0, V.length(rel))
        level, rgb, radius = source(b, body_seed(info, i), d)
        if level < MIN_LEVEL:
            continue
        level = min(1.0, level)
        c = cam.to_cam(rel)
        facing = c[2] / max(1.0, V.length(c))
        deep = _deep(rgb, AMBIENT_DEEP)
        share = level * (AMBIENT + AMBIENT_FACING * facing)
        for k in range(3):
            tint[k] += share * deep[k]
        if radius and (best is None or level > best[0]):
            best = (level, rgb, radius, c)
    if best is None and not any(tint):
        return None
    ambient = tuple(min(110, int(round(DARK[k] + tint[k]))) for k in range(3))
    if best is not None:
        level, rgb, radius, c = best
        p = VW.project(c)
        if p is not None:
            r0 = int(min(P.GLOW_R_MAX // 2, VW.FOCAL * radius / c[2])) & ~3
            r = min(P.GLOW_R_MAX, r0 + int(RING_PX + RING_PX_FULL * level) & ~3)
            x, y = int(round(p[0])), int(round(p[1]))
            if -r < x < P.VIEW_W + r and -r < y < P.VIEW_H + r:
                k = 0.30 + 0.60 * level
                core = tuple(max(a, int(k * v)) for a, v in zip(ambient, _deep(rgb, CORE_DEEP)))
                return P.Glow(x, y, r0, r, core, ambient)
    return P.Glow(0, 0, 0, 0, ambient, ambient)


def light_at(g: P.Glow | None, x: float, y: float) -> float:
    """How bright the background is there, 0..255 (a star dimmer than that is lost in it)."""
    if g is None:
        return 0.0
    k = g.weight(math.hypot(x - g.x, y - g.y)) if g.r else 0.0
    rgb = [a + (c - a) * k for c, a in zip(g.core, g.ambient)]
    return 0.3 * rgb[0] + 0.59 * rgb[1] + 0.11 * rgb[2]


__all__ = ["SOURCES", "body_seed", "glow", "light_at"]
