"""Advanced Defense I / II and Advanced Combat I / II: bought once and for
good with a pilot's points (store.POINTS) while docked at any station far
enough out (its ring: sectors from the home sector). Each gives

* LEVELS more upgrade levels to what the branch covers, on the pilot's ship
  and on the stations they upgrade (tech.max_level's `extra`): Defense the
  shield emitters, Combat every weapon and launcher;
* lower prices: Defense for shield emitters and their upgrades, Combat for
  rounds and weapon upgrades.

A part says which branch it belongs to (Tech.BRANCH), a round by being a
munition. Prices never drop to what a station pays back for the same thing
(SELL_RATE, REFUND_RATE: half), so nothing can be bought to be sold.
"""
from __future__ import annotations

from dataclasses import dataclass

from .galaxy import ring_of
from .ships import MUNITIONS, PARTS
from .tech import ADVANCED_RANKS, COMBAT, DEFENSE, LEVELS_PER_RANK, max_level, upgrade_cost

RINGS = (3, 6)                 # the ring each rank is first sold in
COSTS = (2, 4)                 # points
DISCOUNT = 0.15                # off, a rank
ROMAN = ("", "I", "II")


@dataclass(frozen=True)
class Branch:
    key: str
    name: str
    points: str                # what it costs (store.POINTS)
    helps: str


BRANCHES = {b.key: b for b in (
    Branch(DEFENSE, "Advanced Defense", "diplomacy", "shields"),
    Branch(COMBAT, "Advanced Combat", "combat", "weapons"),
)}


def clean(raw) -> dict[str, int]:
    """{branch: rank} from a pilot's file."""
    raw = raw if isinstance(raw, dict) else {}
    return {k: v for k in BRANCHES
            if isinstance(v := raw.get(k), int) and not isinstance(v, bool)
            and 1 <= v <= ADVANCED_RANKS}


def _rank(st, branch: str) -> int:
    return st.advanced.get(branch, 0) if st is not None and branch else 0


def top(st, part: int, stat: int, base: bool = False) -> int:
    """The highest level this pilot can take `stat` of a part to."""
    return max_level(stat, base, LEVELS_PER_RANK * _rank(st, PARTS[part].tech.BRANCH))


def _off(price: int, rank: int) -> int:
    return max(1, round(price * (1.0 - DISCOUNT * rank))) if rank else price


def upgrade_price(st, part: int, level: int) -> int:
    return _off(upgrade_cost(PARTS[part].cost, level), _rank(st, PARTS[part].tech.BRANCH))


def part_price(st, part: int) -> int:
    """What a part costs this pilot (weapons themselves: the full price)."""
    b = PARTS[part].tech.BRANCH
    return _off(PARTS[part].cost, _rank(st, b) if b == DEFENSE else 0)


def item_price(st, item) -> int:
    """What an item (ships.Item) costs this pilot."""
    return _off(item.price, _rank(st, COMBAT) if item.id in MUNITIONS else 0)


def blocked(st, branch: str, ring: int) -> str:
    """Why the next rank cannot be bought here ('' if it can)."""
    b, rank = BRANCHES[branch], _rank(st, branch) + 1
    if rank > ADVANCED_RANKS:
        return "Nothing more to learn."
    if ring < RINGS[rank - 1]:
        return f"Taught from ring {RINGS[rank - 1]} outward."
    need = COSTS[rank - 1]
    if st.points[b.points] < need:
        return f"Needs {need} {b.points} points."
    return ""


def unlock(sim, pid: int, branch: str) -> str:
    """Buy the next rank where the pilot is docked. The panel's note."""
    st, s = sim.players[pid], sim.ships.get(pid)
    if s is None or s.docked is None:
        return "!Not docked."
    why = blocked(st, branch, ring_of(s.sx, s.sy))
    if why:
        return "!" + why
    b, rank = BRANCHES[branch], _rank(st, branch) + 1
    st.points[b.points] -= COSTS[rank - 1]
    st.advanced[branch] = rank
    st.record_dirty = st.catalog_dirty = True        # (the shipyard's prices)
    return f"{b.name} {ROMAN[rank]}: +{LEVELS_PER_RANK} levels for {b.helps}."


__all__ = ["BRANCHES", "COSTS", "DISCOUNT", "RINGS", "ROMAN", "blocked", "clean", "item_price",
           "part_price", "ring_of", "top", "unlock", "upgrade_price"]
