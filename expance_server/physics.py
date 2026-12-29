"""Space physics: real constants and the formulas the world runs on.

Bodies move on circular rails (galaxy.py) at the speed gravity would give
them (sqrt(G M / a)); ships, Vex and stations feel G x mass from every
massive body in their sector (sim.py). Everything here is SI: metres,
kilograms, seconds, watts.

Gameplay thresholds sit beside the constants:
  WARP_G_MAX      a basic drive's warp bubble collapses where one body pulls
                  harder than this (its gravity well: well_radius); a stronger
                  drive's holds deeper (warp_pull)
  HEAT_SAFE_FLUX  starlight above this heats a ship (shields first, then
                  the hull); the exposure is in decades above it (exposure)
  TIDAL_SAFE      the stretch across a hull it takes without damage
  STATION_G_MAX   stations hold position against at most this pull (they
                  are built at least that far out)
"""
from __future__ import annotations

import math

G = 6.674e-11                     # m^3 / (kg s^2)
C = 299_792_458.0                 # m/s
M_SUN = 1.989e30                  # kg
R_SUN = 696_000e3                 # m
T_SUN = 5772.0                    # K, its surface
L_SUN = 3.828e26                  # W
AU = 149_597_870.7e3              # m
SOLAR_CONSTANT = L_SUN / (4.0 * math.pi * AU * AU)   # W/m^2 at 1 AU (~1361)

ROCKY_DENSITY = 5500.0            # kg/m^3 (Earth-like)
GAS_DENSITY = 1300.0              # kg/m^3 (Jupiter-like)
GAS_GIANT_R = 15_000e3            # m: planets bigger than this are gas giants

WARP_G_MAX = 0.3                  # m/s^2: no warp inside a pull this strong (Earth: 36 000 km, the Sun: 70 ls)
WARP_G_FACTOR = 2.0               # ... for drives up to this warp factor; past it, in proportion
HEAT_SAFE_FLUX = 10.0 * SOLAR_CONSTANT   # W/m^2: ten times Earth's sunlight (Mercury gets 6.7)
TIDAL_SAFE = 50.0                 # m/s^2 of stretch end to end of a hull
DISC_WELL = 0.1                   # a black hole's glowing disc, in radii of its gravity well
STATION_G_MAX = 2.0               # m/s^2: the most a station holds position against


def planet_mass(radius: float) -> float:
    """A generated planet's mass from its radius (rocky or gas giant)."""
    rho = GAS_DENSITY if radius > GAS_GIANT_R else ROCKY_DENSITY
    return rho * 4.0 / 3.0 * math.pi * radius ** 3


def star_mass(radius: float) -> float:
    """Main-sequence mass from radius (M ~ R^1.25, solar units)."""
    return M_SUN * (radius / R_SUN) ** 1.25


def star_luminosity(mass: float) -> float:
    """Main-sequence luminosity from mass (L ~ M^3.5, solar units)."""
    return L_SUN * (mass / M_SUN) ** 3.5


def star_temperature(radius: float, lum: float) -> float:
    """Surface temperature (K) of a star this big that shines this much (Stefan-Boltzmann)."""
    return T_SUN * (lum / L_SUN) ** 0.25 / math.sqrt(radius / R_SUN)


def radiance(radius: float, temp: float) -> float:
    """What a star of this size and surface temperature radiates (W)."""
    return L_SUN * (radius / R_SUN) ** 2 * (temp / T_SUN) ** 4


def schwarzschild(mass: float) -> float:
    """Event-horizon radius (m) of a black hole."""
    return 2.0 * G * mass / (C * C)


def horizon_mass(radius: float) -> float:
    """The mass (kg) of the black hole whose event horizon has this radius."""
    return radius * C * C / (2.0 * G)


def disc_radius(horizon: float) -> float:
    """How far out the hot matter round a black hole with this event horizon
    shines: DISC_WELL of its gravity well (some 20 ls for 10 suns, as in an
    X-ray binary)."""
    return DISC_WELL * well_radius(horizon_mass(horizon))


def circular_rate(m_parent: float, m: float, a: float) -> float:
    """Angular rate (rad/s) of a circular orbit of radius a."""
    return math.sqrt(G * (m_parent + m) / a ** 3) if a > 0 and m_parent > 0 else 0.0


def soi(a: float, m: float, m_parent: float) -> float:
    """Sphere of influence (Laplace): where a body's own pull dominates."""
    return a * (m / m_parent) ** 0.4 if m > 0 and m_parent > 0 else 0.0


def pull(mass: float, r: float) -> float:
    """Gravitational acceleration (m/s^2) at r metres from a mass."""
    return G * mass / (r * r) if r > 0 else math.inf


def well_radius(mass: float) -> float:
    """Gravity-well radius: inside it the pull exceeds WARP_G_MAX."""
    return math.sqrt(G * mass / WARP_G_MAX) if mass > 0 else 0.0


def warp_pull(factor: float) -> float:
    """The strongest pull (m/s^2) the bubble of a drive rated `factor` holds in."""
    return WARP_G_MAX * max(1.0, factor / WARP_G_FACTOR)


def hold_radius(mass: float, g: float) -> float:
    """Distance at which the pull falls to g."""
    return math.sqrt(G * mass / g) if mass > 0 and g > 0 else 0.0


def flux(lum: float, r: float) -> float:
    """Radiant flux (W/m^2) at r metres from a source of luminosity lum."""
    return lum / (4.0 * math.pi * r * r) if r > 0 else math.inf


def hot_radius(lum: float) -> float:
    """Distance inside which the flux exceeds HEAT_SAFE_FLUX."""
    return math.sqrt(lum / (4.0 * math.pi * HEAT_SAFE_FLUX)) if lum > 0 else 0.0


def exposure(f: float) -> float:
    """Heat exposure: decades of flux above HEAT_SAFE_FLUX (0 below it)."""
    return math.log10(f / HEAT_SAFE_FLUX) if f > HEAT_SAFE_FLUX else 0.0


def tidal(mass: float, r: float, length: float) -> float:
    """Tidal stretch (m/s^2) across `length` metres at r from a mass."""
    return 2.0 * G * mass * length / r ** 3 if r > 0 else math.inf
