"""Where the pilot's missions want them to go: a line for the HUD (HINT) and
marks in the view, for the planet mission (cyan) and the patrol (yellow).

`Guide.step` works out once a second what each mission needs next; `marks`
looks up where that is now, for every view."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import cloak as CL
from . import errands as ER
from . import gas as GA
from . import protocol as P
from . import vec as V
from .galaxy import LS
from .protocol import BodyKind, Color, ContactKind
from .ships import ITEMS

if TYPE_CHECKING:
    from .sim import PlayerState, Ship, Sim

HINT_LEN = 38                  # characters across the calculator's screen
NONE = 0xFF


@dataclass(frozen=True)
class Aim:
    """What to do next, and the place (a body of a sector) or ship it is at."""
    text: str
    sx: int = 0
    sy: int = 0
    body: int = NONE
    ship: int = 0
    arrival: bool = False      # mark the body's arrival point, where a post is
    there: bool = False        # the pilot is where they should be: nothing to point at


def far(d: float) -> str:
    if d >= 100 * LS:
        return f"{d / LS:,.0f} ls"
    if d >= 0.1 * LS:
        return f"{d / LS:.1f} ls"
    return f"{max(1.0, d / 1000):,.0f} km"


class Guide:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self._sent: dict[int, P.Hint] = {}

    def left(self, pid: int) -> None:
        self.sim.aims.pop(pid, None)
        self._sent.pop(pid, None)

    def step(self) -> None:
        """Once a second."""
        for pid, st in self.sim.players.items():
            s, aims = self.sim.ships.get(pid), []
            if s is not None and not s.destroyed and st.practice is None:
                if st.errand is not None:
                    aims.append((Color.CYAN, self.errand(pid, s, st.errand)))
                if st.mission is not None:
                    aims.append((Color.YELLOW, self.patrol(s, st)))
                sites = [x for x in self.sim.book.owned(st.name) if x.ship and not x.opened]
                sites.sort(key=lambda x: (x.sx, x.sy) != (s.sx, s.sy))   # (the hint is of the first: one here, if any)
                for stn in sites:                                        # their building sites: on no chart
                    aims.append((Color.GREEN, self.site(s, stn)))
            self.sim.aims[pid] = aims
            hint = P.Hint(0, 0, 0, NONE, 0, "")
            if aims:
                colour, a = aims[0]
                hint = P.Hint(int(colour), a.sx, a.sy, a.body, a.ship, a.text[:HINT_LEN])
            if self._sent.get(pid, P.Hint(0, 0, 0, NONE, 0, "")) != hint:
                self._sent[pid] = hint
                self.sim.send(pid, hint)

    def marks(self, s: Ship) -> list[tuple[int, V.Vec, float]]:
        """(colour, where from s, radius) of what to mark in s's view now."""
        sim, out = self.sim, []
        if s.docked is not None or s.destroyed:
            return out
        for colour, a in sim.aims.get(s.id, ()):
            if a.ship:
                o = sim.ships.get(a.ship)
                if o is not None and o.in_space and o.id != s.target and sim.near(s, o.sx, o.sy) and CL.sees(s, o):
                    out.append((colour, sim.rel(s, o), o.radius))
            elif a.body != NONE and not a.there:
                info = sim.galaxy.sector(a.sx, a.sy)
                b = info.bodies[a.body]
                spot = a.arrival or b.kind not in (BodyKind.PLANET, BodyKind.STAR)
                at = sim.body_arrival(info, a.body) if spot else sim.where(a.sx, a.sy)[a.body]
                out.append((colour, sim.rel_to(s, a.sx, a.sy, at), 0.0 if spot else b.radius))
        return out

    # ---------------------------------------------------------------- what is next
    def _to(self, s: Ship, e, body: int, text: str, tail: str = "", arrival: bool = False) -> Aim:
        """`text`, how far that is, `tail` (as much as fits)."""
        info = self.sim.galaxy.sector(e.sx, e.sy)
        b = info.bodies[body]
        if (s.sx, s.sy) != (e.sx, e.sy):
            text = f"Sector {e.sx},{e.sy}: {text}"[:HINT_LEN]
        else:
            at = self.sim.body_arrival(info, body) if arrival else self.sim.where(e.sx, e.sy)[body]
            text = f"{text}: {far(max(0.0, V.dist(s.pos, at) - (0.0 if arrival else b.radius)))}"
        if tail and len(text) + len(tail) + 2 <= HINT_LEN:
            text = f"{text}, {tail}"
        return Aim(text, e.sx, e.sy, body, arrival=arrival)

    def _seen(self, s: Ship, ids) -> Ship | None:
        """The nearest of these ships."""
        got = [o for i in ids if (o := self.sim.ships.get(i)) is not None and o.in_space]
        return min(got, key=lambda o: self.sim.dist(s, o), default=None)

    def _hostile(self, s: Ship, ok) -> Ship | None:
        """The nearest hostile that s's sensors show, of those that `ok` takes."""
        sim = self.sim
        reach = sim.detect_range(s)
        return min((o for o in sim.ships.values() if o.kind == ContactKind.HOSTILE and o.in_space
                    and not o.training and not o.ally and ok(o) and sim.dist(s, o) <= reach and CL.sees(s, o)),
                   key=lambda o: sim.dist(s, o), default=None)

    def site(self, s: Ship, stn) -> Aim:
        need = "moving in" if stn.moving else "being finished" if stn.done_at else f"{stn.steel_wanted()} steel to go"
        o = self.sim.ships.get(stn.ship)
        if (s.sx, s.sy) != (stn.sx, stn.sy) or o is None:
            return Aim(f"Sector {stn.sx},{stn.sy}: {stn.name}"[:HINT_LEN], stn.sx, stn.sy)
        text = f"{stn.name}: {far(self.sim.dist(s, o))}"
        return Aim(f"{text}, {need}" if len(text) + len(need) + 2 <= HINT_LEN else text, stn.sx, stn.sy, NONE, o.id)

    def patrol(self, s: Ship, st: PlayerState) -> Aim:
        m = st.mission
        e = _Place(*m.sector)
        info = self.sim.galaxy.sector(*m.sector)
        count = f"{m.progress}/{m.required}"
        o = self._hostile(s, lambda v: v.garrison == (*m.sector, m.body))
        name = _name(info, m.body)
        if o is not None:
            return Aim(f"Patrol: destroy the Vex, {count}", *m.sector, m.body, o.id)
        return self._to(s, e, m.body, f"Patrol: {name}", count, arrival=True)

    def errand(self, pid: int, s: Ship, e) -> Aim:
        sim, er = self.sim, self.sim.errands
        c = er.scenes.get(pid) or ER.Scene()
        here = (s.sx, s.sy) == (e.sx, e.sy)
        name = lambda i: _name(sim.galaxy.sector(e.sx, e.sy), i)      # noqa: E731
        goal = er.goal(s, e)
        clock = ER._clock(e.left) if e.limit and not (e.kind == "rescue" and e.stage) else ""
        at_goal = here and s.orbit is not None and s.orbit.body == goal

        def at(body: int, text: str, ship: int = 0) -> Aim:
            return Aim(text, e.sx, e.sy, body, ship, there=not ship)

        foe = self._seen(s, c.foes)
        prop = self._seen(s, (c.prop,))
        prey = self._seen(s, (c.prey,))
        if e.kind in ("collect", "supply"):
            have = s.cargo.get(e.item, 0)
            count = f"{min(have, e.n)}/{e.n}"
            goods = ITEMS[e.item].name if e.kind == "collect" else e.goods.capitalize()
            if have >= e.n:
                return self._to(s, e, e.giver, f"Orbit {name(e.giver)}", "deliver")
            if e.kind == "collect":
                if s.gas_from is not None and s.gas_from[0] == e.item:
                    what = "Hold full" if s.gas_full else "Stay here"
                    return at(s.gas_from[1], f"{what}: {goods} {count} kg")
                return self._to(s, e, goal, f"{goods} at {name(goal)}", count)
            if s.docked is not None:
                return at(goal, f"{goods}: {count} aboard")
            if goal == e.giver:                            # (nobody sells them in this sector)
                return at(goal, f"Buy {e.goods}: {count}")
            return self._to(s, e, goal, f"{goods} at {name(goal)}", count)
        if e.kind in ("freight", "courier"):
            return self._to(s, e, goal, f"Orbit {name(goal)}", clock)
        if e.kind in ("race", "tour"):
            return self._to(s, e, goal, f"Fly to {name(goal)}", clock or f"{len(e.stops)} to go")
        if e.kind in ("survey", "recon", "star"):
            count = f"{int(e.done)}/{e.n} s"
            if e.kind == "survey":
                return at(goal, f"Survey {name(goal)}: {count}") if at_goal else \
                    self._to(s, e, goal, f"Orbit {name(goal)}")
            if e.kind == "star":
                d = V.dist(s.pos, sim.where(e.sx, e.sy)[goal]) if here else math.inf
                return at(goal, f"Hold this close: {count}") if d <= e.reach and not s.warp else \
                    self._to(s, e, goal, f"{name(goal)}, to {round(e.reach / LS)} ls")
            if here and not s.warp and V.dist(s.pos, sim.body_arrival(sim.galaxy.sector(e.sx, e.sy), goal)) <= ER.RECON_R:
                return at(goal, f"Do not fire: {count}")
            return self._to(s, e, goal, f"Post at {name(goal)}", arrival=True)
        if e.kind == "hunt":
            count = f"{int(e.done)}/{e.n}"
            o = self._hostile(s, lambda v: (v.sx, v.sy) == (e.sx, e.sy))
            if o is not None:
                return at(goal, f"Destroy the {er.foe(e)}: {count}", o.id)
            return self._to(s, e, goal, f"{er.foe(e)} at {name(goal)}", count, arrival=True)
        if e.kind == "bounty":
            return at(goal, f"Destroy {e.who}", prey.id) if prey is not None else \
                self._to(s, e, goal, f"{e.who} at {name(goal)}")
        if e.kind == "strike":
            return at(goal, "Destroy the hauler", prey.id) if prey is not None else \
                self._to(s, e, goal, f"Hauler at {name(goal)}")
        if e.kind == "defend":
            wave = f"Wave {min(ER.WAVES, e.stage + 1)}/{ER.WAVES}"
            if foe is not None:
                return at(goal, f"{wave}: {len(c.foes)} left", foe.id)
            if c.wait > 0:
                return at(goal, f"{wave} in {math.ceil(c.wait)} s: stay here")
            return self._to(s, e, goal, f"Raid: back to {name(goal)}")
        if e.kind == "escort":
            return at(goal, f"Cover {e.who}: {len(c.foes)} left", foe.id) if foe is not None else \
                self._to(s, e, goal, f"Escort to {name(goal)}")
        # rescue, salvage
        if e.stage:
            return self._to(s, e, goal, f"Orbit {name(goal)}", "deliver")
        what = e.who if e.kind == "rescue" else "the wreck"
        if prop is not None:
            if c.wait:
                return at(goal, "Taking aboard: stay close", prop.id)
            return at(goal, f"Get within 3 km of {what} {clock}".rstrip(), prop.id)
        return self._to(s, e, goal, f"{what[:1].upper()}{what[1:]} at {name(goal)}", clock)


@dataclass(frozen=True)
class _Place:
    sx: int
    sy: int


def _name(info, i: int) -> str:
    from .sim import body_name
    return body_name(info, i)[:14]


__all__ = ["Aim", "Guide", "HINT_LEN", "far"]
