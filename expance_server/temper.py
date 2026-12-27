"""How a pilot's name goes before them: what hostiles are out for when they fight one.

The points a pilot has in hand (PlayerState.points) weigh against each other,
diplomacy a little heavier (WEIGHT). Whichever way they lean, the further the
likelier (chance), a fight is one of these from its first shot:

* SPARE (diplomacy): shots go for the pilot's weapons and shields and keep off the
  bridge. Once the ship cannot fight, or would not take much more (beaten), they
  break off, move away and leave it alone for SPARED_TICKS.
* KILL (combat): shots go for the bridge and the reactors, or where the hull is weakest.
* else as ever: whatever they happen to hit, to the end. (A boss with an aim of its own,
  Boss.aim, goes for that unless it is out to spare.)

One roll holds for all the hostiles of a sector (group), so that no ship finishes
what the others leave. It is made anew once the fight is MEMORY_TICKS over. A
pilot who shoots at those who let them go has a new fight, and a new roll. The
Time-shifters care for nobody's name, and drones and tests are left out.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import protocol as P
from . import vec as V
from .clock import ticks
from .ships import GENERATORS, NSECT, SHIELDS, WEAPON_PARTS, PartId

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim

WEIGHT = 1.25                  # a diplomacy point, in combat points
HALF = 4.0                     # a lean of this many points: an even chance
CHANCE_MAX = 0.9
SPARE, KILL, PLAIN = "spare", "kill", ""
MEMORY_TICKS = ticks(60)
SPARED_TICKS = ticks(300)
GRACE_TICKS = ticks(4)         # shots still in the air when they broke off are no new attack
AWAY_TICKS = ticks(40)
HULL_LOW, KEEL_LOW, BRIDGE_LOW = 0.35, 0.5, 0.5      # beaten: any of these left, or ...
SHIELD_LOW = 0.25              # ... no weapon, and no more shield than this
EXPOSED = 0.25                 # a section is in the line of fire: the cosine off its axis

GUNS = frozenset(WEAPON_PARTS) | frozenset(SHIELDS)
VITALS = frozenset({PartId.BRIDGE, *GENERATORS})


@dataclass
class Mood:
    aim: str
    at: int                    # tick it last mattered
    hurt: bool = False         # they have hit the pilot


def lean(points: dict[str, int]) -> float:
    """> 0: a diplomat, < 0: a fighter."""
    return WEIGHT * points.get("diplomacy", 0) - points.get("combat", 0)


def chance(points: dict[str, int]) -> float:
    """That a fight is SPARE (lean > 0) or KILL (lean < 0)."""
    x = abs(lean(points))
    return min(CHANCE_MAX, x / (x + HALF))


def group(v: Ship) -> str:
    """Those who share a mood: a sector's hostiles, and the Ghosts."""
    from .wake import GHOST
    if v.clan == GHOST:
        return GHOST
    sx, sy = v.post[:2] if v.post else (v.sx, v.sy)
    return f"{sx},{sy}"


def cares(v: Ship) -> bool:
    from .endgame import SHIFTER
    return v.kind == P.ContactKind.HOSTILE and v.clan != SHIFTER and not (
        v.training or v.practice or v.ally or v.drill or v.raid)


def beaten(p: Ship) -> bool:
    """Can the ship not fight any more, or not take much more?"""
    h = p.hull
    if h.integrity <= HULL_LOW or h.keel <= h.max_keel * KEEL_LOW:
        return True
    bridges = h.by_part.get(PartId.BRIDGE, ())
    if bridges and max(m.health for m in bridges) <= BRIDGE_LOW:
        return True
    return bool(p.weapons) and not any(h.modules[w.module_index].alive for w in p.weapons) \
        and p.shield <= h.stats.shields * SHIELD_LOW


class Tempers:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self.moods: dict[tuple[int, str], Mood] = {}
        self.let_go: dict[tuple[int, str], int] = {}       # (pilot, group) -> tick they broke off

    def mood(self, v: Ship, pid: int) -> Mood | None:
        """What v's side is out for with this pilot (rolled when a fight begins)."""
        st = self.sim.players.get(pid)
        if st is None or not cares(v):
            return None
        key, now = (pid, group(v)), self.sim.ticks
        m = self.moods.get(key)
        if m is None or now - m.at > MEMORY_TICKS:
            aim, odds = PLAIN, chance(st.points)
            if odds and self.sim.rng.random() < odds:
                aim = SPARE if lean(st.points) > 0 else KILL
            m = self.moods[key] = Mood(aim, now)
        m.at = now
        return m

    # ---- where they shoot (Sim.damage)
    def aimed(self, v: Ship | None, p: Ship, body: V.Vec, sec: int) -> tuple[int, frozenset, bool]:
        """(the section a shot from body direction `body` hits, the parts it goes for there,
        does it keep off the bridge) instead of plain `sec`."""
        m = self.mood(v, p.id) if v is not None and p.is_player else None
        if m is None:
            return sec, frozenset(), False
        m.hurt = True
        goal = v.boss.aim if v.boss is not None and m.aim != SPARE else frozenset()
        if m.aim == PLAIN and not goal:
            return sec, frozenset(), False
        from .actions import SECTION_AXES
        h, way = p.hull, V.norm(body)
        open_ = [i for i in range(NSECT) if i == sec or V.dot(SECTION_AXES[i], way) >= EXPOSED]
        parts = GUNS if m.aim == SPARE else goal or VITALS

        def has(i: int, which) -> bool:
            return any(x.alive and x.part in which for x in h.in_section(i))
        if m.aim == SPARE:
            order = [i for i in open_ if has(i, GUNS)] or open_
            order = [i for i in order if not has(i, {PartId.BRIDGE})] or order
            best = sec if sec in order else order[0]
        else:
            order = [i for i in open_ if has(i, parts)]
            best = min(order or open_, key=lambda i: h.sections[i].structure + h.sections[i].armor)
        return best, parts, m.aim == SPARE or m.aim == PLAIN

    # ---- when they stop
    def relents(self, v: Ship, p: Ship) -> bool:
        """v fights p: do they leave it at that now? (Then they have turned away.)"""
        m = self.mood(v, p.id) if p.is_player else None
        if m is None or m.aim != SPARE or not m.hurt or not beaten(p):
            return False
        self.abandon(v, p)
        self.sim.send(p.id, P.Msg(P.Channel.ALERT, f"{v.name}: enough. Your ship is beaten, not destroyed. "
                                              "They break off."))
        return True

    def abandon(self, v: Ship, p: Ship) -> None:
        """v and its side turn away from p, and leave them alone for SPARED_TICKS."""
        key = (p.id, group(v))
        self.let_go[key] = self.sim.ticks
        self.moods.pop(key, None)
        for o in list(self.sim.ships.values()):
            if cares(o) and group(o) == key[1] and (p.id in o.hostile or o.focus == p.id):
                self._leave(o, p)

    def _leave(self, o: Ship, p: Ship) -> None:
        from .sim import AI_WITHDRAW
        o.hostile.discard(p.id)
        o.target = o.focus = 0
        o.ai_dir = V.norm(self.sim.rel(p, o), o.frame.fwd)
        o.ai, o.ai_t = AI_WITHDRAW, AWAY_TICKS

    def spared(self, pid: int, where: str) -> bool:
        """Do those of this group leave the pilot alone, having let them go?"""
        at = self.let_go.get((pid, where))
        return at is not None and self.sim.ticks - at < SPARED_TICKS

    def provoked(self, pid: int, v: Ship) -> bool:
        """The pilot has hit v. True: a shot from before v's side broke off, never mind it."""
        key = (pid, group(v))
        at = self.let_go.get(key)
        if at is not None and self.sim.ticks - at < GRACE_TICKS:
            return True
        self.let_go.pop(key, None)
        return False

    def forget(self, pid: int) -> None:
        for d in (self.moods, self.let_go):
            for k in [k for k in d if k[0] == pid]:
                del d[k]


__all__ = ["KILL", "Mood", "PLAIN", "SPARE", "Tempers", "beaten", "cares", "chance", "group", "lean"]
