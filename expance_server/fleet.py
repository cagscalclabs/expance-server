"""What the Time-shifters have to fight with: a treasury and a fleet, not an endless supply.

* Every SUPPLY_EVERY each of their bases that stands brings INCOME credits. With that
  they mend what is damaged and buy ships. Raids and the defense of their sectors
  (endgame.py) are flown by these ships and no others: one destroyed is gone, and until
  the next supply there is none to take its place.
* A ship whose condition() falls below its class's `flees` breaks off. If it is still alive FLEE_TICKS later it
  is home, and away until it is mended: REPAIR_TIME for a whole hull, REPAIR_SHARE of
  its price.
* They never have more than HOLD_DAYS of income in ships and credits together, however
  long nobody fights them.

Kept in endgame.json.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

from .clock import ticks
from .ships import FLICKER_DESIGN, MONOLITH_DESIGN, PARADOX_DESIGN, Design, PartId

HOUR = 3600.0
INCOME = 10_000                # cr a base, each ...
SUPPLY_EVERY = 24 * HOUR
HOLD_DAYS = 1.5
REPAIR_TIME = 10 * HOUR        # from nothing to whole
REPAIR_SHARE = 0.4             # x its price, likewise
SOUND = 0.9                    # this much of its hull left: no need for the yard
FLEE_TICKS = ticks(20)
READY, OUT, REPAIR, WAITING = "ready", "out", "repair", "waiting"     # WAITING: for credits to mend it
STATES = (READY, OUT, REPAIR, WAITING)


@dataclass(frozen=True)
class Class:
    name: str
    price: int
    design: Design
    level: float               # x its hull
    might: float               # x the damage it does
    pace: float                # x a raider's speed in a fight
    flees: float               # the condition() at which it breaks off
    share: float               # of what they spend, about
    charges: int = 0           # temporal charges besides the one in the tube


CLASSES = (
    Class("Flicker", 4_000, FLICKER_DESIGN, 1.5, 0.4, 1.5, 0.60, 0.3),
    Class("Paradox", 8_000, PARADOX_DESIGN, 1.2, 0.5, 1.0, 0.50, 0.4, 2),
    Class("Monolith", 10_000, MONOLITH_DESIGN, 2.2, 0.4, 0.7, 0.40, 0.3, 1),
)


def condition(hull) -> float:
    """1..0: how far it is from its end: its keel, its bridge if it dies with that, or
    its hull as a whole, whichever is worst (a ship hit in one place ends with most of
    the rest intact)."""
    if hull.dead:
        return 0.0
    got = [hull.integrity, hull.keel / hull.max_keel]
    if hull.frame.bridge_fatal:
        got += [m.health for m in hull.by_part.get(PartId.BRIDGE, ())]
    return max(0.0, min(got))


@dataclass
class Craft:
    id: int
    kind: int                  # in CLASSES
    state: str = READY
    left: float = 1.0          # its condition()
    hull: dict | None = None   # stations.hull_state, None: whole
    until: float = 0.0         # REPAIR: mended then
    ship: int = 0              # OUT: its id in space

    @property
    def cls(self) -> Class:
        return CLASSES[self.kind]

    @property
    def mending(self) -> int:
        """cr it takes."""
        return round(self.cls.price * REPAIR_SHARE * (1.0 - self.left))


@dataclass
class Fleet:
    credits: int = 0
    crafts: list[Craft] = field(default_factory=list)
    next_supply: float = 0.0
    next_id: int = 1
    lost: int = 0              # ships since the last supply
    days: int = 0              # supplies there have been
    spent: dict[int, int] = field(default_factory=dict)       # class -> cr, ever

    # ---- the file
    def to_json(self) -> dict:
        return {"credits": self.credits, "next_supply": self.next_supply, "next_id": self.next_id,
                "lost": self.lost, "days": self.days, "spent": {str(k): v for k, v in self.spent.items()},
                "crafts": [[c.id, c.kind, c.state, round(c.left, 4), c.hull, c.until] for c in self.crafts]}

    @classmethod
    def from_json(cls, d: dict) -> Fleet:
        return cls(int(d["credits"]), [Craft(int(i), int(k), str(s) if s in STATES else READY, float(left), hull, float(u))
                                       for i, k, s, left, hull, u in d["crafts"] if 0 <= int(k) < len(CLASSES)],
                   float(d["next_supply"]), int(d["next_id"]), int(d["lost"]), int(d["days"]),
                   {int(k): int(v) for k, v in d["spent"].items()})

    # ---- what there is
    def ready(self) -> list[Craft]:
        return [c for c in self.crafts if c.state == READY]

    def worth(self) -> int:
        return self.credits + sum(c.cls.price for c in self.crafts)

    def by_ship(self, sid: int) -> Craft | None:
        return next((c for c in self.crafts if c.ship == sid and c.state == OUT), None)

    # ---- the treasury
    def supply(self, bases: int, now: float) -> None:
        """A day's income, mending first, then new ships."""
        income = INCOME * bases
        self.credits += max(0, min(income, round(income * HOLD_DAYS) - self.worth()))
        self.lost = 0
        self.days += 1
        self.mend(now)
        while self.buy():
            pass

    def buy(self) -> bool:
        """One ship: of the classes they can pay, the one furthest behind its share."""
        can = [k for k, c in enumerate(CLASSES) if c.price <= self.credits]
        if not can:
            return False
        k = min(can, key=lambda i: (self.spent.get(i, 0) + CLASSES[i].price / 2) / CLASSES[i].share)
        self.credits -= CLASSES[k].price
        self.spent[k] = self.spent.get(k, 0) + CLASSES[k].price
        self.crafts.append(Craft(self.next_id, k))
        self.next_id += 1
        return True

    def mend(self, now: float) -> bool:
        """Those mended are ready; those that wait for credits get them, if there are any."""
        changed = False
        for c in self.crafts:
            if c.state == WAITING and self.credits >= c.mending:
                self.credits -= c.mending
                c.state, c.until, changed = REPAIR, now + REPAIR_TIME * (1.0 - c.left), True
            if c.state == REPAIR and now >= c.until:
                c.state, c.left, c.hull, changed = READY, 1.0, None, True
        return changed

    # ---- out and back
    def take(self, n: int, rng: random.Random) -> list[Craft]:
        """n of those that are ready, at random (fewer if there are fewer)."""
        got = self.ready()
        return rng.sample(got, min(n, len(got)))

    def home(self, c: Craft, left: float, hull: dict | None, now: float) -> None:
        c.ship, c.left, c.hull = 0, left, hull
        if left >= SOUND:
            c.state, c.left, c.hull = READY, 1.0, None
        else:
            c.state = WAITING
            self.mend(now)

    def gone(self, c: Craft) -> None:
        self.crafts.remove(c)
        self.lost += 1

    def strength(self) -> str:
        """In a word, for pilots: against a day's worth with the five bases."""
        x = sum(c.cls.price * (1.0 if c.state in (READY, OUT) else 0.4) for c in self.crafts) / (5 * INCOME)
        return next(w for least, w in ((1.2, "overwhelming"), (0.7, "strong"), (0.35, "weakened"),
                                       (0.001, "nearly spent"), (-1, "no ships left")) if x >= least)


__all__ = ["CLASSES", "Craft", "condition", "Fleet", "INCOME", "OUT", "READY", "REPAIR", "SUPPLY_EVERY", "WAITING"]
