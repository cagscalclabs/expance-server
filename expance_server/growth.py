"""How big the alpha world is: HOME and the rings of sectors opened around it
(Galaxy.rings), at most MAX_RINGS.

A ring opens when the map is old enough (--growth: its age in days at each
ring; past the last, one more every MONTH) or when an admin asks for it
(/expand). Either way it opens as the server starts, so nothing
changes size under a running game: the nightly restart sees to it. What is
in a ring is dealt out at random as it opens, and stays (its seed is kept).

The file (world.json in the data dir): {"v": 1, "born": unix time the map
began, "rings": n, "seeds": one a ring, "asked": rings an admin wants, "odd_from": the first ring
with odd stars (a map from before there were any keeps the ones it has), "magnetar_from":
... with a magnetar, "singular_from": ... with a black hole's sector, "systems_from": ... with the star
systems of systems.py (likewise)}.
"""
from __future__ import annotations

import json
import logging
import secrets
import time
from pathlib import Path

from .galaxy import MAX_RINGS
from .store import _write

log = logging.getLogger("expance.growth")

DAY = 86400.0
MONTH = 30.0                   # days


def parse_schedule(text: str) -> tuple[float, ...]:
    """"7,30": the map's age in days at each ring; "off" or "": none."""
    text = text.strip().lower()
    if text in ("", "off"):
        return ()
    try:
        days = tuple(float(x) for x in text.split(","))
    except ValueError:
        days = (0.0,)
    if not all(a < b for a, b in zip((0.0, *days), (*days, 10_000.0))):
        raise ValueError(f"{text!r} is not growing ages in days (7,30) or off")
    return days


def size(rings: int) -> str:
    n = 2 * rings + 1
    return f"{n} x {n}"


class World:
    def __init__(self, path: str | None = None, schedule: tuple[float, ...] = (),
                 clock=time.time) -> None:
        self.path = Path(path) if path else None
        self.schedule, self.clock = schedule, clock
        self.rings, self.born, self.asked = 0, clock(), 0
        self.seeds: list[int] = []
        self.opened_at: list[float] = []
        self.odd_from = 1              # the first ring that has odd stars (galaxy.ODD_STARS)
        self.magnetar_from = 1         # ... and a magnetar
        self.singular_from = 1         # ... and a black hole of its own (galaxy.SINGULAR)
        self.systems_from = 1          # ... and star systems as nature has them (systems.py)
        self.supernova_from = 1        # ... and late-stage stars (supernova.py)
        self._load()
        had = self.rings
        while self.rings < MAX_RINGS and (self._due() or self.asked > self.rings):
            self.rings += 1
            self.opened_at.append(self.clock())
            log.info("ring %d opened: the map is %s sectors", self.rings, size(self.rings))
        self.opened = self.rings > had          # at this start
        while len(self.seeds) < self.rings:
            self.seeds.append(secrets.randbits(32))
        while len(self.opened_at) < self.rings:
            self.opened_at.append(self.born)
        self.asked = self.rings
        self._save()

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        # (a file that cannot be read stops the start: a map that shrank would
        # strand ships and stations)
        d = json.loads(self.path.read_text())
        self.rings = max(0, min(MAX_RINGS, int(d["rings"])))
        self.born = float(d.get("born", self.born))
        self.asked = min(MAX_RINGS, int(d.get("asked", 0)))
        self.seeds = [int(x) for x in d.get("seeds", ())][:self.rings]
        raw_open = d.get("opened_at")
        self.opened_at = ([float(x) for x in raw_open][:self.rings]
                          if isinstance(raw_open, list) else [self.born] * self.rings)
        self.odd_from = int(d.get("odd_from", self.rings + 1))
        self.magnetar_from = int(d.get("magnetar_from", self.rings + 1))
        self.singular_from = int(d.get("singular_from", self.rings + 1))
        self.systems_from = int(d.get("systems_from", self.rings + 1))
        self.supernova_from = int(d.get("supernova_from", self.rings + 1))

    def _save(self) -> None:
        if self.path is not None:
            _write(self.path, json.dumps({"v": 1, "born": self.born, "rings": self.rings,
                                          "seeds": self.seeds, "opened_at": self.opened_at,
                                          "asked": self.asked,
                                          "odd_from": self.odd_from, "magnetar_from": self.magnetar_from,
                                          "singular_from": self.singular_from,
                                          "systems_from": self.systems_from,
                                          "supernova_from": self.supernova_from}), ".world-")

    def age_at(self, ring: int) -> float:
        """The map's age in days when the schedule opens this ring."""
        n = len(self.schedule)
        return self.schedule[ring - 1] if ring <= n else self.schedule[-1] + MONTH * (ring - n)

    def due_at(self) -> float | None:
        """When the schedule opens the next ring (unix time)."""
        if not self.schedule or self.rings >= MAX_RINGS:
            return None
        return self.born + DAY * self.age_at(self.rings + 1)

    def _due(self) -> bool:
        at = self.due_at()
        return at is not None and self.clock() >= at

    def ask(self) -> bool:
        """An admin wants the next ring at the next start. False: no more."""
        if self.rings >= MAX_RINGS:
            return False
        self.asked = self.rings + 1
        self._save()
        return True

    def unask(self) -> None:
        self.asked = self.rings
        self._save()


__all__ = ["World", "parse_schedule", "size"]
