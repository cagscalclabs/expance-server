"""Ordered broad-phase queries for a snapshot of entities in sector coordinates."""
from __future__ import annotations

import math

# One ring covers visibility and combat, two cover standard ship detection.
CELL = 524_288
MIN_ENTITIES = 24


class SpatialIndex:
    """Use only while positions and membership are stable.

    Keep neighbouring sectors whole so the caller's relative-coordinate
    arithmetic remains authoritative at a sector seam. Exact 3-D distances,
    hostility and line-of-fire checks stay with the caller.
    """

    def __init__(self, entities):
        self.items = list(entities)
        self.sectors = {}
        self.cells = {}
        self.by_id = None
        for i, e in enumerate(self.items):
            sector = e.sx, e.sy
            self.sectors.setdefault(sector, []).append(i)
            x, y = math.floor(e.pos[0] / CELL), math.floor(e.pos[1] / CELL)
            self.cells.setdefault((sector, x, y), []).append(i)

    def query(self, origin, reach, *, centre=None, include=()):
        sector = origin.sx, origin.sy
        pos = origin.pos if centre is None else centre
        # Leave a metre of slack for rounding near orbital and cell boundaries.
        if reach <= 2 * CELL - 1:
            x, y = math.floor(pos[0] / CELL), math.floor(pos[1] / CELL)
            rings = 1 if reach <= CELL - 1 else 2
            rows = range(y - rings, y + rings + 1)
            indices = [i for u in range(x - rings, x + rings + 1) for v in rows
                       for i in self.cells.get((sector, u, v), ())]
        else:
            indices = list(self.sectors.get(sector, ()))
        if len(self.sectors) > 1 or sector not in self.sectors:
            for sx in range(origin.sx - 1, origin.sx + 2):
                for sy in range(origin.sy - 1, origin.sy + 2):
                    if (sx, sy) != sector:
                        indices.extend(self.sectors.get((sx, sy), ()))
        if len(indices) == len(self.items):
            return iter(self.items)
        if include:
            if self.by_id is None:
                self.by_id = {e.id: i for i, e in enumerate(self.items)}
            indices = set(indices)
            indices.update(self.by_id[k] for k in include if k in self.by_id)
        # Stable ties and first-hit order must match the original traversal.
        return (self.items[i] for i in sorted(indices))
