"""Star systems beyond Home, as nature deals them out (galaxy.generate_outer,
in the rings from Galaxy.systems_from on).

First the core: a star, now and then a black hole, or nothing at all (a planet
with no sun). A star's kind comes from a census of those near the Sun (Kind.census):
seven in ten are red dwarfs, a giant is a rarity. What is round it follows from
the kind (KINDS): how many planets, how often one of them is a gas giant, how
often the star has company.

Planets: rock close in, gas giants only from the snow line out (where ice
lasted while they formed), ice beyond. How much light a world gets decides what
it looks like. Heavy planets keep moons, small ones close to their star do not.

Two stars: either close together, with the planets round both, or far apart,
each with its own. In between no orbit lasts (NEAR_BOTH, NEAR_ONE).

The sectors round a magnetar and round a black hole (generate_core) are made the
same way, from what such a thing leaves standing: burnt worlds and the cloud of the
supernova; a star that a black hole feeds on; a swarm of stars round a
heavy one. There is always a planet to hide behind.

What bends to the game: nothing circles inside a star's gravity well or where
its light burns a ship (`_keep`), so the closest orbits there are in nature are
missing; the heaviest star holds still at the sector's centre and the others go
round it; the stars of a cluster do not move; and there are more asteroid belts
than anyone could see from Earth, because people live off them.
"""
from __future__ import annotations

import dataclasses
import math

from . import physics as PH
from .galaxy import (BLACK_HOLE_MASS, FINAL_RING, FRAME_RADII, GARRISON_MIN_LS, LS, MAGNETAR, ODD_STARS,
                     STAR_NAMES, STATION_RADIUS, SUPERMASSIVE, Garrison, Rng, SBody, SectorInfo, _fixed,
                     _high_orbit, _len, _lit, _orbit_pos, _rail, _scale, _settle, _sub, danger, feeding, hole_look, mix32, ring_of,
                     singularity)
from .protocol import MAX_BODIES, BodyKind

HOLE_PERCENT, PULSAR_PERCENT, ROGUE_PERCENT = 1, 1, 12     # of the sectors with something in them: such a core
CLUSTER_PERCENT = 2                     # of the stars: in a young cluster
TRIPLE_PERCENT = 20                     # of the stars with company: two others
CLOSE_PERCENT = 30                      # ... and of the pairs: close, the planets round both
NEAR_BOTH = 3.5                         # planets round a pair: this many times their distance out, at least
NEAR_ONE = 0.25                         # planets round one of them: this much of it, at most, and
NEAR_HILL = 0.35                        # ... of how far out it can hold anything at all
SNOW_LS = 2.7 * PH.AU / LS              # the snow line of a star like the Sun
FAR_LS = 20_000.0                       # the furthest a planet circles
EDGE_LS = 29_500.0                      # ... round a supermassive black hole: its well fills most of the sector
SWARM = 1.1 * PH.M_SUN                  # the heaviest star in the swarm round a black hole
BELT_PERCENT, ICE_BELT_PERCENT = 45, 18
NEBULA_PERCENT = 10                     # an ordinary star's; Kind.gas has the others'
HOT_GIANT_PERCENT = 1                   # of the stars with planets: a gas giant right at the star
POST_PERCENT = (40, 12)                 # of the systems: a Vex post, and a second
SPARE = 6                               # bodies left free for strays (galaxy._strays) and stations


@dataclasses.dataclass(frozen=True)
class Kind:
    """What a kind of star brings with it."""
    census: int                         # of 1,000 stars
    size: tuple[int, int]               # km
    planets: tuple[int, ...]            # percent with 0, 1, 2 ... planets
    giant: int                          # percent with a gas giant like Jupiter
    neptune: int                        # percent with a smaller one
    company: int                        # percent with another star
    gas: int = NEBULA_PERCENT           # percent with a nebula


#: the census: stars within some 30 light-years, and the giants from further
#: afield. Small stars have small planets; hot ones are young, and blow away the
#: gas planets are made of; a red giant has swallowed the near ones, and a white
#: dwarf is what is left after that.
KINDS = {
    "red": Kind(720, (100_000, 325_000), (22, 30, 24, 13, 7, 2, 1, 1), 3, 14, 26, 6),
    "orange": Kind(125, (340_000, 575_000), (18, 27, 25, 16, 8, 3, 2, 1), 8, 20, 38),
    "yellow": Kind(65, (590_000, 755_000), (18, 25, 24, 17, 9, 3, 2, 2), 14, 22, 46),
    "white": Kind(20, (770_000, 1_070_000), (28, 29, 22, 13, 6, 2), 18, 18, 55, 20),
    "blue": Kind(8, (1_090_000, 1_800_000), (50, 28, 15, 7), 16, 10, 68, 50),
    "white dwarf": Kind(57, ODD_STARS["white dwarf"].size, (60, 27, 10, 3), 12, 12, 26, 14),
    "red giant": Kind(4, ODD_STARS["red giant"].size, (45, 35, 15, 5), 25, 15, 40, 30),
    "blue giant": Kind(1, ODD_STARS["blue giant"].size, (88, 12), 0, 0, 75, 75),
    # (not in the census: they are cores of their own)
    "pulsar": Kind(0, ODD_STARS["pulsar"].size, (70, 12, 12, 6), 0, 0, 30, 35),
    "magnetar": Kind(0, ODD_STARS["magnetar"].size, (0, 50, 35, 15), 0, 0, 12, 100),
}
DEAD = ("pulsar", "magnetar")           # a supernova burnt what is left round them
HOLE_PLANETS = (0, 50, 35, 15)          # percent with 0, 1, 2 ... round a black hole of its own sector
SWELLED = ("white dwarf", "red giant")  # ... and here a red giant took all that was near
AGED = (*SWELLED, *DEAD)                # their planets formed round another star, so to speak

# light, in units of what the Earth gets: down to so much, a rocky world looks like one of these
SKIES = ((6.0, (("barren", 60), ("ember", 40))),
         (1.6, (("venus", 40), ("desert", 30), ("barren", 30))),
         (0.3, (("terran", 35), ("desert", 33), ("verdant", 10), ("venus", 10), ("barren", 12))),
         (0.0, (("barren", 46), ("ice", 44), ("desert", 10))))
AIR_R = 4_000e3                         # m: a smaller world keeps no seas

_NAME = (("Ta", "Ke", "Or", "Ve", "Al", "Ny", "Ka", "Lo", "Mi", "Ra", "Su", "Zo", "Be", "Da", "El", "Io", "Ju",
          "La", "Mo", "Ne", "Os", "Qua", "Ry", "Sha", "Tho", "Ul", "Va", "Wy", "Xe", "Ya"),
         ("r", "l", "n", "v", "d", "s", "th", "m", "z", "k", "rv", "ld"),
         ("os", "a", "is", "ix", "un", "ea", "or", "ar", "us", "en", "ia", "o"))
NAME_MAX = 6
CHART_MAX = 10                          # the calculator's chart cuts a name here: "Tarvos 12a" fits
_TAKEN = ("Venus", "Saturn", "Uranus", "Moon")
# two stars of a kind in one system
_SHORT = {"red": "R. dwarf", "white dwarf": "W. dwarf", "red giant": "R. giant", "blue giant": "B. giant",
          "orange": "Orange", "yellow": "Yellow", "white": "White", "blue": "Blue"}


def _pick(rng: Rng, odds) -> object:
    """One of ((what, weight), ...)."""
    odds = tuple(odds)
    roll = rng.randint(1, sum(w for _, w in odds))
    for what, w in odds:
        roll -= w
        if roll <= 0:
            return what
    raise AssertionError


def _between(rng: Rng, lo: float, hi: float) -> float:
    """Anywhere from lo to hi, as orbits are spread: evenly in ratio."""
    return lo * (hi / lo) ** rng.unit() if hi > lo else lo


def system_name(rng: Rng) -> str:
    while True:
        name = "".join(part[rng.randint(0, len(part) - 1)] for part in _NAME)
        if len(name) <= NAME_MAX and name not in _TAKEN:
            return name


def _star(rng: Rng, look: str) -> SBody:
    lo, hi = KINDS[look].size
    r = lo + (hi - lo) * rng.unit() ** 1.5                 # (the small ones are the many)
    return _lit(SBody(BodyKind.STAR, (0.0, 0.0, 0.0), r * 1000.0, None,
                      STAR_NAMES[look], look if look in ODD_STARS else ""))


def _census(rng: Rng, most: float = math.inf) -> SBody:
    """A star as they come, no heavier than `most` (kg)."""
    for _ in range(40):
        s = _star(rng, _pick(rng, ((k, v.census) for k, v in KINDS.items())))
        if s.mass <= most:
            return s
    return _lit(SBody(BodyKind.STAR, (0.0, 0.0, 0.0), KINDS["red"].size[0] * 1000.0))


def _keep(b: SBody) -> float:
    """ls: nothing circles closer (its well, its heat, its tides)."""
    return 1.15 / LS * max(PH.well_radius(b.mass), PH.hot_radius(b.lum),
                           (2.0 * PH.G * b.mass * 100.0 / PH.TIDAL_SAFE) ** (1 / 3))


def _hill(a: float, m: float, about: float) -> float:
    """How far out a body holds on to what circles it."""
    return a * (m / (3.0 * about)) ** (1 / 3)


def _reach(d: float, m: float, about: float) -> float:
    """How far from a star (`m`) planets last, with `about` d ls away."""
    return min(NEAR_ONE * d, NEAR_HILL * _hill(d, m, about))


@dataclasses.dataclass
class _Sun:
    """What planets circle: a star, or a close pair as one."""
    at: int                             # index of the body they go round
    mass: float
    lum: float
    look: str
    near: float                         # ls: orbits from here
    far: float                          # ... to here


class _System:
    """One being laid out: every body where it is at ALPHA_EPOCH."""

    def __init__(self, rng: Rng, dt: float) -> None:
        self.rng, self.dt, self.name = rng, dt, system_name(rng)
        self.bodies: list[SBody] = []
        self.worlds: list[tuple[int, _Sun, float]] = []    # planets: (index, their sun, ls from it)
        self.belts: list[tuple[int, _Sun, float]] = []

    def room(self) -> int:
        return MAX_BODIES - SPARE - len(self.bodies)

    def circle(self, b: SBody, at: int, mass: float, ls: float, tilt: float = 0.03) -> int:
        """b on an orbit of body `at` (with whatever else is inside it: `mass`)."""
        rng, about = self.rng, self.bodies[at]
        rel = _orbit_pos(ls, rng.unit() * math.tau, (rng.unit() - 0.5) * tilt)
        pos = (about.pos[0] + rel[0], about.pos[1] + rel[1], about.pos[2] + rel[2])
        b = dataclasses.replace(b, pos=pos)
        if b.kind == BodyKind.PLANET:
            b = dataclasses.replace(b, orbit=_high_orbit(rng, pos, b.radius))
        b = _rail(b, at, dataclasses.replace(about, mass=mass), self.dt)
        if b.kind == BodyKind.STAR:                        # (its reach ends where the other one's begins)
            b = dataclasses.replace(b, frame=min(b.frame, 0.35 * b.dist))
        self.bodies.append(b)
        return len(self.bodies) - 1

    # ---- the stars
    def company(self, star: SBody, percent: int = 40) -> list[_Sun]:
        """The core, alone or with others; what planets can go round. (`percent`: a black hole's
        chance of it.)"""
        rng = self.rng
        self.bodies.append(star)
        hole = star.kind == BodyKind.BLACK_HOLE
        look = star.look if not hole else "hole"
        alone = _Sun(0, star.mass, star.lum, look, _keep(star), FAR_LS)
        if not rng.chance(percent if hole else KINDS[star.look].company):
            return [alone]
        second = _census(rng, star.mass)
        a, b = _keep(star), _keep(second)
        third = _census(rng, second.mass) if rng.chance(TRIPLE_PERCENT) else None
        if hole or third is not None or rng.chance(CLOSE_PERCENT):
            d = 1.25 * (a + b) * _between(rng, 1.0, 2.0)
            self.circle(second, 0, star.mass, d, 0.01)
            both = _Sun(0, star.mass + second.mass, star.lum + second.lum, look,
                        max(NEAR_BOTH * d, d + 1.2 * b), FAR_LS)
            if third is None:
                return [both]
            out = min(18_000.0, max(6.0 * d, 5.0 * _keep(third), rng.randint(7000, 16000)))
            i = self.circle(third, 0, both.mass, out, 0.2)
            return [dataclasses.replace(both, far=NEAR_ONE * out),
                    _Sun(i, third.mass, third.lum, third.look, _keep(third), _reach(out, third.mass, both.mass))]
        d = min(18_000.0, max(4.6 * max(a, b), _between(rng, 4000.0, 16000.0)))
        i = self.circle(second, 0, star.mass, d, 0.2)
        return [dataclasses.replace(alone, far=NEAR_ONE * d),
                _Sun(i, second.mass, second.lum, second.look, b, _reach(d, second.mass, star.mass))]

    def cluster(self) -> list[_Sun]:
        """A handful of young stars, not yet gone their own ways."""
        rng = self.rng
        n = rng.randint(4, 6)
        stars = [_census(rng) for _ in range(n)]
        if rng.chance(50):                                 # the hot ones do not live to leave
            stars[0] = _star(rng, _pick(rng, (("white", 5), ("blue", 5), ("blue giant", 1))))
        stars = [s if s.look not in AGED else _star(rng, "red") for s in stars]
        stars.sort(key=lambda s: -s.mass)
        for s in stars:
            for _ in range(40 if self.bodies else 1):
                pos = _orbit_pos(_between(rng, 3000.0, 17000.0), rng.unit() * math.tau,
                                 (rng.unit() - 0.5) * 0.3) if self.bodies else (0.0, 0.0, 0.0)
                if all(_len(_sub(pos, x.pos)) > 2.0 * LS * (_keep(s) + _keep(x)) + 1500 * LS for x in self.bodies):
                    self.bodies.append(dataclasses.replace(s, pos=pos))
                    break
        return [_Sun(i, s.mass, s.lum, s.look, _keep(s), max(1.6 * _keep(s), 700.0))
                for i, s in enumerate(self.bodies)]

    def swarm(self, hole: SBody) -> list[_Sun]:
        """Stars round a black hole too heavy to be one star's end."""
        rng = self.rng
        self.bodies.append(hole)
        huge = hole.mass >= SUPERMASSIVE * PH.M_SUN
        near = 1.03 * PH.well_radius(hole.mass) / LS if huge else _keep(hole)
        a, last = near * (1.1 if huge else 2.2), EDGE_LS if huge else FAR_LS
        out = [_Sun(0, hole.mass, hole.lum, "hole", near, near * (1.07 if huge else 1.6))]
        for _ in range(rng.randint(2, 5)):
            star = _census(rng, SWARM)
            hill = max(_hill(a, star.mass, hole.mass), _keep(star))
            a += rng.unit() * 3 * hill
            if a > last:
                break
            i = self.circle(star, 0, hole.mass, a, 0.1)
            out.append(_Sun(i, star.mass, star.lum, star.look, _keep(star), _reach(a, star.mass, hole.mass)))
            a = (a + 5 * hill) * (1.0 if huge else _between(rng, 1.0, 1.3))
        return out

    # ---- the planets
    def planets(self, sun: _Sun, n: int) -> None:
        """`n` planets for a star (fewer if they do not fit)."""
        rng, kind = self.rng, KINDS.get(sun.look)
        aged = sun.look in AGED or kind is None
        snow = SNOW_LS * math.sqrt(1.0 if aged else sun.lum / PH.L_SUN)
        near = max(sun.near, 700.0) if sun.look in SWELLED and sun.far > 700.0 else sun.near
        if n <= 0 or near * 1.05 > sun.far:
            return
        wants: list[tuple[float, float]] = []              # (ls, radius m)
        giant, neptune = (kind.giant, kind.neptune) if kind else (10, 0)
        # (KINDS counts them by star, planets or none)
        some = 100 - kind.planets[0] if kind else 100
        ice = max(near * 1.1, snow)
        if rng.chance(HOT_GIANT_PERCENT) and not aged:     # it formed far out, and came in
            wants.append((near * 1.02, rng.randint(55_000, 85_000) * 1000.0))
        elif rng.chance(min(90, giant * 100 // some)) and ice < sun.far:
            wants.append((_between(rng, ice, min(sun.far, ice * 4)), rng.randint(45_000, 78_000) * 1000.0))
            if n > 1 and rng.chance(30):
                wants.append((_between(rng, ice, min(sun.far, ice * 7)), rng.randint(40_000, 70_000) * 1000.0))
        if len(wants) < n and rng.chance(min(90, neptune * 100 // some)) and ice < sun.far:
            wants.append((_between(rng, ice, min(sun.far, ice * 10)), rng.randint(17_000, 27_000) * 1000.0))
        a = near * _between(rng, 1.05, max(1.05, min(3.0, sun.far / near)))
        big = 9_000 if sun.look == "red" else 11_500
        while len(wants) < n:
            wants.append((a, _between(rng, 2_000.0, big) * 1000.0))
            a *= 1.35 + 0.95 * rng.unit()
        last, before = 0.0, 0.0
        for a, r in sorted(wants):
            m = PH.planet_mass(r)
            a = max(a, near * 1.02)
            # (closer than this they would throw each other out)
            while last and a - last < max(12.0, 5.0 * _hill((a + last) / 2, m + before, sun.mass)):
                a *= 1.06
            if a > sun.far or self.room() <= 0:
                return
            light = sun.lum / PH.L_SUN * (PH.AU / LS / a) ** 2
            i = self.circle(SBody(BodyKind.PLANET, (0.0, 0.0, 0.0), r, look=self.look(r, light, sun.look), mass=m),
                            sun.at, sun.mass, a)
            self.worlds.append((i, sun, a))
            last, before = a, m

    def look(self, r: float, light: float, sun: str = "") -> str:
        rng = self.rng
        if r > 40_000e3:
            return _pick(rng, (("gas_warm", 45), ("gas_pale", 35), ("gas", 20)))
        if r > PH.GAS_GIANT_R:
            return "gas_cool"
        if sun in DEAD:
            return "barren"
        look = _pick(rng, next(odds for least, odds in SKIES if light >= least))
        return "desert" if look in ("terran", "verdant") and (
            r < AIR_R or sun in AGED or sun == "hole") else look

    def moons(self) -> None:
        """Planets keep what their star's pull leaves them."""
        rng = self.rng
        for i, sun, a in list(self.worlds):
            p = self.bodies[i]
            gas, large = p.radius > PH.GAS_GIANT_R, p.radius > 40_000e3
            if gas:
                n = rng.randint(6, 8) if large and rng.chance(6) else rng.randint(1, 4) if large else rng.randint(0, 2)
            else:
                n = int(rng.chance(14)) + int(rng.chance(3))
            reach = 0.35 * _hill(a * LS, p.mass, sun.mass)
            d, letter = p.radius * (7.0 + 3.0 * rng.unit()), 0
            light = sun.lum / PH.L_SUN * (PH.AU / LS / a) ** 2
            for k in range(n):
                r = (rng.randint(600, 2700) if gas else rng.randint(150, max(200, int(p.radius / 3500)))) * 1000.0
                if d > reach or self.room() <= 0:
                    break
                look = "ember" if gas and k == 0 and rng.chance(25) else \
                    "ice" if light < 0.3 and rng.chance(50) else "barren"
                self.circle(SBody(BodyKind.PLANET, (0.0, 0.0, 0.0), r, look=look, mass=PH.planet_mass(r),
                                  name=f"{p.name}{'abcdefgh'[letter]}"), i, p.mass, d / LS)
                letter += 1
                d *= 1.45 + 0.6 * rng.unit()

    def name_all(self) -> None:
        """Tarvos 1, 2 ... from each star outward; the stars by what they are."""
        for k, (i, _, _) in enumerate(self.worlds):
            self.bodies[i] = dataclasses.replace(self.bodies[i], name=f"{self.name} {k + 1}")
        looks = [b.look for b in self.bodies if b.kind == BodyKind.STAR]
        had: dict[str, int] = {}
        for i, b in enumerate(self.bodies):
            if b.kind == BodyKind.STAR and looks.count(b.look) > 1:
                k = had[b.look] = had.get(b.look, -1) + 1
                self.bodies[i] = dataclasses.replace(b, name=f"{_SHORT[b.look]} {'ABCDEF'[k]}")

    # ---- the rest
    def belt(self, sun: _Sun, a: float, name: str, size: tuple[int, int]) -> None:
        """A field of rocks near `a` ls, clear of the planets' ways."""
        r = self.rng.randint(*size) * 1000.0
        orbits = [(x, _hill(x, self.bodies[i].mass, sun.mass)) for i, s, x in self.worlds if s is sun]
        a = max(a, sun.near * 1.05)
        for _ in range(80):
            if all(abs(a - x) > 12.0 + 2.5 * h + r / LS for x, h in orbits):
                break
            a *= 1.04
        if a > min(sun.far * 1.1, max(22_000.0, sun.far)) or self.room() <= 0:
            return
        i = self.circle(SBody(BodyKind.ASTEROIDS, (0.0, 0.0, 0.0), r, name=name), sun.at, sun.mass, a)
        self.belts.append((i, sun, a))

    def surroundings(self, sun: _Sun, gas: int, debris: bool) -> None:
        rng = self.rng
        outer = max((a for _, s, a in self.worlds if s is sun), default=0.0)
        if debris:                                         # worlds that were
            if rng.chance(55):
                self.belt(sun, sun.near * _between(rng, 1.1, 4.0), "Debris", (100_000, 500_000))
        else:
            if rng.chance(BELT_PERCENT):
                snow = SNOW_LS * math.sqrt(sun.lum / PH.L_SUN)
                self.belt(sun, max(sun.near, snow) * _between(rng, 0.7, 1.3), "Main belt", (60_000, 600_000))
            if rng.chance(ICE_BELT_PERCENT):
                self.belt(sun, max(outer * 1.6, sun.near * 6, 600.0), "Ice belt", (100_000, 600_000))
        if rng.chance(gas):
            self.nebula()

    def nebula(self, lo: int = 3500, hi: int = 18000) -> None:
        rng = self.rng
        self.bodies.append(SBody(BodyKind.NEBULA, _orbit_pos(rng.randint(lo, hi), rng.unit() * math.tau,
                                                             (rng.unit() - 0.5) * 0.15),
                                 rng.randint(90_000_000, 900_000_000) * 1000.0))

    def waypoint(self) -> int:
        """The station, in high orbit of the kindest world there is."""
        def kind(i: int) -> tuple[int, int]:
            b = self.bodies[i]
            return (0 if b.look in ("terran", "verdant") else 1 if b.radius < PH.GAS_GIANT_R else 2, i)
        host = min((i for i, _, _ in self.worlds), key=kind)
        hp = self.bodies[host]
        off = _sub(hp.orbit, hp.pos)
        off = _scale(off, max(1.0, PH.hold_radius(hp.mass, PH.STATION_G_MAX) / _len(off)))
        pos = (hp.pos[0] + off[0], hp.pos[1] + off[1], hp.pos[2] + off[2])
        self.bodies.append(_fixed(SBody(BodyKind.STATION, pos, STATION_RADIUS), host, hp))
        return host

    def posts(self, sx: int, sy: int, host: int | None, bodies: list[SBody]) -> tuple[Garrison, ...]:
        """Vex at a planet or a belt here and there, never near a Waypoint, however the planets stand."""
        rng, ring, out = self.rng, ring_of(sx, sy), []
        places = [*self.worlds, *self.belts]
        home = next(((s, a) for i, s, a in places if i == host), None)
        free = [i for i, s, a in places if i != host and (
            home is None or s is not home[0] or abs(a - home[1]) >= GARRISON_MIN_LS)]
        for percent in POST_PERCENT:
            if not free or not rng.chance(percent):
                break
            i = free.pop(rng.randint(0, len(free) - 1))
            at = bodies[i].arrival
            out.append(Garrison(i, at, 1 + rng.randint(0, min(2, ring // 4)), *danger(sx, sy, at)))
        return tuple(out)


def _count(rng: Rng, look: str) -> int:
    return _pick(rng, enumerate(KINDS[look].planets)) if look in KINDS else int(rng.chance(25))


def _hole(rng: Rng) -> SBody:
    m = PH.M_SUN * rng.randint(*BLACK_HOLE_MASS)
    return SBody(BodyKind.BLACK_HOLE, (0.0, 0.0, 0.0), PH.schwarzschild(m), look=hole_look(0, 0), mass=m)


def _rogue(s: _System) -> None:
    """A world with no sun, thrown out of the system it was born in."""
    rng = s.rng
    r = (rng.randint(17_000, 70_000) if rng.chance(25) else rng.randint(2_000, 11_000)) * 1000.0
    pos = _orbit_pos(rng.randint(200, 3000), rng.unit() * math.tau, 0.0)
    m = PH.planet_mass(r)
    s.bodies.append(SBody(BodyKind.PLANET, pos, r, _high_orbit(rng, pos, r), s.name, s.look(r, 0.0), mass=m,
                          frame=r * FRAME_RADII))
    s.worlds.append((0, _Sun(-1, m, 0.0, "", 0.0, 0.0), 0.0))
    if rng.chance(20):
        k = min(2_700e3, r * _between(rng, 0.06, 0.28))
        s.circle(SBody(BodyKind.PLANET, pos, k, look="ice", name=f"{s.name} a", mass=PH.planet_mass(k)), 0, m,
                 r * _between(rng, 8.0, 30.0) / LS)
    if rng.chance(25):
        s.nebula()


def generate_system(seed: int, sx: int, sy: int, dt: float = 0.0, waypoint: bool = False) -> SectorInfo:
    """What is in an ordinary sector (or, with `waypoint`, a Waypoint's), dt s after ALPHA_EPOCH."""
    rng = Rng(mix32(seed, sx, sy, 0x57A25))
    core = _pick(rng, (("hole", HOLE_PERCENT), ("pulsar", PULSAR_PERCENT), ("rogue", ROGUE_PERCENT),
                       ("star", 100 - HOLE_PERCENT - PULSAR_PERCENT - ROGUE_PERCENT)))
    s, suns, together = _System(rng, dt), [], False
    if core == "rogue":
        _rogue(s)
    else:
        while True:
            together = core == "star" and rng.chance(CLUSTER_PERCENT)
            suns = s.cluster() if together else s.company(
                _hole(rng) if core == "hole" else _star(rng, core) if core == "pulsar" else _census(rng))
            for sun in suns:
                s.planets(sun, int(rng.chance(25)) if together else _count(rng, sun.look))
            for sun in suns:                               # (somebody chose this place)
                if waypoint and not s.worlds:
                    s.planets(sun, 1)
            if s.worlds or not waypoint:
                break
            s = _System(rng, dt)                           # (no orbit lasts there: not this place, then)
        s.name_all()
        s.moons()
        if core == "hole" and len(suns) == 1 and len(s.bodies) > 1 and s.bodies[1].kind == BodyKind.STAR:
            # it feeds on its companion, and shows
            s.bodies[0] = dataclasses.replace(s.bodies[0], look=hole_look(rng.randint(1, 3), 0))
        if together:
            s.nebula()
            s.nebula(6000, 20000)
        else:
            kind = KINDS.get(suns[0].look)
            s.surroundings(suns[0], kind.gas if kind else 20, suns[0].look in ("white dwarf", "pulsar", "hole"))
    host = s.waypoint() if waypoint else None
    bodies = _settle(s.bodies)
    assert len(bodies) <= MAX_BODIES
    posts = s.posts(sx, sy, host, bodies) if core != "rogue" and ring_of(sx, sy) < FINAL_RING else ()
    return SectorInfo(sx, sy, mix32(seed, sx, sy, 0x5EED) & 0xFFFF, tuple(bodies), posts)


def generate_core(seed: int, sx: int, sy: int, dt: float, env: str) -> SectorInfo:
    """A MAGNETAR or a SINGULAR sector (`env`): the core is body 0, at rest in the
    middle, and there is a planet to hide behind."""
    rng = Rng(mix32(seed, sx, sy, 0xC04E))
    if env == MAGNETAR:
        hole, gas = None, 1
    else:
        hole, gas = singularity(rng)
    while True:
        s = _System(rng, dt)
        if hole is None:
            suns = s.company(_star(rng, "magnetar"))
        else:
            suns = s.company(hole, 50) if hole.mass <= 50 * PH.M_SUN else s.swarm(hole)
        for sun in suns:
            s.planets(sun, _pick(rng, enumerate(HOLE_PLANETS)) if sun.look == "hole" else _count(rng, sun.look))
        if s.worlds:
            break
    s.name_all()
    s.moons()
    if rng.chance(80):                                     # what the tides, or the blast, made of the rest
        s.belt(suns[0], suns[0].near * _between(rng, 1.05, 1.6), "Debris", (100_000, 400_000))
    if hole is not None and len(suns) == 1 and s.bodies[1].kind == BodyKind.STAR:
        # a star close enough to feed on: that is where its gas comes from
        s.bodies[0], gas = feeding(hole, max(1, gas), rng.randint(0, 2)), max(0, gas - 1)
    for _ in range(gas):
        s.nebula(5000, 9000)
    bodies = _settle(s.bodies)
    assert len(bodies) <= MAX_BODIES
    return SectorInfo(sx, sy, mix32(seed, sx, sy, 0x5EED) & 0xFFFF, tuple(bodies), (), env)


__all__ = ["KINDS", "generate_core", "generate_system", "system_name"]
