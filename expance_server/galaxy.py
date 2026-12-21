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

from .protocol import GALAXY_SIZE, MAX_BODIES, Body, BodyKind, to_fix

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

    def wire(self) -> Body:
        return Body(int(self.kind), to_fix(self.pos[0] / LS), to_fix(self.pos[1] / LS),
                    to_fix(self.pos[2] / LS), max(1, int(round(self.radius / 1000.0))))

    @property
    def arrival(self) -> Vec:
        """Where the autopilot aims for this body (high orbit for planets)."""
        return self.orbit if self.orbit is not None else self.pos


@dataclass(frozen=True)
class Garrison:
    body: int                      # index of the body it guards
    pos: Vec                       # m
    count: int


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


# ---- the alpha world: one sector, Earth at its centre ----------------------
# Real sizes and distances. The Waypoint station is in Earth's high orbit (3
# radii); the Vex hold the Moon and the two Earth-Moon Trojan points (L4/L5,
# where faint dust clouds are thought to gather), all ~384 000 km away.
EARTH_R = 6_371e3
MOON_R = 1_737.4e3
MOON_DIST = 384_400e3
SUN_R = 696_000e3
AU = 149_597_870.7e3
L_CLOUD_R = 20_000e3               # the Trojan dust clouds' extent
WORLDS = ("galaxy", "alpha")


def generate_alpha() -> SectorInfo:
    sx, sy = HOME
    earth = SBody(BodyKind.PLANET, (0.0, 0.0, 0.0), EARTH_R,
                  (-HIGH_ORBIT * EARTH_R * 0.8, -HIGH_ORBIT * EARTH_R * 0.6, 0.0), "Earth")
    # the Sun off to one side (1 AU), lighting Earth's day side for the camera
    sun = SBody(BodyKind.STAR, (-AU * 0.6, AU * 0.8, AU * 0.02), SUN_R, None, "Sun")
    a = math.radians(35.0)
    moon_pos = (MOON_DIST * math.cos(a), MOON_DIST * math.sin(a), MOON_DIST * 0.05)
    moon = SBody(BodyKind.PLANET, moon_pos, MOON_R, _toward(moon_pos, (0.0, 0.0, 0.0),
                                                             HIGH_ORBIT * MOON_R), "Moon")
    l4 = (MOON_DIST * math.cos(a + math.pi / 3), MOON_DIST * math.sin(a + math.pi / 3), 0.0)
    l5 = (MOON_DIST * math.cos(a - math.pi / 3), MOON_DIST * math.sin(a - math.pi / 3), 0.0)
    cloud4 = SBody(BodyKind.ASTEROIDS, l4, L_CLOUD_R, None, "L4 cloud")
    cloud5 = SBody(BodyKind.ASTEROIDS, l5, L_CLOUD_R, None, "L5 cloud")
    station = SBody(BodyKind.STATION, earth.orbit, STATION_RADIUS, None, "Waypoint")
    bodies = (sun, earth, station, moon, cloud4, cloud5)
    garrisons = (Garrison(bodies.index(moon), moon.orbit, 3),
                 Garrison(bodies.index(cloud4), l4, 2),
                 Garrison(bodies.index(cloud5), l5, 2))
    return SectorInfo(sx, sy, mix32(0xA1FA, sx, sy) & 0xFFFF, bodies, garrisons)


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
