"""The Relic (galaxy.RELIC, one sector of the last ring that grows): a machine as
big as a moon, still guarded.

Its Custodian wakes for whoever comes near, like any boss. Once the fight is on
the Relic sends Sentinels, and one more every CALL_TICKS while the Custodian
lives, at most SENTINELS at a time. While any of them flies, the Relic feeds the
Custodian's shields through it (FEED a second), so they go first.

The Custodian's first defeat begins the invasion (endgame.py).
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from . import protocol as P
from . import vec as V
from .clock import ticks
from .galaxy import danger
from .ships import SENTINEL_DESIGN

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim

KEY = "relic"                  # its boss's (sim.RELIC_BOSS)
CUSTODIAN, SENTINEL = "Relic Custodian", "Sentinel"
FIRST, SENTINELS = 2, 3        # with the fight; at most
CALL_TICKS = ticks(90)
FEED = 0.05                    # of each shield, a second
TOUGH = 0.6                    # a Sentinel's hull: x the ring's level (galaxy.danger)
CALM_TICKS = ticks(120)        # the fight over this long: they go back in
SPAWN_R = (1_500.0, 3_000.0)   # m from the Custodian


class Relic:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self.ids: set[int] = set()
        self.due = 0               # tick the next Sentinel comes (0: no fight)
        self.fought = 0            # tick of the last second of a fight

    def step(self) -> None:
        """Once a second."""
        sim = self.sim
        self.ids = {i for i in self.ids if (o := sim.ships.get(i)) is not None and not o.destroyed}
        v = sim.ships.get(sim.bosses.get(KEY, 0))
        if v is None or v.destroyed or not v.hostile:
            if (self.ids or self.due) and sim.ticks - self.fought >= CALM_TICKS:
                for i in self.ids:
                    sim.discard(i)
                self.ids, self.due = set(), 0
            return
        self.fought = sim.ticks
        if not self.due:
            for _ in range(FIRST):
                self._send(v)
            self.due = sim.ticks + CALL_TICKS
            for pid in v.hostile:
                sim.send(pid, P.Msg(P.Channel.ALERT, "The Relic wakes its Sentinels. While they fly, "
                                                     "they feed the Custodian's shields!"))
        elif sim.ticks >= self.due:
            self.due = sim.ticks + CALL_TICKS
            if len(self.ids) < SENTINELS:
                self._send(v)
        for i in self.ids:
            sim.ships[i].hostile |= v.hostile
        if self.ids:
            for sec, most in v.facet_max().items():
                v.facets[sec] = min(most, v.facets.get(sec, 0.0) + FEED * most)

    def _send(self, v: Ship) -> None:
        sim, rng = self.sim, self.sim.rng
        off = V.norm((rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-0.5, 0.5)))
        at = V.add(v.pos, V.mul(off, rng.uniform(*SPAWN_R)))
        level, might = danger(v.sx, v.sy, at)
        o = sim.spawn_vex(v.sx, v.sy, at, level=level * TOUGH, name=SENTINEL, design=SENTINEL_DESIGN,
                          might=might)
        o.vel, o.ref = v.vel, v.ref
        o.hostile |= v.hostile
        self.ids.add(o.id)


__all__ = ["CUSTODIAN", "KEY", "Relic", "SENTINEL"]
