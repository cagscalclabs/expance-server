"""A pilots' station in the shipyard screen (1.38): the refit screen of a ship,
for the modules of the station the pilot is docked at.

The calculator's shipyard edits whatever PARTS, FRAMES and TEMPLATES gave it. So
for "Build in the shipyard" (panel.py, the Base Build tab) it is sent the
station's instead (catalog): the modules there are to fit, its frame alone, and
the station as it stands. It then sends DESIGNs of that frame (design), checked
and paid for by the station's rules; the session gives it the ship's back as soon
as it leaves (Session.leave_yard).

The control bridge is listed for no section: it stays where it is.
"""
from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

from . import protocol as P
from . import ships as SH
from . import stations as SN
from .ships import FRAMES, PARTS, SHIELDS, FrameId, PartId

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import Sim
    from .stations import Station

ALL = (1 << SH.NSECT) - 1


def at(sim: Sim, pid: int) -> Station | None:
    """The station the pilot is docked at, if they are its owner or a member."""
    from .panel import _berth
    b = _berth(sim, sim.ships.get(pid))
    if b is None or b[0] != "p" or not b[1].friend(sim.players[pid].name):
        return None
    return b[1]


def wire(st: Station) -> P.WireDesign:
    d = st.design()
    return P.WireDesign(int(d.frame), tuple(tuple(int(p) for p in r) for r in d.slots))


def catalog(sim: Sim, pid: int, st: Station) -> tuple[list[P.WirePart], P.Frames, P.Templates]:
    """What the shipyard is to work with."""
    from .panel import fits
    can = fits(sim, pid)
    parts = [PartId.BRIDGE, *can, *sorted({m[0] for m in st.modules} - set(can))]
    f = FRAMES[FrameId.STARBASE]
    return ([P.WirePart(int(p.id), p.name, p.abbr, int(p.cat), SN.module_price(p.id)[0], p.mass, int(round(p.power * 10)),
                        0 if p.id == PartId.BRIDGE else ALL, p.blurb) for p in (PARTS[k] for k in parts)],
            P.Frames(min(0xFFFFFFFF, sim.players[pid].credits),
                     [P.WireFrame(int(f.id), f.name, f.slots, f.structure, f.keel, f.mass, 0)]),
            P.Templates([P.WireTemplate("As built", "The station as it is now.", wire(st))], wire(st)))


def say(sim: Sim, pid: int, text: str) -> None:
    """For the Base Build tab, which the calculator goes back to."""
    from .panel import _ui
    _ui(sim, pid).say = text


@dataclasses.dataclass
class Answer:
    ok: bool
    text: str                       # <= 60 chars
    stats: SH.Stats | None = None
    charge: int = 0                 # cr from the pool (negative: back into it)
    credits: int = 0                # the pool


def design(sim: Sim, pid: int, d: P.WireDesign, commit: bool) -> Answer:
    """A DESIGN of the station: what it would cost and be; `commit`: do it."""
    from .panel import fits
    st = at(sim, pid)
    if st is None:
        return Answer(False, "Dock at your station to build on it.")
    if sim.ships[pid].spar:
        return Answer(False, "Not during a dogfight.", credits=st.credits)
    stats, charge = None, 0
    try:
        plan = st.plan(d.slots)
        new = dataclasses.replace(st, modules=plan.modules)
        ward = sim.book.powers(st)[1]
        stats, charge = SH.derive(new.design()), plan.cr
        base = FRAMES[FrameId.STARBASE].base_armor
        stats.armor = [round(base + (a - base) * ward) for a in stats.armor]
        pool, stats.shields = round(stats.shields * ward), 0          # (more than DESIGN_RESULT has room for: in the text)
        sides = len({SN.SITES[k][0] for k, m in zip(new.places(), new.modules) if m[0] in SHIELDS})
        if plan.gone and not st.owned_by(sim.players[pid].name):
            raise SN.StationError("Only the owner takes modules off.")
        can = fits(sim, pid)
        for p in plan.added:
            if p not in can:
                raise SN.StationError(f"{PARTS[p].name}: you cannot build that yet.")
        SN.stands(sim, st, plan)
        st.afford(plan.cr, plan.steel)
    except SN.StationError as e:
        return Answer(False, str(e)[:60], stats, charge, st.credits)
    if not plan.changes:
        return Answer(True, "Nothing to change.", stats, 0, st.credits)
    cost = f"{-charge:,} cr back" if charge < 0 else f"{charge:,} cr"
    steel = f", {plan.steel} steel" if plan.steel else ""
    if commit:
        st.build(plan)
        sim.book.dirty = True
        SN.refit(sim, st)
        return Answer(True, f"Rebuilt: {cost}{steel}.", stats, charge, st.credits)
    text = f"{len(plan.modules)}/{st.slots} slots. {cost}{steel}."
    if pool:
        text += f" Shields {pool}, {sides} side{'s' if sides != 1 else ''}."
    return Answer(True, text[:60], stats, charge, st.credits)
