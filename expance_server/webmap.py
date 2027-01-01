"""World snapshot for the website's /map page.

    GET /map.json  ->  MapFeed.body()

The map is DELAY seconds behind the game. The alpha world has PvP, so a live
public map would be a radar for hunting other pilots. Everything that moves
or changes in a fight is held back by the same amount: pilots, and also Vex
and training drones (a drone follows its owner, and Vex close in on whoever
they are fighting) and how many Vex are left at each outpost.

MapFeed.run() takes a sample every SAMPLE seconds on the event loop (read-only
on the Sim, between ticks) and keeps DELAY seconds of them; a request gets the
newest sample that is at least DELAY old. Until the server has been up that
long there is none, and the page is told to wait ("pending").

Shape (positions and velocities in metres and m/s, sector coordinates):

    {"v": 1, "world": "alpha", "updated": 1766440000, "delay": 120, "poll": 15,
     "pending": false,
     "sectors": [{"sx": 128, "sy": 128, "home": true,
                  "bodies": [{"name": "Sun", "kind": "star", "x": 0, "y": 0, "z": 0,
                              "r": 696000000, "look": ""}, ...],
                  "posts": [{"body": 5, "ships": 2, "alive": 2, "level": 0.4}, ...]}],
     "ships": [{"id": 7, "kind": "pilot" | "vex" | "drone", "name": "ACAG",
                "sx": 128, "sy": 128, "x": ..., "y": ..., "z": ..., "vx": ..., "vy": ..., "vz": ...,
                "docked": false}]}

`updated` is when the positions were true (DELAY before they are served).
Sectors listed: home, plus every sector with a ship in it (the alpha world has
just the one). Destroyed ships are left out. While pending, `ships` is empty
and every post's `alive` is null.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque

from .endgame import FACTION
from .galaxy import HOME
from .protocol import BodyKind
from .sim import PLAYER, STARBASE, Sim
from .stations import STATION_RADIUS

DELAY = 120           # s the map runs behind the game
SAMPLE = 5.0          # s between samples (also how stale a served map can be beyond DELAY)
POLL = 15             # s the page waits between fetches
log = logging.getLogger(__name__)
KINDS = {BodyKind.STAR: "star", BodyKind.PLANET: "planet", BodyKind.STATION: "station",
         BodyKind.ASTEROIDS: "asteroids", BodyKind.NEBULA: "nebula",
         BodyKind.BLACK_HOLE: "blackhole"}


def _ship_kind(s) -> str:
    if s.kind == PLAYER:
        return "pilot"
    return "drone" if (s.training or s.practice or s.ally) else "vex"


def snapshot(sim: Sim, world: str, now: float, with_ships: bool = True) -> dict:
    ships = [s for s in sim.ships.values() if not s.destroyed and not s.cloaked and s.kind != STARBASE] \
        if with_ships else []
    keys = {HOME} | {(s.sx, s.sy) for s in ships} | {(st.sx, st.sy) for st in sim.book.charted_all()
                                                               if st.faction != FACTION}   # (theirs are to be found)
    alive: dict[tuple[int, int, int], int] = {}
    for s in ships:
        if s.garrison is not None:
            alive[s.garrison] = alive.get(s.garrison, 0) + 1
    sectors = []
    for sx, sy in sorted(keys):
        if not sim.galaxy.valid(sx, sy):
            continue
        info = sim.galaxy.sector(sx, sy)
        where = sim.where(sx, sy)                     # where the bodies are now
        sectors.append({
            "sx": sx, "sy": sy, "home": (sx, sy) == HOME,
            "bodies": [{"name": b.name, "kind": KINDS.get(b.kind, "body"),
                        "x": round(w[0]), "y": round(w[1]), "z": round(w[2]),
                        "r": round(b.radius), "look": b.look}
                       for b, w in zip(info.bodies, where)]
            # finished player stations (a site under construction does not show)
            + [{"name": st.name, "kind": "station", "x": round(st.pos[0]), "y": round(st.pos[1]),
                "z": round(st.pos[2]), "r": round(STATION_RADIUS), "look": 0,
                "owner": st.owner}
               for st in sim.charted(sx, sy) if st.faction != FACTION],
            "posts": [{"body": g.body, "ships": g.count, "level": g.level,
                       "alive": alive.get((sx, sy, g.body), 0) if with_ships else None}
                      for g in info.garrisons],
        })
    return {
        "v": 1, "world": world, "updated": int(now), "delay": DELAY, "poll": POLL,
        "pending": not with_ships,
        "rings": sim.galaxy.rings,
        "sectors": sectors,
        "ships": [{"id": s.id, "kind": _ship_kind(s), "name": s.name, "sx": s.sx, "sy": s.sy,
                   "x": round(s.pos[0]), "y": round(s.pos[1]), "z": round(s.pos[2]),
                   "vx": round(s.vel[0], 1), "vy": round(s.vel[1], 1), "vz": round(s.vel[2], 1),
                   "docked": s.docked is not None} for s in ships],
    }


def _encode(snap: dict) -> bytes:
    return json.dumps(snap, separators=(",", ":")).encode()


class MapFeed:
    """Samples of the world, served DELAY seconds late."""

    def __init__(self, sim: Sim, world: str, clock=time.time) -> None:
        self.sim, self.world, self.clock = sim, world, clock
        self.samples: deque[tuple[float, bytes]] = deque()
        self.served: bytes | None = None          # the newest sample old enough to show

    def sample(self) -> None:
        now = self.clock()
        self.samples.append((now, _encode(snapshot(self.sim, self.world, now))))
        while self.samples and now - self.samples[0][0] >= DELAY:
            self.served = self.samples.popleft()[1]

    def body(self) -> bytes:
        if self.served is not None:
            return self.served
        return _encode(snapshot(self.sim, self.world, self.clock(), with_ships=False))

    async def run(self) -> None:
        while True:
            try:
                self.sample()
            except Exception:                      # the map must never take the game down
                log.exception("map sample failed")
            await asyncio.sleep(SAMPLE)
