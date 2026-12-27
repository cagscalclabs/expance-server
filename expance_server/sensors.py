"""What a ship's sensors know of the sectors round it: nothing, until it has
been there. Entering a sector registers it (PlayerState.charted, saved): from
then on the pilot's long scan and course computer have it. And on entering one
whose hostiles are well beyond the ship, the pilot is warned.

The two are compared by tech level: 1 is a plain Vex raider, and a ship is
worth sqrt(what it deals x what it takes) of that, so several at once are
worth that many more.
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from . import protocol as P
from .clock import TICK_RATE
from .galaxy import HOME, MAGNETAR, SINGULAR, VOID, SectorInfo, danger
from .ships import BARYX_DESIGN, MAGNAR_DESIGN, MUNITIONS, SHADE_DESIGN, VEX_DESIGN
from .tech import Emitter

if TYPE_CHECKING:                                   # pragma: no cover
    from .ships import Design
    from .sim import PlayerState, Ship, Sim

OUTMATCHED = 1.5               # x the ship's own tech level: warned
OUTMATCHED_TEXT = "Sensors indicate hostiles that outmatch you. Proceed with caution."
FAR_BEYOND = 1000.0            # the Relic's Custodian, a Time-shifter base: no ship alone is a match
SHIELD_WORTH = 2.0             # a point of shield, that comes back, in points of hull


def worth(design: Design) -> float:
    """sqrt(damage a second x damage it stands), of a sound ship."""
    from .combat import Hull
    h = Hull(design)
    deals = 0.0
    for m in h.modules:
        t = m.tech
        if isinstance(t, Emitter):
            deals += t.damage * TICK_RATE / t.cooldown
        elif getattr(t, "mag", 0) and (r := _round(t)) is not None:
            deals += (r.kinetic + r.explosive) * TICK_RATE / max(t.cooldown, t.reload)
    stands = sum(x.max_structure + x.max_armor for x in h.sections) + SHIELD_WORTH * h.stats.shields
    return math.sqrt(deals * stands)


def _round(launcher):
    return next((m for m in MUNITIONS.values() if m.family == launcher.family), None)


def tech_level(design: Design) -> float:
    return worth(design) / worth(VEX_DESIGN)


def threat(sim: Sim, info: SectorInfo) -> float:
    """The tech level of the strongest a pilot is likely to meet at once in a
    sector (0: nothing there that the sensors can tell of)."""
    from .void import WAVES
    most = max((g.count * math.sqrt(g.level * g.might) for g in info.garrisons), default=0.0)
    if info.env == VOID and not sim.voids.beaten(info.sx, info.sy):
        level, might = danger(info.sx, info.sy, (0.0, 0.0, 0.0))
        most = max(most, WAVES[-1][1] * math.sqrt(level * might) * tech_level(SHADE_DESIGN))
    if info.env == MAGNETAR and not sim.magnetars.beaten(info.sx, info.sy):
        level, might = danger(info.sx, info.sy, (0.0, 0.0, 0.0))
        most = max(most, sim.magnetars.WAVES[-1][1] * math.sqrt(level * might) * tech_level(MAGNAR_DESIGN))
    if info.env == SINGULAR and not sim.singulars.beaten(info.sx, info.sy):
        level, might = danger(info.sx, info.sy, (0.0, 0.0, 0.0))
        most = max(most, sim.singulars.WAVES[-1][1] * math.sqrt(level * might) * tech_level(BARYX_DESIGN))
    return FAR_BEYOND if sim.endgame.threat(info.sx, info.sy, info.env) else most


def enter(sim: Sim, s: Ship) -> None:
    """s has come into the sector it is in (or was launched there)."""
    sim.send(s.id, sim.sector_msg(s.id))
    st = sim.players.get(s.id)
    if st is None:
        return
    at = (s.sx, s.sy)
    if at not in st.charted:
        st.charted.add(at)
        st.record_dirty = True
    sim.singulars.enter(s)
    if at != HOME and threat(sim, sim.galaxy.sector(*at)) > OUTMATCHED * tech_level(s.design):
        sim.send(s.id, P.Msg(P.Channel.ALERT, OUTMATCHED_TEXT))


def on_scan(sim: Sim, st: PlayerState, s: Ship, r: int) -> list[tuple[int, int]]:
    """The sectors a long scan of radius r shows: those within it that the
    pilot has been in, then the rest they know, the nearest first."""
    known = [c for c in st.charted | {(s.sx, s.sy)} if sim.galaxy.valid(*c)]
    far = {c: max(abs(c[0] - s.sx), abs(c[1] - s.sy)) for c in known}
    return sorted(known, key=lambda c: (far[c] > r, far[c] if far[c] > r else 0, c[1], c[0]))[:P.MAX_SCAN]


__all__ = ["OUTMATCHED", "OUTMATCHED_TEXT", "enter", "on_scan", "tech_level", "threat", "worth"]
