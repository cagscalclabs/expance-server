"""Moving charge between a ship's shield facets by hand (ACTIONs 18 and 19, 1.33).

Each section with a working emitter is a facet with a charge of its own
(Ship.facets), up to what its emitters hold (Ship.facet_max). Charge is only
moved, never made, and no facet takes more than it holds.

* Equalize: all of it is shared out equally; what a small facet cannot hold
  goes to the others.
* To the attackers: the facets hit in the last HIT_MEMORY are filled from
  those that were not, which give in proportion to what they have, and no more
  than is needed.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from . import protocol as P
from .clock import ticks
from .protocol import Channel
from .ships import SECTION_NAMES

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim

HIT_MEMORY = ticks(5.0)        # a facet is under attack this long after a hit


def share(total: float, room: dict[int, float]) -> dict[int, float]:
    """`total` in equal parts, none larger than its `room`."""
    out: dict[int, float] = {}
    left = sorted(room, key=lambda k: room[k])      # (the smallest fill up first)
    while left:
        k = left[0]
        out[k] = min(room[k], total / len(left))
        total -= out[k]
        left.pop(0)
    return out


def attacked(sim: Sim, s: Ship) -> set[int]:
    return {k for k, t in s.facet_hit.items() if sim.ticks - t <= HIT_MEMORY}


def order(sim: Sim, s: Ship, to_attackers: bool) -> None:
    """The pilot's order; a MESSAGE says what came of it."""
    def say(text: str) -> None:
        sim.send(s.id, P.Msg(Channel.SYSTEM, text))
    room = s.facet_max()
    have = {k: min(room[k], s.facets.get(k, 0.0)) for k in room}
    if sum(have.values()) <= 0:
        return say("Shields: no charge to move.")
    if len(room) < 2:
        return say("Shields: one section only, nothing to move.")
    if not to_attackers:
        s.facets = share(sum(have.values()), room)
        return say("Shields equalized.")
    hit = attacked(sim, s) & set(room)
    if not hit:
        return say("Shields: no side is under attack.")
    spare = sum(v for k, v in have.items() if k not in hit)
    moved = min(spare, sum(room[k] - have[k] for k in hit))
    names = ", ".join(SECTION_NAMES[k].lower() for k in sorted(hit))
    if moved <= 0:
        return say(f"Shields: nothing more to send to {names}.")
    s.facets = {k: v * (1.0 - moved / spare) for k, v in have.items() if k not in hit}
    s.facets.update(share(sum(have[k] for k in hit) + moved, {k: room[k] for k in hit}))
    say(f"Shields to {names}.")
