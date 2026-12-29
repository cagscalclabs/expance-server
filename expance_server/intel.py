"""Scanning a locked ship ([math]): its shields, and where every module sits and
what state it is in.

A scan is a roll against the other ship's sensors:

    d20 + reading(scanner)  against  DC + guard(target)

`reading` counts sensor arrays and their Intel levels, `guard` arrays and their
Intel resist levels, both at the power the sensors get. A 20 always gets through,
a 1 never. A scan that fails turns the target on the scanner; one that succeeds
may still be noticed (NOTICED). What was read stays readable, and up to date,
while the ship is about: [math] opens it (panel INTEL).

A pilot cannot be made to fight: one who notices is told who it was, sees them
as hostile for FOE_MEMORY (with PvP on) and may attack them meanwhile without it
counting as unprovoked (pvp.py). Allies and sparring partners do not mind.
"""
from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

from . import cloak as CL
from . import protocol as P
from .clock import TICK_RATE, ticks
from .ships import ALLOYS, FRAMES, NSECT, PARTS, SECTION_NAMES, SHIELDS, PartId
from .tech import STATS, StatId
from .temper import group

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Ship, Sim

DC = 10
ARRAY = 2                      # what the best array is worth, plus its levels ...
MORE = 1                       # ... and each further one
BOSS_GUARD = 5                 # a boss's, on top
LEVEL_GUARD, LEVEL_GUARD_MAX = 2.0, 4     # a hostile's, for each level above a plain one's
NOTICED = 0.25                 # the chance that a scan that worked is noticed
RANGE = 100_000.0              # m
AGAIN_TICKS = ticks(20)        # after a failure, before the same ship can be scanned again


def _strength(s: Ship, stat: int) -> float:
    arrays = sorted(((ARRAY + s.design.level(m.section, m.slot, stat)) * m.efficiency
                     for m in s.hull.working(PartId.SENSOR)), reverse=True)
    return (arrays[0] + MORE * (len(arrays) - 1)) * s.eff(P.System.SENSORS) if arrays else 0.0


def reading(s: Ship) -> int:
    return round(_strength(s, StatId.INTEL))


def guard(t: Ship) -> int:
    k = _strength(t, StatId.RESIST)
    if t.boss is not None:
        k += BOSS_GUARD
    elif t.kind == P.ContactKind.HOSTILE:
        k += max(0.0, min(LEVEL_GUARD_MAX, LEVEL_GUARD * (t.level - 1.0)))
    return round(k)


def odds(s: Ship, t: Ship) -> float:
    """The chance that s's scan of t works."""
    return max(1, min(19, 21 - (DC + guard(t) - reading(s)))) / 20


class Intel:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self.known: dict[int, set[int]] = {}               # pilot -> the ships they have read
        self.retry: dict[tuple[int, int], int] = {}        # (pilot, ship) -> tick
        self.caught: dict[tuple[int, int], int] = {}       # (pilot, who scanned them) -> tick
        self.open: dict[int, int] = {}                     # pilot -> the ship on their screen
        self._shown: dict[int, bytes] = {}

    def _say(self, pid: int, text: str, channel: int = P.Channel.SYSTEM) -> None:
        self.sim.send(pid, P.Msg(channel, text))

    def _there(self, s: Ship, t: Ship | None) -> bool:
        return t is not None and t.in_space and self.sim.near(s, t.sx, t.sy)

    # ---- [math]
    def press(self, pid: int) -> P.Panel | None:
        """Scan the locked ship, or show what is known of it."""
        from . import panel as PN
        sim = self.sim
        s = sim.ships.get(pid)
        if s is None or s.destroyed:
            return None
        t = sim.ships.get(s.target)
        if s.target == 0 or not self._there(s, t) or not CL.sees(s, t):
            self._say(pid, "Scan: lock a ship first.")
        elif t.kind == P.ContactKind.STARBASE:
            self._say(pid, "Scan: only ships can be read.")
        elif t.id in self.known.get(pid, ()):
            ui = PN._ui(sim, pid)
            ui.panel, ui.tab, ui.sel = P.PanelId.INTEL, 0, 0
            self.open[pid] = t.id
            return PN.build(sim, pid)
        elif s.docked is not None:
            self._say(pid, "Scan: not while docked.")
        elif s.eff(P.System.SENSORS) <= 0:
            self._say(pid, "Scan: the sensors have no power.")
        elif sim.dist(s, t) > RANGE:
            self._say(pid, f"Scan: get within {RANGE / 1000:.0f} km of {t.name}.")
        elif (left := self.retry.get((pid, t.id), 0) - sim.ticks) > 0:
            self._say(pid, f"Scan: {t.name} is on guard. Again in {left // TICK_RATE + 1} s.")
        else:
            self._roll(s, t)
        return None

    def _roll(self, s: Ship, t: Ship) -> None:
        rng = self.sim.rng
        d, plus, against = rng.randint(1, 20), reading(s), DC + guard(t)
        won = d == 20 or d > 1 and d + plus >= against
        friend = t.ally == s.id or bool(s.spar) and s.spar == t.id
        how = f"{d}+{plus} against {against}"
        if won or friend:
            self.known.setdefault(s.id, set()).add(t.id)
            self._say(s.id, f"Scan of {t.name}: {how}. [math] shows it.")
            if not friend and rng.random() < NOTICED:
                self._notice(s, t, "It noticed")
            return
        self.retry[(s.id, t.id)] = self.sim.ticks + AGAIN_TICKS
        self._say(s.id, f"Scan of {t.name} failed: {how}.")
        self._notice(s, t, "It caught you")

    def _notice(self, s: Ship, t: Ship, what: str) -> None:
        """t knows that s has scanned it, and does not like it."""
        sim = self.sim
        if t.is_player:
            self.caught[(t.id, s.id)] = sim.ticks
            who = s.name if CL.sees(t, s) else "A hidden ship"
            self._say(t.id, f"ALERT: {who} has scanned your ship.", P.Channel.ALERT)
            self._say(s.id, f"{t.name} knows that you scanned them.", P.Channel.ALERT)
            return
        if s.id in t.hostile:
            return                                         # (it was already)
        sim.treaties.provoked(s.id, t)                     # (a swarm that held its fire)
        sim.tempers.let_go.pop((s.id, group(t)), None)
        sim._vex_turn_hostile(t, s, alert=False)
        if s.id in t.hostile:
            self._say(s.id, f"{what}: {t.name} turns hostile!", P.Channel.ALERT)

    def resents(self, pid: int, by: int) -> bool:
        """Has this pilot lately noticed a scan by that one?"""
        from .sim import FOE_MEMORY
        at = self.caught.get((pid, by))
        return at is not None and self.sim.ticks - at <= FOE_MEMORY

    # ---- once a second
    def step(self) -> None:
        sim = self.sim
        for pid, ids in list(self.known.items()):
            s = sim.ships.get(pid)
            ids &= {i for i in ids if s is not None and self._there(s, sim.ships.get(i))}
            if not ids:
                del self.known[pid]
        self.retry = {k: at for k, at in self.retry.items() if at > sim.ticks}
        for pid in list(self.open):
            self._push(pid)

    def _push(self, pid: int) -> None:
        """Keep an open scan up to date."""
        from . import panel as PN
        st = self.sim.players.get(pid)
        if st is None or st.ui is None or st.ui.panel != P.PanelId.INTEL or pid not in self.sim.ships:
            self.open.pop(pid, None)
            self._shown.pop(pid, None)
            return
        msg = PN.build(self.sim, pid)
        now = P.encode(msg)
        if self._shown.get(pid) != now:
            self._shown[pid] = now
            self.sim.send(pid, msg)

    def left(self, pid: int) -> None:
        """A pilot signs off (ids are used again: nothing of theirs may stay)."""
        for d in (self.known, self.open, self._shown):
            d.pop(pid, None)
        for ids in self.known.values():
            ids.discard(pid)
        self.retry = {k: v for k, v in self.retry.items() if pid not in k}
        self.caught = {k: v for k, v in self.caught.items() if pid not in k}

    # ---- the screen (panel.build)
    def read(self, pid: int) -> Ship | None:
        """The ship on the pilot's screen, as long as they can read it."""
        s, t = self.sim.ships.get(pid), self.sim.ships.get(self.open.get(pid, 0))
        return t if s is not None and t is not None and t.id in self.known.get(pid, ()) \
            and self._there(s, t) and CL.sees(s, t) else None

    def header(self, pid: int) -> tuple[str, str, str]:
        """(title, corner, info)"""
        t = self.read(pid)
        if t is None:
            return "Scan", "", ""
        d = self.sim.dist(self.sim.ships[pid], t)
        return (f"Scan: {t.name}", f"{d / 1000:.1f} km",
                f"Hull {round(100 * t.hull.integrity)}%  "
                f"Shields {round(t.shield)}/{round(self.sim.shield_max(t))}")


def rows(t: Ship | None) -> list[tuple[str, str, str]]:
    """(kind, cells, detail) of each row; kind: head, ok, warn or lost."""
    if t is None:
        return [("head", "The contact is lost.", "")]
    h, d = t.hull, t.design
    out = [("head", f"{FRAMES[d.frame].name}||{ALLOYS[d.hull_alloy].name.lower()} hull", "")]
    most = t.facet_max()
    guns = {(w.section, w.slot): w for w in t.weapons}
    had = {m.section for m in h.modules if m.part in SHIELDS}
    for sec in range(NSECT):
        x = h.sections[sec]
        shield = f"shield {round(100 * t.facets.get(sec, 0.0) / most[sec])}%" if most.get(sec) else \
            "shield down" if sec in had else "no shield"
        out.append(("head", f"{SECTION_NAMES[sec].capitalize()}|{shield}|"
                            f"hull {round(100 * max(0.0, x.structure) / x.max_structure)}%", ""))
        for s, slot, part in d.parts():
            if s != sec:
                continue
            m = h.module_at(sec, slot)
            kind, state = _state(x, m, part.id)
            more = ", ".join(f"{STATS[k].name} {n}" for k, n in sorted(d.levels(sec, slot).items()))
            text = f"Upgrades: {more}." if more else "No upgrades."
            w = guns.get((sec, slot))
            if w is not None and w.ammo is not None:
                text = f"{w.mag} round{'' if w.mag == 1 else 's'} ready. {text}"
            out.append((kind, f"{part.name}|{state}|{ALLOYS[d.alloy(sec, slot)].name.lower()}",
                        "|".join(textwrap.wrap(text, 39)[:2])))
    return out


def _state(x, m, part: int) -> tuple[str, str]:
    if m is None:                                          # (armor, and what cannot be hit)
        k = x.armor / x.max_armor if part == PartId.ARMOR and x.max_armor else 1.0
        return ("lost", "gone") if k <= 0 else ("warn" if k < 0.5 else "ok", f"{max(1, round(100 * k))}%")
    if not m.alive:
        return "lost", "destroyed"
    if m.scrambled > 0:
        return "warn", "scrambled"
    if m.off:
        return "warn", "switched off"
    if x.overheated:
        return "warn", "overheated"
    return "warn" if m.health < 0.5 else "ok", f"{max(1, round(100 * m.health))}%"


__all__ = ["DC", "Intel", "guard", "odds", "reading", "rows"]
