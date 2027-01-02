"""Deterministic, lazily generated 256x256 galaxy at real scale.

A sector spans the full i16 range of light-seconds on x and y (65 536 ls,
about 131 AU) around its centre; the galaxy is one sector thick. Sectors are
generated on first use from a 32-bit seed with a self-contained PRNG (no
``random`` module), so the layout is identical on every Python version.

Positions are metres relative to the sector centre (floats; ~2 mm resolution
at the sector edge). Typical system: a star at the centre (0.5-5 ls radius),
planets on orbits of 60-4000 ls, a Waypoint station in high orbit of a
planet, asteroid fields, the odd nebula. Vex garrisons sit at planets or
asteroid fields at least 100 ls from any station.

Bodies move: each has a mass and a parent it circles (planets the star,
moons their planet) on a circular rail at the rate gravity gives it, or
holds a fixed offset from its parent (stations, high-orbit points). The
galaxy is placed for the moment the server starts (``start``, unix time),
so every restart finds the planets where they have got to; positions(t)
gives every body t seconds after that.
"""
from __future__ import annotations

import dataclasses
import functools
import math
from dataclasses import dataclass

from . import physics as PH
from .protocol import BODY_NAME_MAX, GALAXY_SIZE, MAX_BODIES, Body, BodyKind, to_fix

MASK32 = 0xFFFFFFFF
LS = 299_792_458.0                 # metres per light-second (the chart unit)
SECTOR_HALF_LS = 32768             # +- along x and y; also the z limit
SECTOR_LS = 2 * SECTOR_HALF_LS
SECTOR_HALF = SECTOR_HALF_LS * LS  # metres
SECTOR_M = SECTOR_LS * LS
HOME = (GALAXY_SIZE // 2, GALAXY_SIZE // 2)   # starting sector, has a station
MAX_RINGS = 9                      # rings of sectors that can open round HOME in the alpha world
FINAL_RING = 10                    # ... and the one that opens with the invasion (endgame.py)
BASES = 5                          # sectors of it that the Time-shifters hold
VOID = "void"                      # SectorInfo.env: void space (void.py), one sector in each ring
RELIC = "relic"                    # ... the Relic's: one sector of ring MAX_RINGS
MAGNETAR = "magnetar"              # ... a magnetar's (magnetar.py): one sector in each ring
SINGULAR = "singularity"           # ... a black hole's (singularity.py): one sector in each ring
UNSTABLE = "unstable"              # ... a late-stage star about to go supernova (supernova.py)
SHIFTED = "shifted"                # ... a Time-shifter base's: BASES sectors of FINAL_RING
EMPTY, CLOUD, WAYPOINT = "empty", "cloud", "waypoint"   # (ring_plan)
SUPERNOVA_PERCENT = 25             # chance a newly opened ring contains a late-stage star
EMPTY_PERCENT = 40                 # of a ring's sectors that are neither void nor a Waypoint's
CLOUD_PERCENT = 33                 # ... and of those with nothing in them, a lone gas cloud after all
BLOCK = 4                          # every 4x4 block of sectors has >= 1 station
STATION_RADIUS = 1000.0            # m
HIGH_ORBIT = 3.0                   # station / garrison distance, planet radii
GARRISON_MIN_LS = 100.0            # garrisons keep this far from stations
HEAT_CLEAR = 1.05                  # x the hot radius: clear of a star's heat
FRAME_RADII = 1.5 * 3.0            # a body carries along what is within this many of its radii, at least
BLACK_HOLE_PERCENT = 2             # of generated stars (never home)
BLACK_HOLE_MASS = (5, 30)          # solar masses
# a SINGULAR sector's: (percent of them, solar masses). The last are supermassive: any heavier,
# and there would be no space left in the sector outside its gravity well (22 000 ls)
SINGULAR_MASS = ((55, (5, 50)), (25, (100, 5_000)), (20, (100_000, 110_000)))
SUPERMASSIVE = 100_000             # solar masses, from here on
RADIATION = (0.0, 0.5, 0.9)        # how far its disc's radiation reaches, in radii of its well, by its heat
# how strong what the server flies is, by place (danger()): each ring out from
# the home sector is a step, and beyond it so is the way in to a sector's centre
RING_LEVEL, CENTRE_LEVEL = 0.5, 0.5     # hull: x (1 + a ring's) x (1 + the centre's)
RING_MIGHT, CENTRE_MIGHT = 0.15, 0.10   # damage dealt: 1 + a ring's + the centre's
# the space between two sectors: this close to the border they share
BORDER = 1000.0 * LS
STRAY_PERCENT = 20                 # of borders with a stray body adrift by them (_strays)
STRAY_KINDS = (("Rogue planet", 35), ("Comet", 30), ("Asteroid", 25), ("Black hole", 10))
STRAY_ALONG = 3000                 # ls: this near the middle of the border (where pilots cross)
STRAY_OFF = (350, 800)             # ls from it (further than the widest well of STRAY_HOLE_MASS)
STRAY_HOLE_MASS = (3, 10)          # solar masses


def ring_of(sx: int, sy: int) -> int:
    """How many sectors out from the home sector (sx, sy) is."""
    return max(abs(sx - HOME[0]), abs(sy - HOME[1]))


def danger(sx: int, sy: int, pos: tuple[float, float, float]) -> tuple[float, float]:
    """(level, might) of a hostile at `pos` in sector (sx, sy): its hull and
    what it hits with, times the plain ship's. The home sector has its own
    order (VEX_POSTS: easy round Earth, harder outward): (1, 1)."""
    ring = min(ring_of(sx, sy), FINAL_RING)
    if ring == 0:
        return 1.0, 1.0
    r = min(1.0, math.hypot(pos[0], pos[1]) / SECTOR_HALF)
    centre = 1.0 - math.sqrt(r)          # (most of what there is lies in the inner third)
    return ((1.0 + RING_LEVEL * ring) * (1.0 + CENTRE_LEVEL * centre),
            1.0 + RING_MIGHT * ring + CENTRE_MIGHT * centre)


def mix32(*vals: int) -> int:
    """Small avalanche hash of several ints into 32 bits."""
    h = 0x9E3779B9
    for v in vals:
        h ^= v & MASK32
        h = (h * 0x85EBCA6B) & MASK32
        h ^= h >> 13
        h = (h * 0xC2B2AE35) & MASK32
        h ^= h >> 16
    return h


class Rng:
    """xorshift32. Deterministic and portable."""

    def __init__(self, seed: int) -> None:
        self.state = (seed & MASK32) or 0x6D2B79F5

    def next(self) -> int:
        x = self.state
        x ^= (x << 13) & MASK32
        x ^= x >> 17
        x ^= (x << 5) & MASK32
        self.state = x
        return x

    def randint(self, lo: int, hi: int) -> int:
        return lo + self.next() % (hi - lo + 1)

    def unit(self) -> float:
        return self.next() / 4294967296.0

    def chance(self, percent: int) -> bool:
        return self.next() % 100 < percent


Vec = tuple[float, float, float]


@dataclass(frozen=True)
class SBody:
    """A body (simulation view): metres from the sector centre, where it
    is when the server starts. Its motion: `parent` (an index into the
    sector's bodies, -1: fixed in the sector) and, relative to the
    parent, dist * (p cos(phase + rate t) + q sin(phase + rate t))."""
    kind: int
    pos: Vec
    radius: float                  # m
    orbit: Vec | None = None       # planets: the high-orbit point (moves with the planet)
    name: str = ""                 # a proper name (the alpha world: Earth, Moon...)
    look: str = ""                 # planets: defaults.PLANET_KINDS entry ("": from the seed); stars: defaults.STARS
    mass: float = 0.0              # kg (0: no pull worth having: stations, fields, nebulae)
    lum: float = 0.0               # W radiated (stars)
    parent: int = -1
    dist: float = 0.0              # m from the parent
    p: Vec = (1.0, 0.0, 0.0)       # orbital plane (unit vectors)
    q: Vec = (0.0, 1.0, 0.0)
    phase: float = 0.0             # rad at the start
    rate: float = 0.0              # rad/s (0: a fixed offset, dist along p)
    frame: float = 0.0             # m: things this close move with it (sphere of influence)

    def wire(self) -> Body:
        name = self.name if len(self.name) <= BODY_NAME_MAX else ""
        return Body(int(self.kind), to_fix(self.pos[0] / LS), to_fix(self.pos[1] / LS),
                    to_fix(self.pos[2] / LS), max(1, int(round(self.radius / 1000.0))), name)

    @property
    def arrival(self) -> Vec:
        """Where the autopilot aims for this body (high orbit for planets)."""
        return self.orbit if self.orbit is not None else self.pos


@dataclass(frozen=True)
class Garrison:
    body: int                      # index of the body it guards
    pos: Vec                       # m
    count: int
    level: float = 1.0             # Vex strength here: hull x level (see Sim.spawn_vex)
    might: float = 1.0             # ... and the damage they do


@dataclass(frozen=True)
class SectorInfo:
    sx: int
    sy: int
    seed16: int
    bodies: tuple[SBody, ...]
    garrisons: tuple[Garrison, ...]
    env: str = ""                  # what kind of space it is ("": ordinary)

    def stations(self) -> list[tuple[int, SBody]]:
        """(index into ``bodies``, body) for each Waypoint station."""
        return [(i, b) for i, b in enumerate(self.bodies) if b.kind == BodyKind.STATION]

    def count(self, kind: int) -> int:
        return sum(1 for b in self.bodies if b.kind == kind)

    def wire_bodies(self, where: list[Vec] | None = None) -> list[Body]:
        """The bodies on the wire, at `where` (positions(t)) or the start."""
        if where is None:
            return [b.wire() for b in self.bodies]
        return [dataclasses.replace(b, pos=w).wire() for b, w in zip(self.bodies, where)]

    def positions(self, t: float) -> list[Vec]:
        """Where every body is t seconds after the start."""
        out: list[Vec] = []
        for b in self.bodies:
            if b.parent < 0:
                out.append(b.pos)
                continue
            o = out[b.parent]
            a = b.phase + b.rate * t
            c, sn, d = math.cos(a), math.sin(a), b.dist
            p, q = b.p, b.q
            out.append((o[0] + d * (p[0] * c + q[0] * sn), o[1] + d * (p[1] * c + q[1] * sn),
                        o[2] + d * (p[2] * c + q[2] * sn)))
        return out

    def arrival(self, i: int, where: list[Vec]) -> Vec:
        """Body i's arrival point (high orbit for planets) with the bodies at `where`."""
        b = self.bodies[i]
        w = where[i]
        if b.orbit is None:
            return w
        return (w[0] + b.orbit[0] - b.pos[0], w[1] + b.orbit[1] - b.pos[1],
                w[2] + b.orbit[2] - b.pos[2])

    @functools.cached_property
    def radii(self) -> tuple[float, ...]:
        return tuple(b.radius for b in self.bodies)

    @functools.cached_property
    def moving(self) -> tuple[bool, ...]:
        """Which bodies move (on a rail, or riding one that does)."""
        out: list[bool] = []
        for b in self.bodies:
            out.append(b.rate != 0.0 or (b.parent >= 0 and out[b.parent]))
        return tuple(out)

    @functools.cached_property
    def massive(self) -> tuple[int, ...]:
        """Indices of the bodies with a pull."""
        return tuple(i for i, b in enumerate(self.bodies) if b.mass > 0)

    @functools.cached_property
    def holes(self) -> tuple[int, ...]:
        """Indices of the black holes (their tides crush)."""
        return tuple(i for i, b in enumerate(self.bodies) if b.kind == BodyKind.BLACK_HOLE)

    @functools.cached_property
    def fields(self) -> tuple[int, ...]:
        """Indices of the asteroid fields."""
        return tuple(i for i, b in enumerate(self.bodies) if b.kind == BodyKind.ASTEROIDS)

    @functools.cached_property
    def hot(self) -> tuple[int, ...]:
        """Indices of the bodies that shine (stars)."""
        return tuple(i for i, b in enumerate(self.bodies) if b.lum > 0)

    @functools.cached_property
    def suns(self) -> tuple[int, ...]:
        """For each body, the star that lights it most (-1: there is none)."""
        stars = [(i, b) for i, b in enumerate(self.bodies) if b.kind == BodyKind.STAR]
        return tuple(max(stars, key=lambda s: s[1].lum / max(1.0, _dist(s[1].pos, b.pos)) ** 2)[0]
                     if stars else -1 for b in self.bodies)

    @functools.cached_property
    def wells(self) -> tuple[float, ...]:
        """Each body's warp cut-off radius: its gravity well, and never less
        than twice its own radius (a warp bubble never meets a surface)."""
        return tuple(max(PH.well_radius(b.mass), 2.0 * b.radius) if b.mass > 0 else 0.0
                     for b in self.bodies)

    def warp_edges(self, pull: float) -> tuple[float, ...]:
        """`wells` for a drive whose bubble holds in `pull` m/s^2 (physics.warp_pull)."""
        return tuple(max(PH.hold_radius(b.mass, pull), 2.0 * b.radius) if b.mass > 0 else 0.0
                     for b in self.bodies)

    @functools.cached_property
    def safe(self) -> tuple[float, ...]:
        """How far from each body a ship can idle: outside its well and (a
        star) its heat, HEAT_CLEAR x where its light starts to heat a ship."""
        return tuple(max(w, PH.hot_radius(b.lum) * HEAT_CLEAR) if b.lum > 0 else w
                     for w, b in zip(self.wells, self.bodies))

    @functools.cached_property
    def frames(self) -> tuple[int, ...]:
        """Indices of the moving bodies things ride with, smallest reach first."""
        idx = [i for i, b in enumerate(self.bodies) if b.frame > 0 and self.moving[i]]
        return tuple(sorted(idx, key=lambda i: self.bodies[i].frame))


def _dist(a: Vec, b: Vec) -> float:
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def _orbit_pos(orbit_ls: float, angle: float, tilt: float) -> Vec:
    r = orbit_ls * LS
    return (r * math.cos(angle), r * math.sin(angle), r * tilt)


def _high_orbit(rng: Rng, pos: Vec, radius: float) -> Vec:
    a = rng.unit() * math.tau
    e = (rng.unit() - 0.5) * 0.6
    d = HIGH_ORBIT * radius
    return (pos[0] + d * math.cos(a) * math.cos(e), pos[1] + d * math.sin(a) * math.cos(e),
            pos[2] + d * math.sin(e))


def _planet(rng: Rng, orbit_ls: float, angle: float, radius_km: int) -> SBody:
    pos = _orbit_pos(orbit_ls, angle, (rng.unit() - 0.5) * 0.04)
    r = radius_km * 1000.0
    return SBody(BodyKind.PLANET, pos, r, _high_orbit(rng, pos, r))


# ---- stars. An ordinary one is as hot as its size makes it, and that is its
# colour: up to so many K, this look (defaults.STARS).
STAR_TEMPS = ((3_700.0, "red"), (5_200.0, "orange"), (6_100.0, "yellow"), (7_500.0, "white"),
              (math.inf, "blue"))
STAR_NAMES = {"red": "Red dwarf", "orange": "Orange star", "yellow": "Yellow star", "white": "White star",
              "blue": "Blue star", "white dwarf": "White dwarf", "red giant": "Red giant",
              "blue giant": "Blue giant", "magnetar": "Magnetar", "pulsar": "Pulsar"}


@dataclass(frozen=True)
class OddStar:
    """One that is not what its size says."""
    percent: int                   # of the stars
    size: tuple[int, int]          # km
    temp: float                    # K
    mass: float                    # suns


ODD_STARS = {"white dwarf": OddStar(12, (6_000, 11_000), 14_000.0, 0.6),
             "red giant": OddStar(8, (10_000_000, 24_000_000), 3_500.0, 1.3),
             "blue giant": OddStar(6, (1_700_000, 2_700_000), 15_000.0, 6.0),
             # (never rolled for: generate_magnetar's. Its light is X-rays, mostly)
             "magnetar": OddStar(0, (11, 13), 1_300_000.0, 1.5),
             # (systems.py's)
             "pulsar": OddStar(0, (10, 13), 600_000.0, 1.4)}


def _odd_star(seed: int, sx: int, sy: int) -> SBody | None:
    """The odd star of a sector that has one (its own roll: the layout stays)."""
    rng = Rng(mix32(seed, sx, sy, 0x57E1))
    roll = rng.randint(1, 100)
    for look, odd in ODD_STARS.items():
        roll -= odd.percent
        if roll <= 0:
            return SBody(BodyKind.STAR, (0.0, 0.0, 0.0), rng.randint(*odd.size) * 1000.0, None,
                         STAR_NAMES[look], look)
    return None


def star_like(radius: float, look: str) -> SBody:
    """A star of that size (m) and look, with its light."""
    return _lit(SBody(BodyKind.STAR, (0.0, 0.0, 0.0), radius, look=look))


def _lit(b: SBody) -> SBody:
    """A star with its mass, its light, its look and (without its own) a name."""
    if (odd := ODD_STARS.get(b.look)) is not None:
        return dataclasses.replace(b, mass=PH.M_SUN * odd.mass, lum=PH.radiance(b.radius, odd.temp))
    m = PH.star_mass(b.radius)
    lum = PH.star_luminosity(m)
    temp = PH.star_temperature(b.radius, lum)
    look = next(k for top, k in STAR_TEMPS if temp <= top)
    return dataclasses.replace(b, mass=m, lum=lum, look=look, name=b.name or STAR_NAMES[look])


def block_station(seed: int, sx: int, sy: int) -> tuple[int, int]:
    """The sector of the 4x4 block around (sx, sy) that must have a station."""
    bx, by = sx // BLOCK * BLOCK, sy // BLOCK * BLOCK
    h = mix32(seed, bx, by, 0x57A)
    return bx + (h & 3), by + ((h >> 2) & 3)


def generate_sector(seed: int, sx: int, sy: int, dt: float = 0.0,
                    waypoint: bool | None = None, odd: bool = True) -> SectorInfo:
    """Sector (sx, sy) dt seconds after ALPHA_EPOCH. `waypoint`: whether it has
    one (None: as the 256 x 256 galaxy deals them out). `odd`: may its star be
    one of ODD_STARS?"""
    rng = Rng(mix32(seed, sx, sy, 0xE1))
    seed16 = mix32(seed, sx, sy, 0x5EED) & 0xFFFF
    home = (sx, sy) == HOME
    has_station = home or (sx, sy) == block_station(seed, sx, sy) or rng.chance(10)
    if waypoint is not None:
        has_station = waypoint
    bodies: list[SBody] = []

    if home or rng.chance(60):
        r_km = 700_000 if home else rng.randint(150_000, 1_500_000)
        star = None if home or not odd else _odd_star(seed, sx, sy)
        bodies.append(star or SBody(BodyKind.STAR, (0.0, 0.0, 0.0), r_km * 1000.0))

    planets: list[SBody] = []
    if home:
        a0 = rng.unit() * math.tau
        planets.append(_planet(rng, 200.0, a0, 6400))           # the station's world
        planets.append(_planet(rng, 320.0, a0 + 0.6, 9000))     # Vex garrison, ~190 ls away
        planets.append(_planet(rng, 900.0, rng.unit() * math.tau, 40000))
    else:
        for _ in range(rng.randint(0, 4)):
            for _ in range(12):
                p = _planet(rng, rng.randint(60, 4000), rng.unit() * math.tau,
                            rng.randint(2000, 60000))
                if all(_dist(p.pos, q.pos) > 30 * LS for q in planets):
                    planets.append(p)
                    break
        if has_station and not planets:
            planets.append(_planet(rng, rng.randint(150, 1500), rng.unit() * math.tau,
                                   rng.randint(3000, 12000)))
    bodies += planets

    station: SBody | None = None
    if has_station:
        host = planets[0]
        station = SBody(BodyKind.STATION, host.orbit, STATION_RADIUS)
        bodies.append(station)

    fields: list[SBody] = []
    if home:
        # a small field next to the station, a short hop away
        a = rng.unit() * math.tau
        c = station.pos
        fields.append(SBody(BodyKind.ASTEROIDS, (c[0] + 0.45 * LS * math.cos(a),
                                                 c[1] + 0.45 * LS * math.sin(a), c[2]),
                            90_000_000.0))
    for _ in range(rng.randint(0, 2)):
        pos = _orbit_pos(rng.randint(100, 5000), rng.unit() * math.tau,
                         (rng.unit() - 0.5) * 0.02)
        fields.append(SBody(BodyKind.ASTEROIDS, pos, rng.randint(60_000, 600_000) * 1000.0))
    bodies += fields

    if rng.chance(18):
        pos = (rng.randint(-20000, 20000) * LS, rng.randint(-20000, 20000) * LS,
               rng.randint(-2000, 2000) * LS)
        bodies.append(SBody(BodyKind.NEBULA, pos, rng.randint(90_000_000, 900_000_000) * 1000.0))
    assert len(bodies) <= MAX_BODIES

    # Vex garrisons: planets without a station and asteroid fields, away
    # from every station
    stations = [b.pos for b in bodies if b.kind == BodyKind.STATION]
    cands = []
    for i, b in enumerate(bodies):
        if b.kind not in (BodyKind.PLANET, BodyKind.ASTEROIDS):
            continue
        site = b.arrival
        if all(_dist(site, s) >= GARRISON_MIN_LS * LS for s in stations):
            cands.append((i, site))
    garrisons: list[Garrison] = []
    ring = ring_of(sx, sy)
    if home:
        idx = bodies.index(planets[1])
        garrisons.append(Garrison(idx, planets[1].orbit, 2))
    elif cands:
        for _ in range(rng.randint(0, min(3, 1 + ring // 3))):
            i, site = cands[rng.next() % len(cands)]
            if any(g.body == i for g in garrisons):
                continue
            garrisons.append(Garrison(i, site, 1 + rng.randint(0, min(2, ring // 4))))
    host = bodies.index(planets[0]) if station is not None else None
    near = bodies.index(fields[0]) if home else None
    # now and then the star is a black hole (its own roll: the layout stays)
    h = mix32(seed, sx, sy, 0xB1AC)
    hole = None
    if not home and h % 100 < BLACK_HOLE_PERCENT:
        m = PH.M_SUN * (BLACK_HOLE_MASS[0] + (h >> 8) % (BLACK_HOLE_MASS[1] - BLACK_HOLE_MASS[0] + 1))
        hole = SBody(BodyKind.BLACK_HOLE, (0.0, 0.0, 0.0), PH.schwarzschild(m), mass=m,
                     look=hole_look((h >> 16) % 4, 0))
    bodies = _animate(bodies, host, near, dt, hole)
    for k, g in enumerate(garrisons):
        at = bodies[g.body].arrival
        level, might = danger(sx, sy, at)
        garrisons[k] = dataclasses.replace(g, pos=at, level=level, might=might)
    return SectorInfo(sx, sy, seed16, tuple(bodies), tuple(garrisons))


def _sub(a: Vec, b: Vec) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _scale(a: Vec, k: float) -> Vec:
    return (a[0] * k, a[1] * k, a[2] * k)


def _len(a: Vec) -> float:
    return math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])


def _plane(rel: Vec) -> tuple[Vec, Vec]:
    """An orbital plane through the direction `rel`: (p along it, q the
    prograde direction, level with the sector's x-y plane)."""
    d = _len(rel) or 1.0
    p = _scale(rel, 1.0 / d)
    q = (-p[1], p[0], 0.0)
    n = _len(q)
    return p, (_scale(q, 1.0 / n) if n > 1e-9 else (0.0, 1.0, 0.0))


def _rail(b: SBody, pi: int, parent: SBody, dt: float) -> SBody:
    """b circling `parent` (index pi) from where it is now, advanced dt s."""
    rel = _sub(b.pos, parent.pos)
    d = _len(rel)
    p, q = _plane(rel)
    rate = PH.circular_rate(parent.mass, b.mass, d)
    frame = max(PH.soi(d, b.mass, parent.mass), b.radius * FRAME_RADII) if b.mass > 0 else (
        b.radius * 1.2 if b.kind == BodyKind.ASTEROIDS else 0.0)
    return dataclasses.replace(b, parent=pi, dist=d, p=p, q=q, phase=rate * dt, rate=rate,
                               frame=frame)


def _fixed(b: SBody, pi: int, parent: SBody) -> SBody:
    """b holding its offset from `parent` (index pi)."""
    rel = _sub(b.pos, parent.pos)
    p, q = _plane(rel)
    frame = b.radius * 1.2 if b.kind == BodyKind.ASTEROIDS else 0.0
    return dataclasses.replace(b, parent=pi, dist=_len(rel), p=p, q=q, phase=0.0, rate=0.0,
                               frame=frame)


def _settle(bodies: list[SBody]) -> list[SBody]:
    """Put each body where its elements say it is at the start (t = 0);
    its high-orbit point keeps its offset."""
    out: list[SBody] = []
    for b in bodies:
        if b.parent < 0:
            out.append(b)
            continue
        o = out[b.parent].pos
        c, sn, d = math.cos(b.phase), math.sin(b.phase), b.dist
        pos = (o[0] + d * (b.p[0] * c + b.q[0] * sn), o[1] + d * (b.p[1] * c + b.q[1] * sn),
               o[2] + d * (b.p[2] * c + b.q[2] * sn))
        orbit = None if b.orbit is None else _add(pos, _sub(b.orbit, b.pos))
        out.append(dataclasses.replace(b, pos=pos, orbit=orbit))
    return out


def _animate(bodies: list[SBody], host: int | None, near: int | None, dt: float,
             hole: SBody | None = None) -> list[SBody]:
    """A generated sector's bodies (as laid out at ALPHA_EPOCH) given
    masses and motion, dt seconds on: planets and fields circle the star
    (pushed out of its gravity well and its heat if they were in them), the
    station holds its place off its planet (at least where the pull drops
    to STATION_G_MAX), the field by the home station holds its place off
    the same planet. Without a star nothing circles. `hole`: the star is
    this black hole instead (its radius the event horizon)."""
    bodies = list(bodies)
    star = 0 if bodies and bodies[0].kind == BodyKind.STAR else None
    for i, b in enumerate(bodies):
        if b.kind == BodyKind.STAR and hole is not None:
            bodies[i] = dataclasses.replace(hole, pos=b.pos)
        elif b.kind == BodyKind.STAR:
            bodies[i] = _lit(b)
        elif b.kind == BodyKind.PLANET:
            bodies[i] = dataclasses.replace(b, mass=PH.planet_mass(b.radius))
    # offsets of what rides the station's planet, before anything moves
    riders = {}
    if host is not None:
        for i, b in enumerate(bodies):
            if b.kind == BodyKind.STATION or i == near:
                riders[i] = _sub(b.pos, bodies[host].pos)
    if star is not None:
        s = bodies[star]
        keep = max(PH.well_radius(s.mass), PH.hot_radius(s.lum),
                   (2.0 * PH.G * s.mass * 100.0 / PH.TIDAL_SAFE) ** (1 / 3)) * 1.15
        for i, b in enumerate(bodies):
            if b.kind not in (BodyKind.PLANET, BodyKind.ASTEROIDS) or i in riders:
                continue
            r = _len(b.pos)
            if 0 < r < keep:
                k = (keep + 0.2 * r) / r
                moved = _scale(b.pos, k)
                orbit = None if b.orbit is None else _add(moved, _sub(b.orbit, b.pos))
                bodies[i] = dataclasses.replace(b, pos=moved, orbit=orbit)
    if host is not None:
        hp = bodies[host]
        need = PH.hold_radius(hp.mass, PH.STATION_G_MAX)
        for i, off in riders.items():
            b = bodies[i]
            if b.kind == BodyKind.STATION and _len(off) < need:
                off = _scale(off, need / _len(off))
            bodies[i] = dataclasses.replace(b, pos=_add(hp.pos, off))
    out: list[SBody] = []
    for i, b in enumerate(bodies):
        if i in riders:
            out.append(_fixed(b, host, bodies[host]))
        elif star is not None and i != star and b.kind in (BodyKind.PLANET, BodyKind.ASTEROIDS):
            out.append(_rail(b, star, bodies[star], dt))
        else:
            out.append(b)
    return _settle(out)


# ---- the alpha world: one sector, the solar system ---------------------------
# The Sun at the sector's centre and its planets, the larger moons, Ceres and
# Pluto at their real sizes and mean distances (circular orbits in the
# ecliptic plane, tilted by each orbit's inclination), placed where they are
# on ALPHA_EPOCH from their mean longitudes (J2000 elements, Standish). x
# points to the vernal equinox, z to the ecliptic north pole. Neptune is ~15
# 000 ls out and Pluto ~19 700: the sector reaches 32 768.
#
# The Waypoint station is in Earth's high orbit (3 radii). The Vex hold the
# Moon and the two Earth-Moon Trojan points (L4/L5, where faint dust clouds
# are thought to gather) weakly, and grow stronger the further a world is
# from Earth (Garrison.level).
EARTH_R = 6_371e3
MOON_R = 1_737.4e3
MOON_DIST = 384_400e3
SUN_R = 696_000e3
AU = 149_597_870.7e3
L_CLOUD_R = 20_000e3               # the Trojan dust clouds' extent
WORLDS = ("galaxy", "alpha")
ALPHA_EPOCH_JD = 2461394.5         # 2026-12-20 00:00 UT (the alpha release)
_J2000 = 2451545.0

# name: (a AU, mean longitude at J2000 deg, deg per Julian century,
#        inclination deg, ascending node deg, radius km, look)
PLANETS = {
    "Mercury": (0.38709927, 252.25032350, 149472.67411175, 7.005, 48.33, 2_439.7, "barren"),
    "Venus":   (0.72333566, 181.97909950, 58517.81538729, 3.395, 76.68, 6_051.8, "venus"),
    "Earth":   (1.00000261, 100.46457166, 35999.37244981, 0.0, 0.0, 6_371.0, "terran"),
    "Mars":    (1.52371034, -4.55343205, 19140.30268499, 1.850, 49.56, 3_389.5, "desert"),
    "Ceres":   (2.7675, 153.0, 7820.0, 10.59, 80.31, 469.7, "barren"),
    "Jupiter": (5.20288700, 34.39644051, 3034.74612775, 1.304, 100.47, 69_911.0, "gas_warm"),
    "Saturn":  (9.53667594, 49.95424423, 1222.49362201, 2.486, 113.66, 58_232.0, "gas_pale"),
    "Uranus":  (19.18916464, 313.23810451, 428.48202785, 0.773, 74.02, 25_362.0, "gas_cool"),
    "Neptune": (30.06992276, -55.12002969, 218.45945325, 1.770, 131.78, 24_622.0, "gas_cool"),
    "Pluto":   (39.48211675, 238.92903833, 145.20780515, 17.14, 110.30, 1_188.3, "ice"),
}
# name: (host, distance km, radius km, look); the Moon's place is computed
MOONS = {
    "Moon":     ("Earth", 384_400, 1_737.4, "barren"),
    "Phobos":   ("Mars", 9_376, 11.1, "barren"),
    "Deimos":   ("Mars", 23_463, 6.2, "barren"),
    "Io":       ("Jupiter", 421_700, 1_821.6, "ember"),
    "Europa":   ("Jupiter", 671_034, 1_560.8, "ice"),
    "Ganymede": ("Jupiter", 1_070_412, 2_634.1, "barren"),
    "Callisto": ("Jupiter", 1_882_709, 2_410.3, "barren"),
    "Titan":    ("Saturn", 1_221_870, 2_574.7, "venus"),
    "Triton":   ("Neptune", 354_759, 1_353.4, "ice"),
}
# where the Vex are: body name -> (count, level). The level grows with the
# distance from Earth: 0.4 at the Moon (much weaker than the 1.0 baseline),
# 3.0 at Pluto.
VEX_POSTS = {
    "Moon": (2, 0.4), "L4 cloud": (2, 0.55), "L5 cloud": (2, 0.55),
    "Venus": (2, 1.0), "Mars": (3, 1.0), "Mercury": (3, 1.3), "Main belt": (3, 1.5),
    "Jupiter": (3, 1.8), "Saturn": (3, 2.1), "Uranus": (3, 2.4), "Neptune": (3, 2.7),
    "Pluto": (3, 3.0),
}


# kg: the planets, the larger moons, Ceres and Pluto
MASSES = {
    "Sun": PH.M_SUN, "Mercury": 3.301e23, "Venus": 4.867e24, "Earth": 5.972e24,
    "Mars": 6.417e23, "Ceres": 9.39e20, "Jupiter": 1.898e27, "Saturn": 5.683e26,
    "Uranus": 8.681e25, "Neptune": 1.024e26, "Pluto": 1.303e22, "Moon": 7.342e22,
    "Phobos": 1.066e16, "Deimos": 1.476e15, "Io": 8.932e22, "Europa": 4.800e22,
    "Ganymede": 1.482e23, "Callisto": 1.076e23, "Titan": 1.345e23, "Triton": 2.14e22,
}
RETROGRADE = {"Triton"}
MOON_INC = math.radians(5.145)     # the Moon's orbit to the ecliptic
JD_UNIX = 2440587.5                # Julian day of the unix epoch
ALPHA_EPOCH_UNIX = (ALPHA_EPOCH_JD - JD_UNIX) * 86400.0


def _heliocentric_plane(inc: float, node: float) -> tuple[Vec, Vec]:
    """(p, q) of an orbit with inclination `inc` and ascending node `node`
    (radians): p toward the node, q 90 degrees on along the orbit."""
    return ((math.cos(node), math.sin(node), 0.0),
            (-math.sin(node) * math.cos(inc), math.cos(node) * math.cos(inc), math.sin(inc)))


def _heliocentric(a_au: float, l0: float, rate: float, inc: float, node: float,
                  jd: float = ALPHA_EPOCH_JD) -> Vec:
    t = (jd - _J2000) / 36525.0
    lon = math.radians((l0 + rate * t) % 360.0)
    i, om = math.radians(inc), math.radians(node)
    u = lon - om                                    # argument of latitude (circular orbit)
    r = a_au * AU
    x = r * (math.cos(om) * math.cos(u) - math.sin(om) * math.sin(u) * math.cos(i))
    y = r * (math.sin(om) * math.cos(u) + math.cos(om) * math.sin(u) * math.cos(i))
    return (x, y, r * math.sin(u) * math.sin(i))


def _add(a: Vec, b: Vec) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def generate_alpha(start: float = ALPHA_EPOCH_UNIX) -> SectorInfo:
    """The solar system as it is at `start` (unix time)."""
    sx, sy = HOME
    jd = start / 86400.0 + JD_UNIX
    zero = (0.0, 0.0, 0.0)
    sun = SBody(BodyKind.STAR, zero, SUN_R, None, "Sun", "yellow", mass=PH.M_SUN, lum=PH.L_SUN)
    bodies: list[SBody] = [sun]
    where: dict[str, int] = {}

    def add(b: SBody) -> SBody:
        where[b.name] = len(bodies)
        bodies.append(b)
        return b

    def ring(name: str, kind: int, radius: float, parent: str, dist: float, p: Vec, q: Vec,
             phase: float, look: str = "", high: Vec | None = None) -> SBody:
        """A body circling `parent`; `high`: its high-orbit point's offset.
        Positions are filled in by _settle (pos is the origin, so the
        orbit field holds the offset until then)."""
        pi = where.get(parent, 0)
        m = MASSES.get(name, 0.0)
        mp = bodies[pi].mass
        rate = PH.circular_rate(mp, m, dist) * (-1.0 if name in RETROGRADE else 1.0)
        frame = max(PH.soi(dist, m, mp), radius * FRAME_RADII) if m > 0 else radius * 1.2
        return add(SBody(kind, zero, radius, high, name, look, mass=m, parent=pi, dist=dist,
                         p=p, q=q, phase=phase, rate=rate, frame=frame))

    def sun_dir(pos: Vec, d: float) -> Vec:
        """d metres from a body at heliocentric `pos` toward the Sun."""
        return _scale(pos, -d / (_len(pos) or 1.0))

    for name, (a, l0, rate, inc, node, r_km, look) in PLANETS.items():
        i, om = math.radians(inc), math.radians(node)
        p, q = _heliocentric_plane(i, om)
        t = (jd - _J2000) / 36525.0
        u = math.radians((l0 + rate * t) % 360.0) - om
        pos = _heliocentric(a, l0, rate, inc, node, jd)
        r = r_km * 1000.0
        # high orbit on the day side (the Sun behind a ship arriving there)
        planet = ring(name, BodyKind.PLANET, r, "Sun", a * AU, p, q, u, look,
                      sun_dir(pos, HIGH_ORBIT * r))
        if name == "Earth":
            # Waypoint holds its place in Earth's high orbit
            off = planet.orbit
            add(SBody(BodyKind.STATION, zero, STATION_RADIUS, None, "Waypoint",
                      parent=where["Earth"], dist=_len(off), p=_scale(off, 1.0 / _len(off)),
                      q=_plane(off)[1]))
            # the Moon where it is (mean longitude), and the Trojan points
            # 60 degrees ahead of and behind it
            d = jd - _J2000
            a_m = math.radians((218.316 + 13.176396 * d) % 360.0)
            mp, mq = (1.0, 0.0, 0.0), (0.0, math.cos(MOON_INC), math.sin(MOON_INC))
            moon_at = _add(pos, _add(_scale(mp, MOON_DIST * math.cos(a_m)),
                                     _scale(mq, MOON_DIST * math.sin(a_m))))
            ring("Moon", BodyKind.PLANET, MOON_R, "Earth", MOON_DIST, mp, mq, a_m, "barren",
                 _scale(_sub(pos, moon_at), HIGH_ORBIT * MOON_R / MOON_DIST))
            for tag, da in (("L4 cloud", math.pi / 3), ("L5 cloud", -math.pi / 3)):
                b = ring(tag, BodyKind.ASTEROIDS, L_CLOUD_R, "Earth", MOON_DIST, mp, mq, a_m + da)
                bodies[-1] = dataclasses.replace(b, rate=bodies[where["Moon"]].rate)
        if name == "Ceres":
            # the main belt's densest stretch, around Ceres, a little further out
            b = ring("Main belt", BodyKind.ASTEROIDS, 3_000_000e3, "Sun", a * AU + 0.02 * AU,
                     p, q, u)
            bodies[-1] = dataclasses.replace(b, rate=bodies[where["Ceres"]].rate)
    dt = start - ALPHA_EPOCH_UNIX
    for name, (host, d_km, r_km, look) in MOONS.items():
        if name == "Moon":
            continue
        ang = (mix32(0x3005, sum(map(ord, name))) & 0xFFFF) / 65536.0 * math.tau
        d = d_km * 1000.0
        r = r_km * 1000.0
        b = ring(name, BodyKind.PLANET, r, host, d, (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), ang, look,
                 None)
        if d > HIGH_ORBIT * r * 2:      # high orbit on the planet's side
            high = (-HIGH_ORBIT * r * math.cos(ang), -HIGH_ORBIT * r * math.sin(ang), 0.0)
            b = dataclasses.replace(b, orbit=high)
        bodies[-1] = dataclasses.replace(b, phase=ang + b.rate * dt)
    assert len(bodies) <= MAX_BODIES, len(bodies)
    bodies = _settle(bodies)
    garrisons = tuple(Garrison(where[n], bodies[where[n]].arrival, c, lvl)
                      for n, (c, lvl) in VEX_POSTS.items())
    return SectorInfo(sx, sy, mix32(0xA1FA, sx, sy) & 0xFFFF, tuple(bodies), garrisons)


# ---- the sectors round the solar system (they open ring by ring: growth.py)


def ring_cells(ring: int) -> list[tuple[int, int]]:
    """The 8 x `ring` sectors of a ring, in order round it."""
    x, y = HOME[0] - ring, HOME[1] - ring
    out = []
    for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1)):
        for _ in range(2 * ring):
            out.append((x, y))
            x, y = x + dx, y + dy
    return out


@functools.lru_cache(maxsize=64)
def ring_plan(seed: int, ring: int, magnetar: bool = True, singular: bool = True,
              supernova: bool = False) -> dict[tuple[int, int], str]:
    """What each sector of a ring is: WAYPOINT in one of every four in a row
    (so there is always one near), VOID in one, nothing in
    EMPTY_PERCENT of the rest (EMPTY, or CLOUD: a gas cloud and no more), and "" (whatever is generated) in the others.
    The last ring that grows has the RELIC too, and with `magnetar` one of the
    others is a MAGNETAR, with `singular` one more SINGULAR, and with `supernova`
    a SUPERNOVA_PERCENT chance of one UNSTABLE late-stage star (their own rolls: the rest stays).
    FINAL_RING has no Waypoint and no void: BASES sectors SHIFTED, one in each stretch of it."""
    rng, cells = Rng(mix32(seed, ring, 0x9147)), ring_cells(ring)
    if ring == FINAL_RING:
        n = len(cells) // BASES
        plan = {cells[i * n + rng.randint(0, n - 1)]: SHIFTED for i in range(BASES)}
        for c in cells:
            if c not in plan:
                plan[c] = "" if not rng.chance(EMPTY_PERCENT) else CLOUD if rng.chance(CLOUD_PERCENT) else EMPTY
        return plan
    plan = {cells[i + rng.randint(0, 3)]: WAYPOINT for i in range(0, len(cells), 4)}
    rest = [c for c in cells if c not in plan]
    plan[rest.pop(rng.randint(0, len(rest) - 1))] = VOID
    for c in rest:
        plan[c] = "" if not rng.chance(EMPTY_PERCENT) else CLOUD if rng.chance(CLOUD_PERCENT) else EMPTY
    if ring == MAX_RINGS:
        plan[rest[Rng(mix32(seed, 0x4E11C)).next() % len(rest)]] = RELIC
    if magnetar:
        free = [c for c in rest if plan[c] != RELIC]
        plan[free[Rng(mix32(seed, ring, 0x3A67)).next() % len(free)]] = MAGNETAR
    if singular:
        free = [c for c in rest if plan[c] not in (RELIC, MAGNETAR)]
        plan[free[Rng(mix32(seed, ring, 0x51A6)).next() % len(free)]] = SINGULAR
    if supernova:
        srng = Rng(mix32(seed, ring, 0x50FA))
        if srng.chance(SUPERNOVA_PERCENT):
            free = [c for c in rest if plan[c] not in (RELIC, MAGNETAR, SINGULAR)]
            if free:
                plan[free[srng.next() % len(free)]] = UNSTABLE
    return plan


def unstable_sector(seed: int, ring: int) -> tuple[int, int] | None:
    """The late-stage star sector of this ring, if rolled, else None."""
    return next((c for c, kind in ring_plan(seed, ring, supernova=True).items() if kind == UNSTABLE), None)


def unstable_spec(seed: int, sx: int, sy: int) -> tuple[str, str, str, str]:
    """(progenitor_kind, star_look, star_name, outcome) for an UNSTABLE sector."""
    rng = Rng(mix32(seed, sx, sy, 0x50F1))
    roll = rng.randint(1, 100)
    if roll <= 50:
        outcome = "pulsar" if rng.chance(60) else "magnetar"
        return "red_supergiant", "red giant", "Red supergiant", outcome
    if roll <= 80:
        return "blue_supergiant", "blue giant", "Blue supergiant", "black_hole"
    outcome = "type_ia" if rng.chance(50) else "classical_nova"
    return "nova_binary", "white dwarf", "Nova binary", outcome


def relic_sector(seed: int) -> tuple[int, int]:
    """The Relic's sector, in a ring MAX_RINGS with this seed."""
    return next(c for c, kind in ring_plan(seed, MAX_RINGS).items() if kind == RELIC)


def magnetar_sector(seed: int, ring: int) -> tuple[int, int]:
    """The sector of this ring with the magnetar."""
    return next(c for c, kind in ring_plan(seed, ring).items() if kind == MAGNETAR)


def singular_sector(seed: int, ring: int) -> tuple[int, int]:
    """The sector of this ring round a black hole."""
    return next(c for c, kind in ring_plan(seed, ring).items() if kind == SINGULAR)


def base_sectors(seed: int) -> list[tuple[int, int]]:
    """The Time-shifters' sectors, in a FINAL_RING with this seed."""
    return [c for c, kind in ring_plan(seed, FINAL_RING).items() if kind == SHIFTED]


def void_sector(seed: int, ring: int) -> tuple[int, int]:
    """The sector of this ring that is void space."""
    return next(c for c, kind in ring_plan(seed, ring).items() if kind == VOID)


def generate_outer(seed: int, sx: int, sy: int, dt: float = 0.0, odd: bool = True,
                   magnetar: bool = True, singular: bool = True, systems: bool = True,
                   supernova: bool = False) -> SectorInfo:
    """A sector beyond the solar system, of a ring with this seed: as
    ring_plan has it. `odd`: generate_sector; `magnetar`, `singular`, `supernova`: ring_plan. `systems`:
    star systems as nature has them (systems.py), else generate_sector's, without its Vex."""
    kind = ring_plan(seed, ring_of(sx, sy), magnetar, singular, supernova)[(sx, sy)]
    if kind == VOID:
        return generate_void(seed, sx, sy)
    if kind == RELIC:
        return generate_relic(seed, sx, sy, dt)
    if kind == UNSTABLE:
        return generate_unstable(seed, sx, sy, dt)
    if kind in (MAGNETAR, SINGULAR) and systems:
        from .systems import generate_core
        return generate_core(seed, sx, sy, dt, kind)
    if kind == MAGNETAR:
        return generate_magnetar(seed, sx, sy, dt)
    if kind == SINGULAR:
        return generate_singular(seed, sx, sy, dt)
    if kind in (EMPTY, CLOUD):
        return SectorInfo(sx, sy, mix32(seed, sx, sy, 0x5EED) & 0xFFFF,
                          (_cloud(Rng(mix32(seed, sx, sy, 0xC10D))),) if kind == CLOUD else (), ())
    if systems and kind != SHIFTED:
        from .systems import generate_system
        return generate_system(seed, sx, sy, dt, kind == WAYPOINT)
    return dataclasses.replace(generate_sector(seed, sx, sy, dt, kind == WAYPOINT, odd), garrisons=(),
                               env=SHIFTED if kind == SHIFTED else "")


def _cloud(rng: Rng) -> SBody:
    return SBody(BodyKind.NEBULA, (rng.randint(-15000, 15000) * LS, rng.randint(-15000, 15000) * LS,
                                   rng.randint(-1000, 1000) * LS),
                 rng.randint(90_000_000, 600_000_000) * 1000.0)


def generate_void(seed: int, sx: int, sy: int) -> SectorInfo:
    """Void space: no star, no Waypoint; a few dead worlds adrift, a rock
    field and a dark cloud."""
    rng = Rng(mix32(seed, sx, sy, 0x701E))
    bodies: list[SBody] = []
    for _ in range(12):
        p = dataclasses.replace(_planet(rng, rng.randint(300, 6000), rng.unit() * math.tau,
                                        rng.randint(1500, 20000)), look="barren")
        if all(_dist(p.pos, q.pos) > 100 * LS for q in bodies):
            bodies.append(p)
        if len(bodies) == 3:
            break
    bodies.append(SBody(BodyKind.ASTEROIDS, _orbit_pos(rng.randint(500, 5000),
                                                      rng.unit() * math.tau, 0.0),
                        rng.randint(100_000, 600_000) * 1000.0))
    bodies.append(SBody(BodyKind.NEBULA, (rng.randint(-9000, 9000) * LS, rng.randint(-9000, 9000) * LS,
                                          rng.randint(-1000, 1000) * LS),
                        rng.randint(300_000_000, 900_000_000) * 1000.0))
    return SectorInfo(sx, sy, mix32(seed, sx, sy, 0x5EED) & 0xFFFF,
                      tuple(_animate(bodies, None, None, 0.0)), (), VOID)


def generate_relic(seed: int, sx: int, sy: int, dt: float = 0.0) -> SectorInfo:
    """A small old star, dead worlds round it and among them the Relic: a
    machine as big as a moon, and the wrecks of those who came before."""
    rng = Rng(mix32(seed, sx, sy, 0x4E11C))
    a = rng.unit() * math.tau
    bodies = [SBody(BodyKind.STAR, (0.0, 0.0, 0.0), rng.randint(150_000, 300_000) * 1000.0),
              dataclasses.replace(_planet(rng, 900.0, a, 1100), name="Relic", look="relic")]
    for k, ls in ((1, rng.randint(300, 500)), (2, rng.randint(1800, 3500))):
        bodies.append(dataclasses.replace(_planet(rng, ls, a + 2.0 * k, rng.randint(2000, 9000)),
                                          look="barren"))
    bodies.append(SBody(BodyKind.ASTEROIDS, _orbit_pos(950.0, a + 0.08, 0.0), 200_000e3, name="Wreckage"))
    return SectorInfo(sx, sy, mix32(seed, sx, sy, 0x5EED) & 0xFFFF,
                      tuple(_animate(bodies, None, None, dt)), (), RELIC)


def generate_magnetar(seed: int, sx: int, sy: int, dt: float = 0.0) -> SectorInfo:
    """What a supernova left: a magnetar a few km across, burnt worlds round it
    (they keep its flares off), rubble, and the cloud it threw off."""
    rng = Rng(mix32(seed, sx, sy, 0x3A67))
    a = rng.unit() * math.tau
    bodies = [SBody(BodyKind.STAR, (0.0, 0.0, 0.0), rng.randint(*ODD_STARS["magnetar"].size) * 1000.0,
                    name="Magnetar", look="magnetar")]
    for k, (lo, hi) in enumerate(((120, 220), (350, 700), (1200, 2600))):
        bodies.append(dataclasses.replace(_planet(rng, rng.randint(lo, hi), a + 2.2 * k + rng.unit(),
                                                  rng.randint(2500, 14000)), look="barren"))
    bodies.append(SBody(BodyKind.ASTEROIDS, _orbit_pos(rng.randint(800, 1100), a + 1.1, 0.0),
                        rng.randint(100_000, 400_000) * 1000.0))
    far = rng.randint(6000, 9000)
    bodies.append(SBody(BodyKind.NEBULA, _orbit_pos(far, a + 4.0, 0.0), rng.randint(300_000_000, 800_000_000) * 1000.0))
    return SectorInfo(sx, sy, mix32(seed, sx, sy, 0x5EED) & 0xFFFF,
                      tuple(_animate(bodies, None, None, dt)), (), MAGNETAR)


def hole_look(gas: int, heat: int) -> str:
    """SBody.look of a black hole (defaults.hole_kind): how much matter falls
    into it (0: none, it is all but invisible .. 3), and how hot that is (0..2)."""
    return f"hole {gas}{heat if gas else 0}"


def singularity(rng: Rng) -> tuple[SBody, int]:
    """A SINGULAR sector's hole, and how much gas it has to feed on (0..3)."""
    roll, suns = rng.randint(1, 100), SINGULAR_MASS[-1][1]
    for percent, span in SINGULAR_MASS:
        roll -= percent
        if roll <= 0:
            suns = span
            break
    m = PH.M_SUN * rng.randint(*suns)
    gas = rng.randint(0, 3)
    heat = rng.randint(0, 2) if gas else 0
    return feeding(SBody(BodyKind.BLACK_HOLE, (0.0, 0.0, 0.0), PH.schwarzschild(m), None, "Singularity", mass=m),
                   gas, heat), gas


def feeding(hole: SBody, gas: int, heat: int) -> SBody:
    """The hole with that much falling in, and its light."""
    lum = 4.0 * math.pi * (RADIATION[heat] * PH.well_radius(hole.mass)) ** 2 * PH.HEAT_SAFE_FLUX
    return dataclasses.replace(hole, look=hole_look(gas, heat), lum=lum)


def generate_unstable(seed: int, sx: int, sy: int, dt: float = 0.0) -> SectorInfo:
    """A dying late-stage star (supergiant or nova binary) shedding gas, with
    outer worlds waiting for the blast."""
    rng = Rng(mix32(seed, sx, sy, 0x50FA))
    _, look, name, _ = unstable_spec(seed, sx, sy)
    odd = ODD_STARS[look]
    r = rng.randint(*odd.size) * 1000.0
    star = _lit(SBody(BodyKind.STAR, (0.0, 0.0, 0.0), r, None, name, look))
    min_ls = max(400.0, PH.hot_radius(star.lum) * HEAT_CLEAR / LS + 150.0)
    a = rng.unit() * math.tau
    bodies: list[SBody] = [star]
    cur = min_ls
    for k in range(rng.randint(2, 4)):
        cur += rng.randint(250, 900)
        p_look = "ember" if k == 0 else ("barren" if k == 1 else "desert")
        bodies.append(dataclasses.replace(_planet(rng, cur, a + 2.1 * k + rng.unit(),
                                                  rng.randint(2500, 14000)), look=p_look))
    bodies.append(SBody(BodyKind.ASTEROIDS, _orbit_pos(cur + rng.randint(400, 900), a + 1.2, 0.0),
                        rng.randint(120_000, 420_000) * 1000.0))
    bodies.append(SBody(BodyKind.NEBULA, _orbit_pos(cur + rng.randint(2500, 5000), a + 3.5, 0.0),
                        rng.randint(350_000_000, 850_000_000) * 1000.0, name="Stellar shell"))
    return SectorInfo(sx, sy, mix32(seed, sx, sy, 0x5EED) & 0xFFFF,
                      tuple(_animate(bodies, None, None, dt)), (), UNSTABLE)


def generate_remnant(seed: int, sx: int, sy: int, outcome: str, dt: float = 0.0) -> SectorInfo:
    """Post-supernova sector replacing an UNSTABLE star: pulsar, magnetar,
    feeding black hole, or starless Type Ia nebula remnant."""
    rng = Rng(mix32(seed, sx, sy, 0x50F9))
    a = rng.unit() * math.tau
    if outcome == "black_hole":
        m = PH.M_SUN * rng.randint(10, 35)
        hole = feeding(SBody(BodyKind.BLACK_HOLE, (0.0, 0.0, 0.0), PH.schwarzschild(m),
                             None, "Singularity", mass=m), 3, 2)
        bodies: list[SBody] = [SBody(BodyKind.STAR, (0.0, 0.0, 0.0), hole.radius)]
        for k, (lo, hi) in enumerate(((400, 800), (1200, 2200), (3000, 5000))):
            bodies.append(dataclasses.replace(_planet(rng, rng.randint(lo, hi), a + 2.2 * k,
                                                      rng.randint(2500, 12000)), look="barren"))
        bodies.append(SBody(BodyKind.ASTEROIDS, _orbit_pos(rng.randint(900, 1500), a + 1.0, 0.0),
                            rng.randint(150_000, 450_000) * 1000.0, name="Supernova debris"))
        bodies.append(SBody(BodyKind.NEBULA, (0.0, 0.0, 0.0),
                            rng.randint(500_000_000, 950_000_000) * 1000.0, name="Supernova remnant"))
        return SectorInfo(sx, sy, mix32(seed, sx, sy, 0x5EED) & 0xFFFF,
                          tuple(_animate(bodies, None, None, dt, hole)), (), SINGULAR)
    if outcome in ("pulsar", "magnetar"):
        look = outcome
        star = SBody(BodyKind.STAR, (0.0, 0.0, 0.0), rng.randint(*ODD_STARS[look].size) * 1000.0,
                     name=STAR_NAMES[look], look=look)
        bodies = [star]
        for k, (lo, hi) in enumerate(((250, 500), (800, 1500), (2200, 4000))):
            bodies.append(dataclasses.replace(_planet(rng, rng.randint(lo, hi), a + 2.1 * k,
                                                      rng.randint(2500, 12000)),
                                              look="ember" if k == 0 else "barren"))
        bodies.append(SBody(BodyKind.ASTEROIDS, _orbit_pos(rng.randint(600, 1100), a + 1.1, 0.0),
                            rng.randint(150_000, 450_000) * 1000.0, name="Supernova debris"))
        bodies.append(SBody(BodyKind.NEBULA, (0.0, 0.0, 0.0),
                            rng.randint(500_000_000, 950_000_000) * 1000.0, name="Supernova remnant"))
        return SectorInfo(sx, sy, mix32(seed, sx, sy, 0x5EED) & 0xFFFF,
                          tuple(_animate(bodies, None, None, dt)), (),
                          MAGNETAR if outcome == "magnetar" else "")
    # Type Ia: no central star left — expanding remnant nebula and shattered rubble
    bodies = [
        SBody(BodyKind.NEBULA, (0.0, 0.0, 0.0),
              rng.randint(600_000_000, 1_100_000_000) * 1000.0, name="Type Ia remnant"),
        SBody(BodyKind.ASTEROIDS, _orbit_pos(rng.randint(400, 900), a, 0.0),
              rng.randint(200_000, 500_000) * 1000.0, name="Supernova debris"),
    ]
    for k, (lo, hi) in enumerate(((1200, 2200), (3000, 5200))):
        bodies.append(dataclasses.replace(_planet(rng, rng.randint(lo, hi), a + 2.4 * (k + 1),
                                                  rng.randint(2000, 10000)), look="barren"))
    return SectorInfo(sx, sy, mix32(seed, sx, sy, 0x5EED) & 0xFFFF,
                      tuple(_animate(bodies, None, None, 0.0)), (), "")


def generate_singular(seed: int, sx: int, sy: int, dt: float = 0.0) -> SectorInfo:
    """A black hole of any size, up to a supermassive one, in whatever lies
    round it: bare, or feeding on a cloud, its disc dull or hot enough for its
    radiation to reach half way out of its gravity well, or nearly all the
    way. A few worlds it has not had yet (they keep its bursts off)."""
    rng = Rng(mix32(seed, sx, sy, 0x51A6))
    hole, gas = singularity(rng)
    a = rng.unit() * math.tau
    bodies = [SBody(BodyKind.STAR, (0.0, 0.0, 0.0), hole.radius)]       # (_animate puts the hole there)
    for k, (lo, hi) in enumerate(((150, 300), (500, 900), (1400, 2600))):
        bodies.append(dataclasses.replace(_planet(rng, rng.randint(lo, hi), a + 2.2 * k + rng.unit(),
                                                  rng.randint(2500, 14000)), look="barren"))
    bodies.append(SBody(BodyKind.ASTEROIDS, _orbit_pos(rng.randint(900, 1200), a + 1.1, 0.0),
                        rng.randint(100_000, 400_000) * 1000.0))
    for k in range(gas):                                  # what it feeds on
        bodies.append(SBody(BodyKind.NEBULA, _orbit_pos(rng.randint(5000, 9000), a + 4.0 + 2.1 * k, 0.0),
                            rng.randint(200_000_000, 600_000_000) * 1000.0))
    return SectorInfo(sx, sy, mix32(seed, sx, sy, 0x5EED) & 0xFFFF,
                      tuple(_animate(bodies, None, None, dt, hole)), (), SINGULAR)


def base_place(seed: int, info: SectorInfo) -> Vec:
    """Where the Time-shifters' base in a sector is: at rest, off every body's path."""
    rng = Rng(mix32(seed, info.sx, info.sy, 0xBA5E))
    a = rng.unit() * math.tau
    return _orbit_pos(rng.randint(6000, 9000), a, 0.0)


def _stray(rng: Rng, pos: Vec) -> SBody:
    """A body that belongs to no star, at rest: a world thrown out of its
    system, a comet (no tail: nothing warms it), an asteroid, a black hole."""
    roll, name = rng.randint(1, sum(n for _, n in STRAY_KINDS)), ""
    for name, n in STRAY_KINDS:
        roll -= n
        if roll <= 0:
            break
    if name == "Black hole":
        m = PH.M_SUN * rng.randint(*STRAY_HOLE_MASS)
        return SBody(BodyKind.BLACK_HOLE, pos, PH.schwarzschild(m), name=name, look=hole_look(0, 0), mass=m)
    lo, hi, look = {"Rogue planet": (2000, 30000, ""), "Comet": (3, 30, "ice"),
                    "Asteroid": (20, 300, "barren")}[name]
    r = rng.randint(lo, hi) * 1000.0
    return SBody(BodyKind.PLANET, pos, r, _high_orbit(rng, pos, r), name, look,
                 mass=PH.planet_mass(r))


def _toward(frm: Vec, to: Vec, d: float) -> Vec:
    """The point d metres from `frm` toward `to`."""
    v = (to[0] - frm[0], to[1] - frm[1], to[2] - frm[2])
    n = math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2) or 1.0
    return (frm[0] + v[0] / n * d, frm[1] + v[1] / n * d, frm[2] + v[2] / n * d)


# over the middle of the map, clear of the Sun's fire: neither pull nor heat yet
WHITE_HOLE = SBody(BodyKind.STAR, (0.0, 0.0, 300.0 * LS), 60_000e3, name="White hole", look="white dwarf")


class Galaxy:
    """world "galaxy": 256 x 256 generated sectors; "alpha": the one HOME
    sector, the solar system, and `rings` of sectors around it."""

    def __init__(self, seed: int, world: str = "galaxy",
                 start: float = ALPHA_EPOCH_UNIX, rings: int = 0,
                 seeds: tuple[int, ...] = (), final: int | None = None, hole: bool = False,
                 odd_from: int = 1, magnetar_from: int = 1, singular_from: int = 1,
                 systems_from: int = 1, supernova_from: int = 1,
                 opened_at: tuple[float, ...] = ()) -> None:
        """`start`: the unix time the server starts (where the bodies are
        then); by default the alpha release. `seeds`: each ring's own
        (growth.py), `seed` for those without. `final`: FINAL_RING is open
        too (open_final), with this seed. `hole`: a white hole is forming at the
        centre (endgame.py). `odd_from`: the first ring with ODD_STARS (growth.py),
        `magnetar_from`: ... with a MAGNETAR, `singular_from`: ... a SINGULAR one,
        `systems_from`: ... with the star systems of systems.py,
        `supernova_from`: ... with UNSTABLE late-stage stars (supernova.py)."""
        if world not in WORLDS:
            raise ValueError(f"unknown world {world!r}")
        self.seed = seed & MASK32
        self.world = world
        self.rings = max(0, min(MAX_RINGS, rings))      # (the alpha world's)
        self.seeds, self.odd_from, self.magnetar_from = tuple(seeds), odd_from, magnetar_from
        self.singular_from, self.systems_from = singular_from, systems_from
        self.supernova_from = supernova_from
        self.opened_at = tuple(float(x) for x in opened_at)
        self.final: int | None = None
        self.start, self.hole = float(start), hole
        self.sectors: dict[tuple[int, int], SectorInfo] = {}
        self.overrides: dict[tuple[int, int], SectorInfo] = {}
        self.shattered: dict[tuple[int, int], set[int]] = {}
        if final is not None:
            self.open_final(final)

    def ring_opened_at(self, ring: int) -> float | None:
        """Unix timestamp when `ring` opened, or None if not recorded."""
        return self.opened_at[ring - 1] if 1 <= ring <= len(self.opened_at) else None

    def replace_sector(self, sx: int, sy: int, info: SectorInfo) -> None:
        """Replace a sector's live SectorInfo (e.g. post-supernova remnant)."""
        key = (sx, sy)
        self.overrides[key] = info
        self.sectors[key] = info

    def _apply_shattered(self, key: tuple[int, int], info: SectorInfo) -> SectorInfo:
        dead = self.shattered.get(key)
        if not dead:
            return info
        bodies = list(info.bodies)
        changed = False
        for i in dead:
            if 0 <= i < len(bodies) and bodies[i].kind == BodyKind.PLANET:
                b = bodies[i]
                r = min(max(b.radius * 3.0, 50_000e3), 250_000e3)
                name = f"Shattered {b.name}"[:BODY_NAME_MAX]
                bodies[i] = dataclasses.replace(b, kind=BodyKind.ASTEROIDS, radius=r,
                                                orbit=None, name=name, look="", mass=0.0, lum=0.0)
                changed = True
        return dataclasses.replace(info, bodies=tuple(bodies)) if changed else info

    def shatter_body(self, sx: int, sy: int, body_idx: int) -> bool:
        """Shatter a planet into an asteroid rubble field (fragment impact)."""
        key = (sx, sy)
        info = self.sector(sx, sy)
        if not (0 <= body_idx < len(info.bodies)) or info.bodies[body_idx].kind != BodyKind.PLANET:
            return False
        self.shattered.setdefault(key, set()).add(body_idx)
        self.sectors[key] = self._apply_shattered(key, info)
        if key in self.overrides:
            self.overrides[key] = self._apply_shattered(key, self.overrides[key])
        return True

    def open_final(self, seed: int) -> bool:
        """FINAL_RING opens, also under a running game: no sector that was
        there before changes. Only a map of MAX_RINGS has it."""
        if not self.single or self.rings < MAX_RINGS or self.final is not None:
            return False
        self.final, self.rings = seed & MASK32, FINAL_RING
        return True

    @property
    def single(self) -> bool:
        return self.world == "alpha"

    def valid(self, sx: int, sy: int) -> bool:
        if self.single:
            return ring_of(sx, sy) <= self.rings
        return 0 <= sx < GALAXY_SIZE and 0 <= sy < GALAXY_SIZE

    def ring_seed(self, sx: int, sy: int) -> int:
        ring = ring_of(sx, sy)
        if ring == FINAL_RING and self.final is not None:
            return self.final
        return self.seeds[ring - 1] if ring <= len(self.seeds) else self.seed

    def sector(self, sx: int, sy: int) -> SectorInfo:
        key = (sx, sy)
        info = self.sectors.get(key)
        if info is None:
            if not self.valid(sx, sy):
                raise KeyError(key)
            if key in self.overrides:
                info = self._apply_shattered(key, self.overrides[key])
                self.sectors[key] = info
                return info
            ring = ring_of(sx, sy)
            info = self.sectors[key] = (
                generate_alpha(self.start) if self.single and key == HOME
                else generate_outer(self.ring_seed(sx, sy), sx, sy, self.start - ALPHA_EPOCH_UNIX,
                                    ring >= self.odd_from,
                                    ring >= self.magnetar_from,
                                    ring >= self.singular_from,
                                    ring >= self.systems_from,
                                    ring >= max(self.supernova_from, self.odd_from)) if self.single
                else generate_sector(self.seed, sx, sy, self.start - ALPHA_EPOCH_UNIX))
            if self.hole and self.single and key == HOME and len(info.bodies) < MAX_BODIES:
                info = self.sectors[key] = dataclasses.replace(info, bodies=(*info.bodies, WHITE_HOLE))
            if self.single and (extra := self._strays(sx, sy)):
                info = self.sectors[key] = dataclasses.replace(info, bodies=info.bodies + extra)
            if key in self.shattered:
                info = self.sectors[key] = self._apply_shattered(key, info)
        return info

    def _strays(self, sx: int, sy: int) -> tuple[SBody, ...]:
        """The bodies adrift in the space between this sector and its
        neighbours, on this side of the border. Each border has its own
        roll, the same from either side."""
        out = []
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            if not self.valid(sx + dx, sy + dy):
                continue                       # (the edge of the map: nothing beyond it yet)
            if FINAL_RING in (ring_of(sx, sy), ring_of(sx + dx, sy + dy)):
                continue                       # (nor by one that opens in mid-game: open_final)
            low = min((sx, sy), (sx + dx, sy + dy))
            rng = Rng(mix32(self.seed, *low, abs(dx), 0x57AF))
            if not rng.chance(STRAY_PERCENT) or rng.chance(50) != ((sx, sy) == low):
                continue
            along = rng.randint(-STRAY_ALONG, STRAY_ALONG) * LS
            edge = SECTOR_HALF - rng.randint(*STRAY_OFF) * LS
            pos = (dx * edge + abs(dy) * along, dy * edge + abs(dx) * along,
                   rng.randint(-100, 100) * LS)
            out.append(_stray(rng, pos))
        return tuple(out[:MAX_BODIES - len(self.sectors[(sx, sy)].bodies)])

    def nearest_station(self, sx: int, sy: int) -> tuple[SectorInfo, int, SBody]:
        """Nearest sector with a station (Euclidean in sectors, ties by sy, sx).
        Every 4x4 block has one, so the search never goes far."""
        best = None
        for r in range(0, 2 * BLOCK + 1):
            for y in range(sy - r, sy + r + 1):
                for x in range(sx - r, sx + r + 1):
                    if max(abs(x - sx), abs(y - sy)) != r or not self.valid(x, y):
                        continue
                    info = self.sector(x, y)
                    if info.stations():
                        key = (math.hypot(x - sx, y - sy), y, x)
                        if best is None or key < best[0]:
                            best = (key, info)
            if best is not None and best[0][0] <= r:
                break
        assert best is not None
        info = best[1]
        idx, body = info.stations()[0]
        return info, idx, body
