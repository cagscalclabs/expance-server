"""What a fight between pilots does to their points (store.POINTS):

* attacking a pilot unprovoked costs the attacker a diplomacy point (not if that
  pilot was just caught scanning them: intel.py);
* joining a fight against its aggressor(s) earns one;
* the side that wins earns each of its pilots who hurt the other side a
  combat point for every pilot beaten. A side has lost once every pilot on it has been destroyed
  (or signed off with the fight still on). The same pilot is
  worth one again only WIN_AGAIN later (PlayerState.wins, saved), so nobody is farmed.

A stray shot is not an attack: with the other pilot not locked it takes
STRAYS hits within STRAY_TICKS. Returning fire is never an attack: whoever
hit first is the aggressor. The diplomacy a pilot earns by helping another counts once in
REPEAT_TICKS.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from . import protocol as P
from .clock import ticks

QUIET_TICKS = ticks(60)        # no hit between the sides for this long: a draw
STRAY_TICKS = ticks(30)
STRAYS = 3
FORFEIT_TICKS = ticks(30)      # signing off this soon after a hit loses the fight
REPEAT_TICKS = ticks(24 * 3600)
WIN_AGAIN = 7 * 86400.0        # s after a point for beating a pilot, before they are worth another


@dataclass
class Duel:
    """One fight between pilots (player ids)."""
    attackers: set[int]
    defenders: set[int]
    last: int
    out: set[int] = field(default_factory=set)       # destroyed or gone
    hurt: set[int] = field(default_factory=set)      # those who hit the other side
    names: dict[int, str] = field(default_factory=dict)
    # for fairplay.py: who came to the defenders' help; (who, whom) has hit; (attacker,
    # attacked) where the attacked had it coming
    helpers: set[int] = field(default_factory=set)
    struck: set[tuple[int, int]] = field(default_factory=set)
    asked_for: set[tuple[int, int]] = field(default_factory=set)

    def side(self, pid: int) -> set[int] | None:
        return self.attackers if pid in self.attackers else \
            self.defenders if pid in self.defenders else None

    def across(self, a: int, b: int) -> bool:
        sa, sb = self.side(a), self.side(b)
        return sa is not None and sb is not None and sa is not sb


class Duels:
    def __init__(self, sim) -> None:
        self.sim = sim
        self.live: list[Duel] = []
        self.strays: dict[tuple[int, int], list[int]] = {}
        self.paid: dict[tuple[str, str, str], int] = {}    # (kind, who, from whom) -> tick

    # ---- what happens
    def hit(self, a: int, t: int) -> None:
        """Pilot a's shot has hurt pilot t."""
        now = self.sim.ticks
        self._expire(now)
        for d in self.live:
            if d.across(a, t):
                return self._landed(d, a, t, now)
        for d in self.live:
            if d.side(a) is not None and d.side(a) is d.side(t):
                return                              # friendly fire within a side
        for d in self.live:                         # t attacked someone: a comes to help
            if t in d.attackers and t not in d.out:
                self._enter(d, a, d.defenders)
                d.helpers.add(a)
                self._landed(d, a, t, now)
                victim = min(d.defenders - {a}, default=t)
                self._earn(a, "diplomacy", d.names.get(victim, ""), "Joined against the aggressor.")
                return
        first = self.strays.get((t, a))
        if first and now - first[-1] <= STRAY_TICKS:       # t hit first: a returns fire
            del self.strays[(t, a)]
            d = self._attack(t, a, now)
            return self._landed(d, a, t, now)
        ship = self.sim.ships.get(a)
        hits = [k for k in self.strays.get((a, t), ()) if now - k <= STRAY_TICKS] + [now]
        if (ship is None or ship.target != t) and len(hits) < STRAYS:
            self.strays[(a, t)] = hits
            if len(hits) == 1:
                self._say(a, f"You hit {self._name(t)}. Keep firing and it is an attack.")
            return
        self.strays.pop((a, t), None)
        self._landed(self._attack(a, t, now), a, t, now)

    def began(self, a: int, t: int) -> bool:
        """Is a fight on that a brought on t: attacked them, or joined against them?"""
        now = self.sim.ticks
        return any(now - d.last <= QUIET_TICKS and d.across(a, t) and (a in d.attackers or a in d.helpers)
                   for d in self.live)

    def down(self, pid: int, killer: int = 0) -> None:
        """Pilot pid's ship is destroyed, whoever did it."""
        self._expire(self.sim.ticks)
        for d in [d for d in self.live if d.side(pid) is not None]:
            self.sim.fair.note(d, pid, killer)
            d.out.add(pid)
            self._settle(d)

    def left(self, pid: int) -> None:
        """Pilot pid signs off: in the thick of it, that is a defeat."""
        now = self.sim.ticks
        self._expire(now)
        for d in [d for d in self.live if d.side(pid) is not None]:
            if now - d.last <= FORFEIT_TICKS:
                d.out.add(pid)
                self._settle(d)
            if d in self.live:
                d.side(pid).discard(pid)
                if not d.attackers or not d.defenders:
                    self.live.remove(d)
        # (ids are used again: nothing of theirs may stay)
        self.strays = {k: v for k, v in self.strays.items() if pid not in k}

    # ---- how
    def _name(self, pid: int) -> str:
        st = self.sim.players.get(pid)
        return st.name if st is not None else "a pilot"

    def _say(self, pid: int, text: str) -> None:
        self.sim.send(pid, P.Msg(P.Channel.ALERT, text))

    def _enter(self, d: Duel, pid: int, side: set[int]) -> None:
        side.add(pid)
        d.names[pid] = self._name(pid)

    def _attack(self, a: int, t: int, now: int) -> Duel:
        """a has attacked t unprovoked: with the side t's attackers are on,
        or bringing t into the fight a had started, or in a new one."""
        d = next((d for d in self.live if t in d.defenders and t not in d.out), None)
        if d is not None and d.side(a) is None:
            self._enter(d, a, d.attackers)
        else:
            d = next((d for d in self.live if a in d.attackers and d.side(t) is None), None)
            if d is not None:
                self._enter(d, t, d.defenders)
            else:
                d = Duel(set(), set(), now)
                self._enter(d, a, d.attackers)
                self._enter(d, t, d.defenders)
                self.live.append(d)
        st = self.sim.players.get(a)
        if st is not None:
            if self.sim.intel.resents(a, t):         # t was caught scanning them
                self._say(a, f"{self._name(t)} scanned you: no unprovoked attack.")
                d.asked_for.add((a, t))
                return d
            had = st.points["diplomacy"]
            if had:
                self.sim.award(a, "diplomacy", -1)
            self._say(a, f"Unprovoked attack on {self._name(t)}"
                         + (": -1 diplomacy." if had else "."))
        return d

    def _landed(self, d: Duel, a: int, t: int, now: int) -> None:
        d.last = now
        d.struck.add((a, t))
        d.hurt.add(a)
        d.out.discard(a)               # back in a new ship

    def _expire(self, now: int) -> None:
        self.live = [d for d in self.live if now - d.last <= QUIET_TICKS]
        if len(self.strays) > 64:
            self.strays = {k: v for k, v in self.strays.items() if now - v[-1] <= STRAY_TICKS}
        if len(self.paid) > 1024:
            self.paid = {k: v for k, v in self.paid.items() if now - v < REPEAT_TICKS}

    def _settle(self, d: Duel) -> None:
        for lost, won in ((d.attackers, d.defenders), (d.defenders, d.attackers)):
            if not lost <= d.out:
                continue
            self.live.remove(d)
            beaten = sorted({d.names[p].lower(): d.names[p] for p in lost}.values())
            for pid in sorted(won & d.hurt):
                if pid in self.sim.players:
                    self._win(pid, beaten)
            return

    def _win(self, pid: int, beaten: list[str]) -> None:
        """A point for each of the beaten this pilot has had none for in WIN_AGAIN."""
        st, now = self.sim.players[pid], self.sim.book.now()
        st.wins = {k: at for k, at in st.wins.items() if now - at < WIN_AGAIN}
        new = [name.lower() for name in beaten if name.lower() not in st.wins]
        if not new:
            days = max(1, math.ceil((WIN_AGAIN - now + min(st.wins[n.lower()] for n in beaten)) / 86400.0))
            who = beaten[0] if len(beaten) == 1 else "them"
            return self._say(pid, f"Won the fight. (No point: {who} again in {days} day{'' if days == 1 else 's'}.)")
        st.wins.update(dict.fromkeys(new, now))
        self._say(pid, "Won the fight.")
        self.sim.award(pid, "combat", len(new))

    def _earn(self, pid: int, kind: str, other: str, why: str) -> None:
        key = (kind, self._name(pid).lower(), other.lower())
        now = self.sim.ticks
        if now - self.paid.get(key, -REPEAT_TICKS) < REPEAT_TICKS:
            return self._say(pid, f"{why} (No point: once a day for the same pilot.)")
        self.paid[key] = now
        self._say(pid, why)
        self.sim.award(pid, kind)


__all__ = ["Duel", "Duels", "FORFEIT_TICKS", "QUIET_TICKS", "REPEAT_TICKS", "STRAYS", "WIN_AGAIN"]
