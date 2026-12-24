"""Fights: one pilot's engagement, from the first shot fired or taken until
FIGHT_QUIET ticks pass without either and nothing hostile to the pilot is
left in sensor range (Sim.engaged). When it ends the pilot gets a short
summary and the server log a detailed line (``fight ...``) for tuning
weapons and the Vex: ``tools/combat_report.py`` reads those lines."""

from __future__ import annotations

from dataclasses import dataclass, field

from .clock import ticks

FIGHT_QUIET = ticks(10)      # 10 s without a shot or a hit: the fight may be over


@dataclass
class Fight:
    start: int                       # tick of the first shot or hit
    last: int                        # tick of the latest
    design: str                      # frame name and weapons, as launched
    practice: bool = False           # against a practice drone
    shots: dict[str, int] = field(default_factory=dict)       # weapon -> rounds/bolts fired
    hits: dict[str, int] = field(default_factory=dict)        # weapon -> hits landed
    dealt: float = 0.0               # damage points landed (shields included)
    taken: float = 0.0               # damage points taken (shields included)
    hits_taken: int = 0
    kills: int = 0
    deaths: int = 0
    reverts: int = 0                 # upgrade levels lost to temporal charges (temporal.py)
    foes: dict[str, int] = field(default_factory=dict)        # "Vex", "player", ... -> hits

    def shot(self, weapon: str, tick: int) -> None:
        self.shots[weapon] = self.shots.get(weapon, 0) + 1
        self.last = tick

    def hit(self, weapon: str, amount: float, foe: str, tick: int) -> None:
        self.hits[weapon] = self.hits.get(weapon, 0) + 1
        self.dealt += amount
        self.foes[foe] = self.foes.get(foe, 0) + 1
        self.last = tick

    def took(self, amount: float, foe: str, tick: int) -> None:
        self.hits_taken += 1
        self.taken += amount
        self.foes.setdefault(foe, 0)
        self.last = tick

    def summary(self, ticks_per_s: int) -> str:
        """The pilot's MESSAGE: a couple of log lines on the calculator."""
        secs = max(1, (self.last - self.start) // ticks_per_s)
        shots = sum(self.shots.values())
        hits = sum(self.hits.values())
        acc = f" ({100 * hits // shots}%)" if shots else ""
        text = (f"{'Practice' if self.practice else 'Fight'} over, {secs}s: {shots} shots, "
                f"{hits} hits{acc}, dealt {self.dealt:.0f}, took {self.taken:.0f}")
        if self.kills:
            text += f", {self.kills} kill{'s' if self.kills > 1 else ''}"
        if self.deaths:
            text += ", ship lost"
        return text + "."

    def log_line(self, pilot: str, outcome: str, ticks_per_s: int) -> str:
        """One line for the server log (key=value, parsed by combat_report)."""
        secs = (self.last - self.start) / ticks_per_s
        weapons = sorted(set(self.shots) | set(self.hits))
        per = ",".join(f"{w.replace(' ', '_')}:{self.shots.get(w, 0)}/{self.hits.get(w, 0)}"
                       for w in weapons) or "-"
        foes = ",".join(f"{k.replace(' ', '_')}:{v}" for k, v in sorted(self.foes.items())) or "-"
        return (f"fight pilot={pilot!r} practice={int(self.practice)} outcome={outcome} "
                f"secs={secs:.1f} design={self.design.replace(' ', '_')!s} weapons={per} "
                f"dealt={self.dealt:.0f} taken={self.taken:.0f} hits_taken={self.hits_taken} "
                f"kills={self.kills} deaths={self.deaths} foes={foes}")
