"""Enough is enough: a pilot who keeps hunting the same weaker one is stopped.

Beating somebody is PvP. Destroying the same pilot KILLS times within DAY, a pilot with
no chance, is not: for BLOCK_S after that the hunter can neither lock them nor do them
any harm (the hits do nothing, sim.damage). Nothing else happens to the hunter.

What counts is only what cannot be mistaken (note()):

* the hunter began the fight (pvp.Duel), and hit them in it. Whoever shoots first,
  joins a fight that is on, or was caught scanning is fair game;
* nobody came to help the one destroyed: with others on both sides it is a battle;
* the hunter is at least RATIO times as strong (sensors.tech_level, as in "hostiles that
  outmatch you"), by the strongest ship they have flown in the last DAY: changing into a
  small one just for that is no way round it;
* no starbase of either is near: that is a raid, or its defense.

Several who hunt one pilot together are each counted, and each for themselves.

The block is no shield to shoot from (blocked()): while a fight lasts that the weaker one
began, or joined against the hunter, it is off. So it is once they are no longer that
much weaker. What an ally of the hunter does (treaty.py) is the hunter's doing.

Kept with the hunter (PlayerState.prey), by the callsign of the hunted; a new callsign
takes it along (GameServer.rename).
"""
from __future__ import annotations

import logging
from functools import lru_cache
from typing import TYPE_CHECKING

from . import protocol as P
from .clock import TICK_RATE, ticks
from .sensors import tech_level

if TYPE_CHECKING:                                   # pragma: no cover
    from .pvp import Duel
    from .sim import Ship, Sim

log = logging.getLogger("expance.fairplay")

DAY = 86400.0
KILLS = 3
BLOCK_S = 7 * DAY
RATIO = 2.0
BASE_R = 60_000.0              # m: a starbase this close has to do with the fight
SAMPLE_TICKS = ticks(60)       # the ship a pilot flies is noted this often
TELL_TICKS = ticks(5)
ENOUGH = "Target lock rejected. That's enough. Fight someone else."

_level = lru_cache(maxsize=512)(tech_level)


def clean(raw) -> dict[str, dict]:
    """{callsign: {"at": [unix times], "until": unix time}} from a pilot's file."""
    def num(v) -> bool:
        return type(v) in (int, float) and 0 <= v < 1e12
    return {k: {"at": [float(t) for t in v["at"]][-KILLS:], "until": float(v["until"])}
            for k, v in (raw.items() if isinstance(raw, dict) else ())
            if isinstance(v, dict) and isinstance(v.get("at"), list) and all(map(num, v["at"])) and num(v.get("until"))}


def clean_peak(raw) -> tuple[float, float]:
    """(level, unix time) from a pilot's file."""
    ok = isinstance(raw, list) and len(raw) == 2 and all(type(v) in (int, float) and 0 <= v < 1e12 for v in raw)
    return (float(raw[0]), float(raw[1])) if ok else (0.0, 0.0)


class FairPlay:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self.told: dict[int, int] = {}                     # hunter -> tick of the last word about it

    # ---- how strong
    def strength(self, pid: int) -> float:
        """The strongest ship the pilot has flown in the last DAY."""
        st, s, now = self.sim.players[pid], self.sim.ships.get(pid), self.sim.book.now()
        level = _level(s.design) if s is not None else 0.0
        if level >= st.peak[0] or now - st.peak[1] >= DAY:
            if (level, now) != st.peak:
                st.record_dirty = st.record_dirty or level != st.peak[0]
                st.peak = (level, now)
        return st.peak[0]

    def outclassed(self, a: int, t: int) -> bool:
        """Is pilot t no match for pilot a?"""
        ship = self.sim.ships.get(t)
        return ship is not None and self.strength(a) >= RATIO * _level(ship.design)

    # ---- what counts
    def _at_a_base(self, a: int, t: int) -> bool:
        from .stations import friend_of
        sim, at = self.sim, self.sim.ships[t]
        return any((o := sim.ships.get(sid)) is not None and sim.near(at, o.sx, o.sy) and sim.dist(at, o) <= BASE_R
                   and (friend_of(sim, st, a) or friend_of(sim, st, t)) for sid, st in sim.station_ships.items())

    def note(self, d: Duel, t: int, killer: int) -> None:
        """Pilot t has been destroyed in this fight."""
        sim = self.sim
        if t not in d.defenders or t in d.helpers or d.helpers - {t} or t not in sim.players \
                or killer in sim.ships and killer != t and killer not in d.attackers:
            return
        name = sim.players[t].name
        for a in sorted(d.attackers):
            if a not in sim.players or (a, t) not in d.struck or (a, t) in d.asked_for \
                    or not self.outclassed(a, t) or self._at_a_base(a, t):
                continue
            st, now = sim.players[a], sim.book.now()
            # (what is long over goes: the file keeps no list of old fights)
            st.prey = {k: v for k, v in st.prey.items()
                       if v["until"] > now or any(now - x < DAY for x in v["at"])}
            e = st.prey.setdefault(name.lower(), {"at": [], "until": 0.0})
            if e["until"] > now:
                continue
            e["at"] = [x for x in e["at"] if now - x < DAY] + [now]
            st.record_dirty = True
            if len(e["at"]) >= KILLS:
                e["at"], e["until"] = [], now + BLOCK_S
                log.info("%s has hunted %s: blocked for %d days", st.name, name, BLOCK_S / DAY)
                sim.send(t, P.Msg(P.Channel.SYSTEM, f"{st.name} can't harm you for {BLOCK_S / DAY:.0f} days."))
                sim.send(t, P.Msg(P.Channel.SYSTEM, "That is off while you attack them."))

    # ---- what it does
    def blocked(self, a: int, t: int) -> bool:
        """Is pilot t out of bounds for pilot a?"""
        sim = self.sim
        st, o = sim.players.get(a), sim.players.get(t)
        if st is None or o is None or not st.prey or a == t:
            return False
        e = st.prey.get(o.name.lower())
        if e is None or e["until"] <= sim.book.now():
            return False
        s = sim.ships.get(a)
        if s is not None and s.spar and s.spar == t or sim.duels.began(t, a):
            return False
        return self.outclassed(a, t)

    def shields(self, target: Ship, a: int) -> bool:
        """Does a hit of pilot a's (or an ally's of theirs) do nothing to this ship?"""
        from .treaty import side
        t = side(target)
        if not t or not self.blocked(a, t):
            return False
        self._tell(a, f"Your fire does nothing to {self.sim.players[t].name}.", "That's enough. Fight someone else.")
        return True

    def rejects(self, s: Ship, t: Ship) -> bool:
        """Is this lock refused? Says so."""
        if not (s.is_player and t.is_player and self.blocked(s.id, t.id)):
            return False
        left = self.sim.players[s.id].prey[t.name.lower()]["until"] - self.sim.book.now()
        days = max(1, round(left / DAY))
        self.told.pop(s.id, None)                          # (asked for: always answered)
        self._tell(s.id, ENOUGH, f"{t.name} is off limits to you for {days} day{'' if days == 1 else 's'}.")
        return True

    def _tell(self, a: int, *lines: str) -> None:
        now = self.sim.ticks
        if now - self.told.get(a, -TELL_TICKS) >= TELL_TICKS:
            self.told[a] = now
            for x in lines:
                self.sim.send(a, P.Msg(P.Channel.ALERT, x))

    # ---- once a second
    def step(self) -> None:
        sim = self.sim
        note = sim.ticks % SAMPLE_TICKS < TICK_RATE
        for pid, st in sim.players.items():
            s = sim.ships.get(pid)
            if s is None:
                continue
            if note and not s.destroyed:
                self.strength(pid)
            if not st.prey:
                continue
            t = sim.ships.get(s.target)                    # locked before it came to this
            if t is not None and self.rejects(s, t):
                s.target = 0
            c = s.course
            if c is not None and c.ship and (t := sim.ships.get(c.ship)) is not None and t.is_player \
                    and self.blocked(pid, t.id):
                sim._cancel_course(s)

    def left(self, pid: int) -> None:
        self.told.pop(pid, None)


__all__ = ["BLOCK_S", "ENOUGH", "KILLS", "RATIO", "FairPlay", "clean", "clean_peak"]
