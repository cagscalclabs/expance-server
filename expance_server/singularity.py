"""Black hole sectors (SectorInfo.env == SINGULAR, one in each ring): a hole of any
size, what falls into it, and those who hunt at its edge.

Its pull and its tides are any black hole's (Sim._tides), and so is the light of its
disc, if there is matter to make one: then its radiation burns a ship close in
as a star's does (SBody.lum). Every three minutes or so it throws out a gamma-ray burst
(burst_at: the same for whoever asks, so the views show it too). Pilots are warned
WARN_S ahead. A burst is heat: it weakens with distance (dose()), the shield facing the
hole takes it first, and behind a planet or a moon there is none. Ships in warp and docked
ones feel nothing.

Baryx hunt pilots who stay out of warp there, in waves, and then comes their Maw (as
void.py's hunt goes). Neither radiation, tides nor bursts harm them. Their energy weapons
are ordinary; their torpedoes are not (actions.hit_grav). The Maw goes for drives and
reactors (Boss.aim). A ship left without either it does not finish: it and its Baryx
turn away, and the hole has the ship FALL_S later, unless it gets a drive and
power back, or somebody destroys the Maw.
"""
from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import physics as PH
from . import protocol as P
from . import vec as V
from .clock import TICK_RATE, ticks
from .combat import Damage, section_hit
from .galaxy import HOME, SECTOR_HALF, SINGULAR, SUPERMASSIVE, danger, mix32
from .magnetar import way_to
from .ships import BARYX_DESIGN, ENGINES, GENERATORS, ItemId
from .void import Voids

if TYPE_CHECKING:                                   # pragma: no cover
    from .galaxy import SectorInfo
    from .sim import Ship, Sim

BARYX, MAW = "Baryx", "Baryx Maw"
BURST_EVERY, BURST_SPREAD = ticks(180), ticks(60)  # one in each span of the first, up to the second late
WARN_S = 10
FLASH_TICKS = ticks(2)         # space lights up this long (glow.py)
PEAK, PEAK_WELL = 60.0, 0.5    # a burst this many radii of the hole's gravity well out, and nearer ...
BARYX_MIGHT = 0.6              # x the damage of others as strong: one grav torpedo is no fight
LEAST = 6.0                    # ... past which it falls with the square root of the distance, to nothing here
BURST_RADIATORS = 2            # radiators a pilots' station needs to take a burst (stations.py)
FALL_S = 75.0                  # s from where the Maw left a ship until the hole has it
COUNT_S = (45, 20, 10)         # ... and the pilot is told at these
GRIP_R = 60_000.0              # m from the Maw: whom it has crippled
CAUTION = ("Command indicates that the event horizon of this singularity is closer than we think.",
           "Proceed with caution.")


def suns(info: SectorInfo) -> float:
    """Solar masses of the sector's black hole."""
    return info.bodies[0].mass / PH.M_SUN


def burst_at(n: int) -> int:
    """The tick of the n-th burst (from 1 on)."""
    return n * BURST_EVERY + mix32(n, 0x6A33A) % BURST_SPREAD


def bursts(tick: int) -> int:
    """How many there have been by then."""
    n = tick // BURST_EVERY
    return n if n < 1 or burst_at(n) <= tick else n - 1


def flash(sim: Sim, env: str) -> float:
    """How bright a burst is just now (0..1)."""
    if env != SINGULAR or (n := bursts(sim.ticks)) < 1:
        return 0.0
    return max(0.0, 1.0 - (sim.ticks - burst_at(n)) / FLASH_TICKS)


def dose(well: float, d: float) -> float:
    """A burst d metres from a hole with that gravity well (m)."""
    near = PEAK_WELL * well
    a = PEAK * math.sqrt(near / max(near, d))
    return a if a >= LEAST else 0.0


def crippled(s: Ship) -> bool:
    """No drive left, or nothing that makes power."""
    def has(parts) -> bool:
        return any(m.alive for p in parts for m in s.hull.by_part.get(p, ()))
    return not has(ENGINES) or not has(GENERATORS)


def maw(sx: int, sy: int, pos=(0.0, 0.0, 0.0)):
    """The Maw of a black hole's sector, met at pos: (its sim.Boss, the damage it does)."""
    from .sim import MAW_BOSS
    level, might = danger(sx, sy, pos)
    k = level / danger(HOME[0] + 1, HOME[1], (SECTOR_HALF, 0.0, 0.0))[0]
    return dataclasses.replace(MAW_BOSS, key=f"{SINGULAR}:{sx},{sy}", toughness=MAW_BOSS.toughness * k,
                               bounty=round(MAW_BOSS.bounty * k)), might * MAW_BOSS.might


def baryx(sim: Sim, sx: int, sy: int, pos: V.Vec, level: float, might: float) -> Ship:
    """A Baryx, a grav torpedo in its tube (and no more)."""
    o = sim.spawn_vex(sx, sy, pos, level=level, name=BARYX, design=BARYX_DESIGN, might=might * BARYX_MIGHT)
    load(o)
    return o


def load(o: Ship) -> None:
    for w in o.weapons:
        if w.munition == ItemId.TORPEDO:
            w.munition = o.loadout[(w.section, w.slot)] = int(ItemId.GRAV_TORPEDO)


@dataclass
class Fall:
    maw: int                   # the boss that left the ship to it
    sector: tuple[int, int]
    far: float                 # m from the hole when it began
    age: float = 0.0           # s


class Singularities(Voids):
    ENV, KIND = SINGULAR, SINGULAR
    WAVES, ESCORT = ((1, 1), (2, 2), (2, 3)), 1
    ARRIVE_TICKS = ticks(45)
    CLOAKED = False
    HELLO = "Black hole: gamma-ray bursts. Shields up, or keep a planet in between."
    COMING, BOSS = "Contacts closing: Baryx!", "A Baryx Maw! It goes for drives and reactors."
    OVER = "The last of the Baryx is gone, for now. The hole is not."

    def __init__(self, sim: Sim) -> None:
        super().__init__(sim)
        self.burst = self.warned = 0       # how many the clock has come to
        self.falls: dict[int, Fall] = {}   # pilot -> how they fall

    def _spawn(self, key: tuple[int, int], p: Ship) -> Ship:
        return baryx(self.sim, *key, V.ZERO, *danger(*key, p.pos))

    def _boss(self, key: tuple[int, int], p: Ship):
        return maw(*key, p.pos)

    def enter(self, s: Ship) -> None:
        """A pilot comes into a sector: all that is known of the worst of them."""
        info = self.sim.galaxy.sector(s.sx, s.sy)
        if info.env == SINGULAR and suns(info) >= SUPERMASSIVE:
            for line in CAUTION:
                self.sim.send(s.id, P.Msg(P.Channel.ALERT, line))

    # ---- once a second
    def step(self) -> None:
        super().step()
        now = self.sim.ticks
        n, w = bursts(now), bursts(now + WARN_S * TICK_RATE)
        if w > self.warned:
            self.warned = w
            for s in self._there():
                if s.is_player and self._felt(s) > 0:
                    self.sim.send(s.id, P.Msg(P.Channel.ALERT, f"Gamma-ray burst in {WARN_S} seconds!"))
        if n > self.burst:
            self.burst = n
            for s in self._there():
                self._burn(s)
        for v in self.at.values():
            for i in v.ids:
                o = self.sim.ships.get(i)
                if o is not None and o.boss is not None and not o.destroyed:
                    self._leave_to_it(o)

    def _there(self) -> list[Ship]:
        sim = self.sim
        return [s for s in list(sim.ships.values()) if s.in_space and s.docked is None and not s.warp
                and not s.ally and not s.drill and not self.immune(s)
                and sim.galaxy.sector(s.sx, s.sy).env == SINGULAR]

    @staticmethod
    def immune(s: Ship) -> bool:
        """The hole's own: nothing of it harms them."""
        return s.clan == BARYX or s.boss is not None and s.boss.name == MAW

    def _felt(self, s: Ship) -> float:
        to = way_to(self.sim, s)
        info = self.sim.galaxy.sector(s.sx, s.sy)
        return dose(info.wells[0], V.length(to)) if to is not None else 0.0

    def _burn(self, s: Ship) -> None:
        sim = self.sim
        amount = self._felt(s)
        if amount <= 0:
            return
        st = sim.station_ships.get(s.id)
        if st is not None:
            from .stations import takes_burst
            if takes_burst(sim, st, s):
                return
        way = V.norm(way_to(sim, s))
        body = s.frame.to_body(way)
        facet = s.facet_for(body) if s.shield > 0 else None
        soak = min(amount, s.facets.get(facet, 0.0)) if facet is not None else 0.0
        if soak > 0:
            s.facets[facet] -= soak
        s.shield_cd = max(s.shield_cd, TICK_RATE)
        rep = s.hull.apply(section_hit(body), Damage(thermal=amount - soak))
        if s.hull.dead:
            s.hull.cause = "burned by a gamma-ray burst"
        if s.is_player:
            sim.send(s.id, P.Msg(P.Channel.ALERT, "Gamma-ray burst! The shields took it." if soak >= amount
                                 else "Gamma-ray burst! The hull is burning."))
        sim._after_damage(s, rep, None)

    # ---- the fall
    def _leave_to_it(self, v: Ship) -> None:
        """Whom the Maw has crippled, it leaves to the hole."""
        sim = self.sim
        for pid in list(sim.players):
            s = sim.ships.get(pid)
            if s is None or pid in self.falls or pid not in v.hostile or not s.in_space or s.warp \
                    or s.docked is not None or s.destroyed or sim.dist(v, s) > GRIP_R or not crippled(s):
                continue
            where = sim.where(v.sx, v.sy)
            self.falls[pid] = Fall(v.id, (v.sx, v.sy), V.length(sim.rel_to(s, v.sx, v.sy, where[0])))
            sim.tempers.abandon(v, s)
            sim._leave_orbit(s)
            sim.send(pid, P.Msg(P.Channel.ALERT, "The Maw turns away. It leaves you to the black hole!"))
            sim.send(pid, P.Msg(P.Channel.ALERT, f"You are falling: {FALL_S:.0f} seconds. Get a drive and power "
                                                 "back, or have the Maw destroyed."))

    def pull(self) -> None:
        """Every step: those who fall, fall."""
        sim = self.sim
        for pid, f in list(self.falls.items()):
            s, v = sim.ships.get(pid), sim.ships.get(f.maw)
            if s is None or s.destroyed or not s.in_space or s.docked is not None or s.warp \
                    or (s.sx, s.sy) != f.sector:
                del self.falls[pid]
                continue
            if v is None or v.destroyed or not crippled(s):
                del self.falls[pid]
                sim.tempers.let_go.pop((pid, "{},{}".format(*f.sector)), None)
                sim.send(pid, P.Msg(P.Channel.ALERT, "The Maw's grip is gone. You are adrift." if crippled(s)
                                    else "Drive and power! You break free. Climb out."))
                continue
            was, f.age = f.age, f.age + sim.dt
            left, had = FALL_S - f.age, FALL_S - was
            for n in COUNT_S:
                if left <= n < had:
                    sim.send(pid, P.Msg(P.Channel.ALERT, f"Falling into the black hole: {n} seconds."))
            if left <= 0:
                del self.falls[pid]
                sim._crash(s, 0)
                continue
            hole = sim.where(s.sx, s.sy)[0]
            out = V.norm(V.sub(s.pos, hole), (1.0, 0.0, 0.0))
            s.pos = V.add(hole, V.mul(out, max(sim.galaxy.sector(s.sx, s.sy).radii[0] * 1.01,
                                               f.far * (left / FALL_S) ** 2)))


__all__ = ["BARYX", "BURST_RADIATORS", "FALL_S", "MAW", "Singularities", "baryx", "burst_at", "bursts", "crippled",
           "dose", "flash", "load", "maw", "suns"]
