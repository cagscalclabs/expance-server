"""Advanced Defense I / II and Advanced Combat I / II: bought once and for
good with a pilot's points (store.POINTS) while docked at any station, once they
have docked far enough out (`reach`). Each gives

* LEVELS more upgrade levels to what the branch covers, on the pilot's ship
  and on the stations they upgrade (tech.max_level's `extra`): Defense the
  shield emitters and a sensor array's Intel resist, Combat every weapon and launcher and an array's Intel;
  (a torpedo tube's magazine: one more level a rank, tech.Launcher.most);
* lower prices: Defense for shield emitters and their upgrades, Combat for
  rounds and weapon upgrades.

A part says which branch it belongs to (Tech.BRANCH), a round by being a
munition. Prices never drop to what a station pays back for the same thing
(SELL_RATE, REFUND_RATE: half), so nothing can be bought to be sold.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from .galaxy import ring_of
from .ships import FRAMES, ITEM_PRINTS, MUNITIONS, OUTER_ITEMS, OUTER_PARTS, PARTS
from .tech import ADVANCED_RANKS, COMBAT, DEFENSE, LEVELS_PER_RANK, StatId, top_level, upgrade_cost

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
    Branch(DEFENSE, "Advanced Defense", "diplomacy", "shields + resist"),
    Branch(COMBAT, "Advanced Combat", "combat", "weapons + intel"),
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
    tech = PARTS[part].tech
    return top_level(tech, stat, base, _rank(st, tech.branch_of(stat)))


def over(part: int, stat: int, level: int, top_: int) -> int:
    """Credits back for the levels of a stat above `top_`."""
    return sum(upgrade_cost(PARTS[part].cost, n) for n in range(top_ + 1, level + 1))


def trim(st, design, kept) -> tuple:
    """A torpedo tube's magazine from before it had a limit (tech.Launcher.most)
    comes down to this pilot's: (design, kept, credits back)."""
    back, mag = 0, StatId.MAGAZINE
    for s, i, part in design.parts():
        lvl = design.level(s, i, mag)
        if lvl and part.tech.most and lvl > (most := top(st, part.id, mag)):
            back += over(part.id, mag, lvl, most)
            design = design.with_level(s, i, mag, most)
    out = []
    for k in kept:
        lv = dict(k.levels)
        if lv.get(mag) and PARTS[k.part].tech.most and lv[mag] > (most := top(st, k.part, mag)):
            back += over(k.part, mag, lv[mag], most)
            k = replace(k, levels=tuple(sorted({**lv, mag: most}.items())))
        out.append(k)
    return design, tuple(out), back


def _off(price: int, rank: int) -> int:
    return max(1, round(price * (1.0 - DISCOUNT * rank))) if rank else price


def upgrade_price(st, part: int, stat: int, level: int) -> int:
    return _off(upgrade_cost(PARTS[part].cost, level), _rank(st, PARTS[part].tech.branch_of(stat)))


def part_price(st, part: int) -> int:
    """What a part costs this pilot (weapons themselves: the full price)."""
    b = PARTS[part].tech.BRANCH
    return _off(PARTS[part].cost, _rank(st, b) if b == DEFENSE else 0)


def item_price(st, item) -> int:
    """What an item (ships.Item) costs this pilot."""
    return _off(item.price, _rank(st, COMBAT) if item.id in MUNITIONS else 0)


# ---- how far out a pilot has got: what is first sold in ring N is sold to them at
# every station, anywhere, from the first time they dock in ring N (or own a finished
# starbase there)
def sold(st, item) -> bool:
    """Do stations sell this item (ships.Item) to this pilot?"""
    if (k := ITEM_PRINTS.get(item.id)) is not None:
        return st is not None and (k in st.unlocked or st.shared is not None and k in st.shared.parts)
    return item.stocked or st is not None and st.reach >= OUTER_ITEMS.get(item.id, 1 << 30)


def opened(old: int, new: int) -> list[str]:
    """What getting from ring `old` to ring `new` opens."""
    from .ships import ITEMS
    got = [PARTS[p].name for p, r in OUTER_PARTS.items() if old < r <= new]
    got += [ITEMS[i].name for i, r in OUTER_ITEMS.items() if old < r <= new]
    from .stations import ADVANCED_RING
    if old < ADVANCED_RING <= new:
        got.append("Advanced starbases")
    return got + [f"Advanced training {ROMAN[k + 1]}" for k, r in enumerate(RINGS) if old < r <= new]


def reached(sim, pid: int, sx: int, sy: int) -> None:
    """The pilot is at a station in that sector, or owns one there."""
    st, ring = sim.players[pid], ring_of(sx, sy)
    if ring <= st.reach:
        return
    old = st.reach
    new, st.reach, st.record_dirty = opened(old, ring), ring, True
    if new:
        from .protocol import Channel, Msg
        sim.send(pid, Msg(Channel.SYSTEM, f"Ring {ring} reached. Every station has these for you now: "
                                          f"{', '.join(new)}."))
    heavy = [f.name for f in FRAMES.values() if f.player and old < f.ring <= ring]
    if heavy:
        from .protocol import Channel, Msg
        sim.send(pid, Msg(Channel.SYSTEM, f"The shipyards of Waypoints this far out also build the {' and the '.join(heavy)}."))


def blocked(st, branch: str, ring: int) -> str:
    """Why the next rank cannot be bought by a pilot who has got to `ring` ('' if it can)."""
    b, rank = BRANCHES[branch], _rank(st, branch) + 1
    if rank > ADVANCED_RANKS:
        return "Nothing more to learn."
    if ring < RINGS[rank - 1]:
        return f"Dock in ring {RINGS[rank - 1]} once to learn it."
    need = COSTS[rank - 1]
    if st.points[b.points] < need:
        return f"Needs {need} {b.points} points."
    return ""


def unlock(sim, pid: int, branch: str) -> str:
    """Buy the next rank where the pilot is docked. The panel's note."""
    st, s = sim.players[pid], sim.ships.get(pid)
    if s is None or s.docked is None:
        return "!Not docked."
    why = blocked(st, branch, max(st.reach, ring_of(s.sx, s.sy)))
    if why:
        return "!" + why
    b, rank = BRANCHES[branch], _rank(st, branch) + 1
    st.points[b.points] -= COSTS[rank - 1]
    st.advanced[branch] = rank
    st.record_dirty = st.catalog_dirty = True        # (the shipyard's prices)
    return f"{b.name} {ROMAN[rank]}: +{LEVELS_PER_RANK} levels for {b.helps}."


__all__ = ["BRANCHES", "COSTS", "DISCOUNT", "RINGS", "ROMAN", "blocked", "clean", "item_price",
           "opened", "part_price", "reached", "ring_of", "sold", "over", "top", "trim", "unlock", "upgrade_price"]
