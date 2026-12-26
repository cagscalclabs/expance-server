"""Sparring: a dogfight two pilots agree to, which costs neither anything.

`/spar NAME` asks, the other answers `/spar accept` or `/spar reject`. Once
accepted the challenger's autopilot flies to the challenged, however far, and
when the two are close (or one hits the other) the spar begins: both ships and
holds are noted as they are (Snapshot). It ends when either ship is destroyed,
by the other or by flying into something. That pilot respawns, and both have
ship and cargo as they were noted.

While it is on (Ship.spar: the opponent's id) the two may fight anywhere, a
Waypoint's zone too, and with PvP off. It gives no points and is no attack
(pvp.py), and planet missions, the workshop and gas collecting wait, so that
nothing done meanwhile is undone, or had twice, by putting the hold back.
Docking, warp, distance, signing off or anyone else joining in calls it off:
again both are put back. Only then does the outsider's hit count.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import gas as GA
from . import protocol as P
from .clock import ticks

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import PlayerState, Ship, Sim

ASK_TICKS = ticks(120)         # a request stands this long
AGAIN_TICKS = ticks(30)        # ... and the same pilot is not asked again sooner
START_R = 10_000.0             # m: this close, both out of warp and undocked, it begins
STOP_R = 5000.0                # m: where the challenger's autopilot stops
LEASH = 50_000.0               # m apart: it is over
QUIET_TICKS = ticks(120)       # no hit for this long: over
LAPSE_TICKS = ticks(30 * 60)   # agreed, but the challenger is not on the way
GRACE_TICKS = ticks(10)        # after it: what was still in flight does nothing


@dataclass
class Snapshot:
    """A ship as it was when the spar began."""
    hull: object
    facets: dict[int, float]
    capacitor: float
    weapons: list
    loadout: dict
    gas: dict | None
    cargo: dict[int, int]
    jobs: list
    credit: dict

    @classmethod
    def of(cls, s: Ship, st: PlayerState) -> Snapshot:
        return cls(*copy.deepcopy((s.hull, s.facets, s.capacitor, s.weapons, s.loadout, s.gas,
                                   dict(s.cargo), st.jobs, st.repair_credit)))

    def ship(self, s: Ship, st: PlayerState) -> None:
        """Everything but the hold. (Once: s then flies with these.)"""
        s.hull, s.facets, s.capacitor, s.weapons = self.hull, self.facets, self.capacitor, self.weapons
        s.loadout, s.gas, s.blackout = self.loadout, self.gas, False
        st.jobs, st.repair_credit = self.jobs, self.credit

    def hold(self, sim: Sim, s: Ship) -> None:
        s.cargo.clear()                 # (the same dict as the PlayerState's)
        s.cargo.update(self.cargo)
        sim._cargo_changed(s)


@dataclass(eq=False)
class Spar:
    a: int                              # who asked
    b: int
    since: int                          # the tick it was agreed, then the last hit
    snaps: dict[int, Snapshot] | None = None      # None: not begun
    told: bool = False                  # that the other is waiting outside

    def other(self, pid: int) -> int:
        return self.b if pid == self.a else self.a


class Spars:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self.asked: dict[tuple[int, int], int] = {}    # (who, whom) -> tick; still to be answered
        self.last: dict[tuple[int, int], int] = {}     # ... when last asked
        self.live: list[Spar] = []
        self.back: dict[int, Snapshot] = {}            # beaten: for their respawn
        self.grace: dict[frozenset[int], int] = {}     # the two -> tick it ended

    # ---- the commands: each returns the line for whoever gave it
    def ask(self, pid: int, to: int) -> str:
        now, name = self.sim.ticks, self._name(to)
        if pid == to:
            return "That is you."
        if to not in self.sim.ships:
            return f"{name} is not flying now."
        if (sp := self.of(pid)) is not None:
            if sp.other(pid) != to:
                return f"You have a dogfight with {self._name(sp.other(pid))}. /spar reject ends it."
            if sp.snaps is None and sp.a == pid:
                return self._course(sp)                 # (their autopilot had been switched off)
            return f"You two have agreed on one already. /spar reject ends it."
        if self.of(to) is not None:
            return f"{name} has a dogfight with someone else."
        if (to, pid) in self.asked:
            return self.accept(pid, to)
        if now - self.last.get((pid, to), -AGAIN_TICKS) < AGAIN_TICKS:
            return f"You have just asked {name}. Give them a moment."
        for k in [k for k in self.asked if k[0] == pid]:
            del self.asked[k]                           # one request at a time
        self.asked[pid, to] = self.last[pid, to] = now
        self._say(to, f"Player {self._name(pid)} has requested a dogfight. Damage will not "
                      "persist. Reply /spar accept|reject in chat.")
        return f"Dogfight requested. {name} has 2 minutes to answer."

    def accept(self, pid: int, who: int | None = None) -> str:
        if self.of(pid) is not None:
            return "You have a dogfight already. /spar reject ends it."
        a = self._asker(pid, who)
        if a is None:
            return "Nobody has asked you for a dogfight."
        s = self.sim.ships.get(a)
        if s is None or s.destroyed:
            return f"{self._name(a)} has no ship just now. Try again in a moment."
        self.asked = {k: t for k, t in self.asked.items() if a not in k and pid not in k}
        sp = Spar(a, pid, self.sim.ticks)
        self.live.append(sp)
        self._say(a, f"{self._name(pid)} accepts the dogfight. {self._course(sp)}")
        return (f"Accepted. {self._name(a)} is on the way to you. It begins when you are "
                f"{START_R / 1000:.0f} km apart.")

    def reject(self, pid: int) -> str:
        """Turn a request down, take one's own back, or end what was agreed."""
        name = self._name(pid)
        if (sp := self.of(pid)) is not None:
            self._off(sp, f"{name} called the dogfight off.")
            return ""
        if (a := self._asker(pid)) is not None:
            del self.asked[a, pid]
            self._say(a, f"{name} declines the dogfight.")
            return f"Declined: {self._name(a)}."
        for a, to in list(self.asked):
            if a == pid:
                del self.asked[a, to]
                self._say(to, f"{name} no longer asks for a dogfight.")
                return "Request taken back."
        return "Nobody has asked you for a dogfight."

    # ---- what happens
    def step(self) -> None:
        """Once a second."""
        sim, now = self.sim, self.sim.ticks
        for (a, to), t in list(self.asked.items()):
            if now - t > ASK_TICKS:
                del self.asked[a, to]
                self._say(a, f"{self._name(to)} did not answer.")
        self.last = {k: t for k, t in self.last.items() if now - t < AGAIN_TICKS}
        self.grace = {k: t for k, t in self.grace.items() if now - t < GRACE_TICKS}
        for sp in list(self.live):
            a, b = sim.ships.get(sp.a), sim.ships.get(sp.b)
            if a is None or b is None:
                self._off(sp, "Dogfight off: the other pilot is gone.")
            elif sp.snaps is not None:
                gone = next((s for s in (a, b) if s.warp), None)
                if gone is not None:
                    self._off(sp, f"Dogfight off: {gone.name} left at warp.")
                elif sim.dist(a, b) > LEASH:
                    self._off(sp, f"Dogfight off: more than {LEASH / 1000:.0f} km apart.")
                elif now - sp.since > QUIET_TICKS:
                    self._off(sp, "Dogfight off: no hit for 2 minutes.")
            elif a.destroyed or b.destroyed:
                self._off(sp, f"Dogfight off: {(a if a.destroyed else b).name} lost their ship.")
            elif sim.dist(a, b) <= START_R and not a.warp and not b.warp:
                if a.docked is None and b.docked is None:
                    self._begin(sp)
                elif not sp.told:
                    sp.told = True
                    for s, o in ((a, b), (b, a)):
                        self._say(s.id, f"{o.name} is here: undock to begin." if s.docked is not None
                                  else f"The dogfight begins when {o.name} undocks.")
            elif a.course is not None and a.course.ship == b.id:
                sp.since = now
            elif now - sp.since > LAPSE_TICKS:
                self._off(sp, "Dogfight off: nobody came.")

    def hurt(self, target: Ship, attacker: int) -> bool:
        """A hit is about to land. True: it does nothing."""
        a = self.sim.ships.get(attacker)
        if a is None or a is target or not (self.live or self.grace):
            return False
        if a.ally and a.ally == target.spar or target.ally and target.ally == a.spar:
            return True                                 # a pilot's ally keeps out of it
        if frozenset((a.id, target.id)) in self.grace and target.spar != a.id:
            return True
        sp = self.of(a.id)
        if sp is not None and sp.other(a.id) == target.id:
            if sp.snaps is None:
                self._begin(sp)
            sp.since = self.sim.ticks
            return False
        if a.training or target.training:
            return False
        for s, o in ((a, target), (target, a)):
            if s.spar and self.of(s.id) is not None:
                self._off(self.of(s.id), f"Dogfight off: {o.name} is in it too.")
        return False

    def beaten(self, s: Ship) -> None:
        """s is destroyed (its wreck is Sim._wreck's): the spar is decided."""
        sp = self.of(s.id)
        won = self.sim.ships.get(sp.other(s.id))
        why = s.hull.cause
        snaps = self._over(sp, "lost" if won is None else "", s.id)
        snaps[s.id].hold(self.sim, s)
        self.back[s.id] = snaps[s.id]
        if won is not None:
            self._restore(won, snaps[won.id])
            self._say(won.id, f"You won the dogfight with {s.name}! Ship and cargo are as before it.")
        self._say(s.id, f"{self._name(sp.other(s.id))} won the dogfight ({why}). You respawn with "
                        "ship and cargo as before it.")

    def respawned(self, s: Ship) -> None:
        """A new ship for s: the one it had before the spar it lost."""
        snap = self.back.pop(s.id, None)
        if snap is not None:
            snap.ship(s, self.sim.players[s.id])
            self.sim._cargo_changed(s)                  # (this hull too holds what it holds)

    def docked(self, pid: int) -> None:
        if self.of(pid) is not None and self.sim.ships[pid].spar:
            self._off(self.of(pid), f"Dogfight off: {self._name(pid)} docked.")

    def left(self, pid: int) -> None:
        """The pilot signs off (before their ship is saved)."""
        if (sp := self.of(pid)) is not None:
            self._off(sp, f"Dogfight off: {self._name(pid)} left.")
        self.back.pop(pid, None)
        self.asked = {k: t for k, t in self.asked.items() if pid not in k}
        self.last = {k: t for k, t in self.last.items() if pid not in k}
        self.grace = {k: t for k, t in self.grace.items() if pid not in k}    # (ids are used again)

    def saved(self, pid: int) -> Snapshot | None:
        """What to save of a pilot's ship instead of how it is now."""
        sp = self.of(pid)
        return self.back.get(pid) or (sp.snaps[pid] if sp is not None and sp.snaps else None) \
            or self.sim.drills.saved(pid)

    def cargo(self, pid: int) -> dict[int, int]:
        """The hold to save."""
        sp = self.of(pid)
        if sp is not None and sp.snaps:
            return sp.snaps[pid].cargo
        test = self.sim.drills.saved(pid)
        return test.cargo if test is not None else self.sim.players[pid].cargo

    # ---- how
    def of(self, pid: int) -> Spar | None:
        return next((sp for sp in self.live if pid in (sp.a, sp.b)), None)

    def _asker(self, pid: int, who: int | None = None) -> int | None:
        """Who asked pid last (or `who`, if they did)."""
        got = [(t, a) for (a, to), t in self.asked.items() if to == pid and who in (None, a)]
        return max(got)[1] if got else None

    def _name(self, pid: int) -> str:
        st = self.sim.players.get(pid)
        return st.name if st is not None else "the other pilot"

    def _say(self, pid: int, text: str) -> None:
        if pid in self.sim.players:
            self.sim.send(pid, P.Msg(P.Channel.HAIL, text))

    def _course(self, sp: Spar) -> str:
        sim = self.sim
        s, t = sim.ships[sp.a], sim.ships[sp.b]
        if s.destroyed or t.destroyed:
            return "Not now."
        sim.seek(s, t, STOP_R)
        short = GA.short_for(sim, s, t.sx, t.sy, t.pos)
        return f"Autopilot: on the way to {t.name}." + (
            " Not enough gas for the whole trip!" if short else "")

    def _begin(self, sp: Spar) -> None:
        sim = self.sim
        pilots = [(sim.ships[p], sim.players[p]) for p in (sp.a, sp.b)]
        if any(st.practice is not None and st.practice.state == "active" for _, st in pilots):
            return                                      # (their drone first)
        for s, st in pilots:
            if st.practice is not None:
                sim._end_practice(s.id, "cancelled")
            sim.end_fight(s.id, "quiet")
        sp.snaps = {s.id: Snapshot.of(s, st) for s, st in pilots}
        sp.since = sim.ticks
        for (s, _), (o, _) in (pilots, pilots[::-1]):
            s.spar = o.id
            if s.course is not None and s.course.seek:
                sim._cancel_course(s)
            sim.set_target(s.id, o.id)
            self._say(s.id, f"Dogfight with {o.name}: weapons free! Ship and cargo are put back "
                            "afterwards.")

    def _over(self, sp: Spar, outcome: str = "", lost: int = 0) -> dict[int, Snapshot]:
        """The fight stops; the ships are still as it left them."""
        sim = self.sim
        self.live.remove(sp)
        self.grace[frozenset((sp.a, sp.b))] = sim.ticks
        for r in sim.rockets.values():
            if r.owner in (sp.a, sp.b):
                r.target, r.ttl = 0, 1                  # (it goes in its next step)
        for pid in (sp.a, sp.b):
            if (s := sim.ships.get(pid)) is not None:
                s.spar = 0
                sim.end_fight(pid, outcome or ("lost" if pid == lost else "won" if lost else "quiet"))
        return sp.snaps

    def _restore(self, s: Ship, snap: Snapshot) -> None:
        snap.ship(s, self.sim.players[s.id])
        snap.hold(self.sim, s)

    def _off(self, sp: Spar, text: str) -> None:
        """Nobody wins."""
        if sp.snaps is None:
            self.live.remove(sp)
            s = self.sim.ships.get(sp.a)
            if s is not None and s.course is not None and s.course.seek:
                self.sim._cancel_course(s)
        else:
            for pid, snap in self._over(sp).items():
                if (s := self.sim.ships.get(pid)) is not None:
                    self._restore(s, snap)
            text += " Ship and cargo are as before it."
        for pid in (sp.a, sp.b):
            self._say(pid, text)


__all__ = ["Snapshot", "Spar", "Spars"]
