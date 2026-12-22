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
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .protocol import BODY_NAME_MAX, GALAXY_SIZE, MAX_BODIES, Body, BodyKind, to_fix

MASK32 = 0xFFFFFFFF
LS = 299_792_458.0                 # metres per light-second (the chart unit)
SECTOR_HALF_LS = 32768             # +- along x and y; also the z limit
SECTOR_LS = 2 * SECTOR_HALF_LS
SECTOR_HALF = SECTOR_HALF_LS * LS  # metres
SECTOR_M = SECTOR_LS * LS
HOME = (GALAXY_SIZE // 2, GALAXY_SIZE // 2)   # starting sector, has a station
BLOCK = 4                          # every 4x4 block of sectors has >= 1 station
STATION_RADIUS = 1000.0            # m
HIGH_ORBIT = 3.0                   # station / garrison distance, planet radii
GARRISON_MIN_LS = 100.0            # garrisons keep this far from stations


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
    """A static body (simulation view): metres from the sector centre."""
    kind: int
    pos: Vec
    radius: float                  # m
    orbit: Vec | None = None       # planets: the high-orbit point
    name: str = ""                 # a proper name (the alpha world: Earth, Moon...)
    look: str = ""                 # planets: defaults.PLANET_KINDS entry ("": from the seed)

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


@dataclass(frozen=True)
class SectorInfo:
    sx: int
    sy: int
    seed16: int
    bodies: tuple[SBody, ...]
    garrisons: tuple[Garrison, ...]

    def stations(self) -> list[tuple[int, SBody]]:
        """(index into ``bodies``, body) for each Waypoint station."""
        return [(i, b) for i, b in enumerate(self.bodies) if b.kind == BodyKind.STATION]

    def count(self, kind: int) -> int:
        return sum(1 for b in self.bodies if b.kind == kind)

    def wire_bodies(self) -> list[Body]:
        return [b.wire() for b in self.bodies]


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


def block_station(seed: int, sx: int, sy: int) -> tuple[int, int]:
    """The sector of the 4x4 block around (sx, sy) that must have a station."""
    bx, by = sx // BLOCK * BLOCK, sy // BLOCK * BLOCK
    h = mix32(seed, bx, by, 0x57A)
    return bx + (h & 3), by + ((h >> 2) & 3)


def generate_sector(seed: int, sx: int, sy: int) -> SectorInfo:
    rng = Rng(mix32(seed, sx, sy, 0xE1))
    seed16 = mix32(seed, sx, sy, 0x5EED) & 0xFFFF
    home = (sx, sy) == HOME
    has_station = home or (sx, sy) == block_station(seed, sx, sy) or rng.chance(10)
    bodies: list[SBody] = []

    if home or rng.chance(60):
        r_km = 700_000 if home else rng.randint(150_000, 1_500_000)
        bodies.append(SBody(BodyKind.STAR, (0.0, 0.0, 0.0), r_km * 1000.0))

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
    ring = max(abs(sx - HOME[0]), abs(sy - HOME[1]))
    if home:
        idx = bodies.index(planets[1])
        garrisons.append(Garrison(idx, planets[1].orbit, 2))
    elif cands:
        for _ in range(rng.randint(0, min(3, 1 + ring // 3))):
            i, site = cands[rng.next() % len(cands)]
            if any(g.body == i for g in garrisons):
                continue
            garrisons.append(Garrison(i, site, 1 + rng.randint(0, min(2, ring // 4))))
    return SectorInfo(sx, sy, seed16, tuple(bodies), tuple(garrisons))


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


def _heliocentric(a_au: float, l0: float, rate: float, inc: float, node: float) -> Vec:
    t = (ALPHA_EPOCH_JD - _J2000) / 36525.0
    lon = math.radians((l0 + rate * t) % 360.0)
    i, om = math.radians(inc), math.radians(node)
    u = lon - om                                    # argument of latitude (circular orbit)
    r = a_au * AU
    x = r * (math.cos(om) * math.cos(u) - math.sin(om) * math.sin(u) * math.cos(i))
    y = r * (math.sin(om) * math.cos(u) + math.cos(om) * math.sin(u) * math.cos(i))
    return (x, y, r * math.sin(u) * math.sin(i))


def _add(a: Vec, b: Vec) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def generate_alpha() -> SectorInfo:
    sx, sy = HOME
    sun = SBody(BodyKind.STAR, (0.0, 0.0, 0.0), SUN_R, None, "Sun")
    bodies: list[SBody] = [sun]
    where: dict[str, int] = {}

    def add(b: SBody) -> SBody:
        where[b.name] = len(bodies)
        bodies.append(b)
        return b

    origin = (0.0, 0.0, 0.0)
    for name, (a, l0, rate, inc, node, r_km, look) in PLANETS.items():
        pos = _heliocentric(a, l0, rate, inc, node)
        r = r_km * 1000.0
        # high orbit on the day side (the Sun behind a ship arriving there)
        planet = add(SBody(BodyKind.PLANET, pos, r, _toward(pos, origin, HIGH_ORBIT * r),
                           name, look))
        if name == "Earth":
            earth = planet
            add(SBody(BodyKind.STATION, earth.orbit, STATION_RADIUS, None, "Waypoint"))
            # the Moon where it is on the epoch (mean longitude), and the
            # Trojan points 60 degrees ahead of and behind it
            d = ALPHA_EPOCH_JD - _J2000
            a_m = math.radians((218.316 + 13.176396 * d) % 360.0)
            moon_pos = _add(pos, (MOON_DIST * math.cos(a_m), MOON_DIST * math.sin(a_m),
                                  MOON_DIST * 0.05))
            add(SBody(BodyKind.PLANET, moon_pos, MOON_R, _toward(moon_pos, pos, HIGH_ORBIT * MOON_R),
                      "Moon", "barren"))
            for tag, da in (("L4 cloud", math.pi / 3), ("L5 cloud", -math.pi / 3)):
                lp = _add(pos, (MOON_DIST * math.cos(a_m + da), MOON_DIST * math.sin(a_m + da), 0.0))
                add(SBody(BodyKind.ASTEROIDS, lp, L_CLOUD_R, None, tag))
        if name == "Ceres":
            # the main belt's densest stretch, around Ceres
            off = _toward(pos, origin, -0.02 * AU)
            add(SBody(BodyKind.ASTEROIDS, off, 3_000_000e3, None, "Main belt"))
    for name, (host, d_km, r_km, look) in MOONS.items():
        if name == "Moon":
            continue
        h = bodies[where[host]]
        ang = (mix32(0x3005, sum(map(ord, name))) & 0xFFFF) / 65536.0 * math.tau
        d = d_km * 1000.0
        pos = _add(h.pos, (d * math.cos(ang), d * math.sin(ang), 0.0))
        r = r_km * 1000.0
        add(SBody(BodyKind.PLANET, pos, r, _toward(pos, h.pos, HIGH_ORBIT * r) if d > HIGH_ORBIT * r * 2
                  else None, name, look))
    assert len(bodies) <= MAX_BODIES, len(bodies)
    garrisons = tuple(Garrison(where[n], bodies[where[n]].arrival, c, lvl)
                      for n, (c, lvl) in VEX_POSTS.items())
    return SectorInfo(sx, sy, mix32(0xA1FA, sx, sy) & 0xFFFF, tuple(bodies), garrisons)


def _toward(frm: Vec, to: Vec, d: float) -> Vec:
    """The point d metres from `frm` toward `to`."""
    v = (to[0] - frm[0], to[1] - frm[1], to[2] - frm[2])
    n = math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2) or 1.0
    return (frm[0] + v[0] / n * d, frm[1] + v[1] / n * d, frm[2] + v[2] / n * d)


class Galaxy:
    """world "galaxy": 256 x 256 generated sectors; "alpha": the one HOME
    sector with Earth at its centre (a small world for testing combat)."""

    def __init__(self, seed: int, world: str = "galaxy") -> None:
        if world not in WORLDS:
            raise ValueError(f"unknown world {world!r}")
        self.seed = seed & MASK32
        self.world = world
        self.sectors: dict[tuple[int, int], SectorInfo] = {}

    @property
    def single(self) -> bool:
        return self.world == "alpha"

    def valid(self, sx: int, sy: int) -> bool:
        if self.single:
            return (sx, sy) == HOME
        return 0 <= sx < GALAXY_SIZE and 0 <= sy < GALAXY_SIZE

    def sector(self, sx: int, sy: int) -> SectorInfo:
        key = (sx, sy)
        info = self.sectors.get(key)
        if info is None:
            if not self.valid(sx, sy):
                raise KeyError(key)
            info = self.sectors[key] = (generate_alpha() if self.single
                                        else generate_sector(self.seed, sx, sy))
        return info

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
