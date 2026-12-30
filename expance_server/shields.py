"""Moving charge between a ship's shield facets (ACTIONs 18 and 19, 1.33).

Each section with a working emitter is a facet with a charge of its own
(Ship.facets), up to what its emitters hold (Ship.facet_max). Charge is only
moved, never made, and no facet takes more than it holds.

* Equalize: all of it is shared out equally, at once; what a small facet
  cannot hold goes to the others.
* Face the locked ships: from then on (Ship.shield_face) charge flows to the
  facets that face them, hit or not, from the others, which give in
  proportion to what they have and no more than is needed. Which facet that
  is depends on the emitters fitted: the one that would take a shot from there
  (Ship.facet_for). It follows as ship and targets turn, at FLOW of the ship's
  whole pool a second, so a fast flanker can get ahead of it. Equalizing or
  docking ends it.
* Overcharge: a facet that faces a locked ship takes up to OVER times what its
  emitters hold. Each % over 100 heats its section by OVER_HEAT a second; past
  combat.HEAT_LIMIT that burns the structure, and the emitter there fails and
  its charge with it. One that no longer faces a target sheds what is over.
* A pilots' station does it by itself (station): while attackers are about the
  charge flows to the facets that face them, at the same FLOW, and with none it
  evens out. It never overcharges.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from . import actions as A
from . import protocol as P
from . import vec as V
from .clock import ticks
from .protocol import Channel
from .ships import SECTION_NAMES

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim

FLOW = 0.5          # of the ship's whole pool, a second
OVER = 2.0          # x its capacity: the most a facet that faces a target takes
OVER_HEAT = 0.25    # heat a second in its section, for each % over 100
WARN_HEAT = 70.0    # the pilot is told once a section it heats is this hot ...
WARN_GAP = ticks(15.0)      # ... and at most this often
REACH = 30_000.0    # m: a station's shields turn to attackers this close (as far as a ship is locked)
KEEP = 0.1          # a target's facet changes once another faces it this much better (cosine)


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


def limits(s: Ship, room: dict[int, float]) -> dict[int, float]:
    """What each facet may charge to now."""
    front = set(s.facing.values()) if s.shield_face and len(room) > 1 else ()
    return {k: v * OVER if k in front else v for k, v in room.items()}


def held(s: Ship, room: dict[int, float]) -> dict[int, float]:
    """What each facet has, as far as its emitters can hold it."""
    k = OVER if s.shield_face else 1.0
    return {sec: min(m * k, s.facets.get(sec, 0.0)) for sec, m in room.items()}


def facing(sim: Sim, s: Ship, room: dict[int, float], ships: Iterable[Ship] | None = None) -> set[int]:
    """The facets that face `ships` (None: those s has locked)."""
    was, s.facing = s.facing, {}
    for t in sim.locks(s) if ships is None else ships:
        if not room or t.destroyed or not sim._in_sight(s, t):
            continue
        way = s.frame.to_body(V.norm(sim.rel(s, t)))
        k = s.facet_for(way, room)
        old = was.get(t.id)
        if old in room and V.dot(A.SECTION_AXES[k], way) < V.dot(A.SECTION_AXES[old], way) + KEEP:
            k = old
        if k in room:
            s.facing[t.id] = k
    return set(s.facing.values())


def _wanted(have: dict[int, float], room: dict[int, float], front: set[int], over: float = OVER) -> dict[int, float]:
    """The charge with the facets in `front` as full as it makes them, up to
    `over`; none of the others keeps more than it holds."""
    total = sum(have.values())
    if not front:
        out = {k: min(room[k], v) for k, v in have.items()}
        more = share(total - sum(out.values()), {k: room[k] - out[k] for k in room})
        return {k: out[k] + more[k] for k in room}
    out = share(total, {k: room[k] * over for k in front})
    spare = sum(v for k, v in have.items() if k not in front)
    keep = max(0.0, total - sum(out.values())) / spare if spare > 0 else 0.0
    out.update({k: min(room[k], v * keep) for k, v in have.items() if k not in front})
    return out


def _flow(sim: Sim, s: Ship, room: dict[int, float], have: dict[int, float], want: dict[int, float]) -> None:
    """One step from `have` toward `want`."""
    moving = max(sum(max(0.0, want[k] - have[k]) for k in room), sum(max(0.0, have[k] - want[k]) for k in room))
    if moving > 1e-6:
        part = min(1.0, FLOW * sum(room.values()) * sim.dt / moving)
        s.facets = {k: have[k] + (want[k] - have[k]) * part for k in room}


def station(sim: Sim, s: Ship, foes: Iterable[Ship]) -> None:
    """Every step of a pilots' station: its charge flows to the facets that face
    its attackers, or evens out."""
    room = s.facet_max()
    if len(room) < 2 or s.blackout:
        s.facing = {}
        return
    front = facing(sim, s, room, [t for t in foes if sim.near(s, t.sx, t.sy) and sim.dist(s, t) <= REACH])
    have = held(s, room)
    _flow(sim, s, room, have, _wanted(have, room, front, 1.0) if front else share(sum(have.values()), room))


def step(sim: Sim, s: Ship) -> None:
    """Every step: the charge flows to the facets that face the locked ships."""
    if not s.shield_face:
        return
    if s.docked is not None:
        s.shield_face, s.facing = False, {}
        return
    room = s.facet_max()
    front = facing(sim, s, room)
    if not room or s.blackout:
        return
    if len(room) < 2:                 # (the others are lost: it holds what it can)
        front = set()
    have = held(s, room)
    _flow(sim, s, room, have, _wanted(have, room, front))
    _heat(sim, s, room)


def _heat(sim: Sim, s: Ship, room: dict[int, float]) -> None:
    """What a facet has over 100 % heats its section."""
    for k, m in room.items():
        over = 100.0 * (s.facets.get(k, 0.0) / m - 1.0)
        if over <= 1e-6:
            continue
        s.hull.add_heat(k, over * OVER_HEAT * sim.dt)
        if s.hull.sections[k].heat >= WARN_HEAT and sim.ticks - s.over_warned >= WARN_GAP:
            s.over_warned = sim.ticks
            sim.send(s.id, P.Msg(Channel.ALERT, f"Heat: {SECTION_NAMES[k].lower()} shield overcharged. ( eases it."))


def order(sim: Sim, s: Ship, face: bool) -> None:
    """The pilot's order; a MESSAGE says what came of it."""
    def say(text: str) -> None:
        sim.send(s.id, P.Msg(Channel.SYSTEM, text))
    room = s.facet_max()
    charge = held(s, room)
    if not face:
        s.shield_face, s.facing = False, {}
    if not room:
        return say("Shields: no working emitter.")
    if len(room) < 2:
        return say("Shields: one section only, nothing to move.")
    if not face:
        total = sum(charge.values())
        if total <= 0:
            return say("Shields: no charge to move.")
        s.facets = share(total, room)
        return say("Shields equalized.")
    if s.docked is not None:
        return say("Shields: not while docked.")
    s.shield_face = True
    front = facing(sim, s, room)
    if not front:
        return say("Shields: will face the next ship you lock.")
    say(f"Shields facing targets: {', '.join(SECTION_NAMES[k].lower() for k in sorted(front))}.")
