"""The ship's own workshop (protocol 1.10, SYSTEMS): repairs and alloy
rebuilds the crew does in flight, one job at a time, out of the cargo hold.

* Repair: a module back toward full hit points, 1 point per
  REPAIR_S_PER_POINT; an armor plate's row repairs its section's armor the
  same way; the "hull" row (section structure and keel) HULL_POINTS_PER_S.
  Paid in plates of the part's own alloy (the hull: the frame's alloy): a
  repair from nothing to full costs REPAIR_SHARE of a rebuild.
* Build: a part, or the hull frame, rebuilt in a better alloy (steel <
  titanium < durasteel). The plates (ships.build_plates, ships.hull_plates)
  come out of the hold when it starts; it takes BUILD_S_PER_TONNE per tonne
  of the part (of the empty frame), STATION_SPEEDUP times faster docked or
  near a station. The part keeps working meanwhile and comes back at full
  strength in its new alloy; a rebuilt frame comes back with every
  section's structure and the keel whole.

Nothing progresses during a fight (Fight in fights.py); docked, the station
repairs everything itself, so only builds run there.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import protocol as P
from . import vec as V
from .protocol import Channel
from .ships import (ALLOYS, ARMOR_PER_PLATE, FRAMES, PARTS, REPAIR_SHARE, SECTION_NAMES,
                    PartId, build_plates, hull_plates)

if TYPE_CHECKING:
    from .sim import PlayerState, Ship, Sim

TICK = 0.1
REPAIR_S_PER_POINT = 5.0      # s per module (or armor) point
HULL_POINTS_PER_S = 1.0       # structure / keel points per s
HULL_PLATE_POINTS = 10.0      # hull points per plate, times the frame alloy's strength
BUILD_S_PER_TONNE = 20.0      # s per tonne of the part, in open space
STATION_SPEEDUP = 4.0         # docked, or within STATION_NEAR of a station
STATION_NEAR = 50_000.0       # m

HULL = 0xFF                   # SYSTEMS section: the hull row
REPAIR, BUILD = 1, 2          # Job.kind; SYSTEMS op 1 / 2 (0 query, 3 stop)
OP_QUERY, OP_REPAIR, OP_BUILD, OP_STOP = 0, 1, 2, 3
F_FIGHT, F_STATION, F_DOCKED = 0x01, 0x02, 0x04


@dataclass
class Job:
    kind: int
    section: int               # HULL for the hull row
    slot: int
    alloy: int                 # REPAIR: what it is paid in; BUILD: the new alloy
    need: float = 0.0          # BUILD: s of work at the base rate
    done: float = 0.0          # BUILD: s of work done
    credit: float = 0.0        # REPAIR: points already paid for
    paused: bool = False       # (told the pilot)


def _name(s: Ship, section: int, slot: int) -> str:
    if section == HULL:
        return "the hull"
    return f"the {SECTION_NAMES[section]} {PARTS[s.design.slots[section][slot]].name.lower()}"


def _part(s: Ship, section: int, slot: int) -> int:
    try:
        return s.design.slots[section][slot]
    except (IndexError, TypeError):
        return 0


def near_station(sim: Sim, s: Ship) -> bool:
    if s.docked is not None:
        return True
    info = sim.galaxy.sector(s.sx, s.sy)
    return any(V.length(sim.rel_to(s, s.sx, s.sy, b.pos)) <= b.radius + STATION_NEAR
               for _, b in info.stations())


def _deficit(s: Ship, section: int, slot: int) -> tuple[float, float]:
    """(points missing, points per plate) of what that row repairs."""
    h = s.hull
    if section == HULL:
        miss = h.max_keel - h.keel + sum(st.max_structure - max(0.0, st.structure)
                                        for st in h.sections)
        return max(0.0, miss), HULL_PLATE_POINTS * ALLOYS[s.design.hull_alloy].strength
    part = _part(s, section, slot)
    alloy = s.design.alloy(section, slot)
    if part == PartId.ARMOR:
        st = h.sections[section]
        full = ARMOR_PER_PLATE * ALLOYS[alloy].strength
        return max(0.0, st.max_armor - st.armor), full / (build_plates(part) * REPAIR_SHARE)
    m = h.module_at(section, slot)
    if m is None:
        return 0.0, 1.0
    return max(0.0, m.max_hp - m.hp), m.max_hp / (build_plates(part) * REPAIR_SHARE)


def _mend(s: Ship, section: int, slot: int, points: float) -> None:
    h = s.hull
    if section == HULL:
        need = h.max_keel - h.keel
        add = min(points, need)
        h.keel += add
        points -= add
        for st in sorted(h.sections, key=lambda x: x.structure - x.max_structure):
            if points <= 0:
                break
            add = min(points, st.max_structure - max(0.0, st.structure))
            st.structure = max(0.0, st.structure) + add
            points -= add
        return
    if _part(s, section, slot) == PartId.ARMOR:
        st = h.sections[section]
        st.armor = min(st.max_armor, st.armor + points)
        return
    m = h.module_at(section, slot)
    if m is not None:
        m.hp = min(m.max_hp, m.hp + points)


def _take_plate(s: Ship, alloy: int, n: int = 1) -> bool:
    item = ALLOYS[alloy].item
    if s.cargo.get(item, 0) < n:
        return False
    s.cargo[item] -= n
    if not s.cargo[item]:
        del s.cargo[item]
    return True


def _say(sim: Sim, s: Ship, text: str) -> None:
    sim.send(s.id, P.Msg(Channel.SYSTEM, text))


def _plates(s: Ship, section: int, slot: int) -> int:
    """Plates a rebuild of that row takes."""
    if section == HULL:
        return hull_plates(s.design.frame)
    return build_plates(_part(s, section, slot))


def _tonnes(s: Ship, section: int, slot: int) -> float:
    """What a rebuild of that row works through (its time scales with it)."""
    if section == HULL:
        return FRAMES[s.design.frame].mass
    return PARTS[_part(s, section, slot)].mass


def build_seconds(sim: Sim, s: Ship, part: int) -> float:
    base = PARTS[part].mass * BUILD_S_PER_TONNE
    return base / STATION_SPEEDUP if near_station(sim, s) else base


def stop(sim: Sim, s: Ship, st: PlayerState, text: str | None = None) -> None:
    """End the job; a build that has not finished gives its plates back."""
    job = st.job
    if job is None:
        return
    st.job = None
    if job.kind == BUILD:
        item = ALLOYS[job.alloy].item
        s.cargo[item] = s.cargo.get(item, 0) + _plates(s, job.section, job.slot)
        sim._cargo_changed(s)
    if text:
        _say(sim, s, text)


def start(sim: Sim, s: Ship, st: PlayerState, op: int, section: int, slot: int,
          alloy: int) -> str:
    """A SYSTEMS op from the pilot. Returns the line for SYSTEMS `text`."""
    if op == OP_QUERY:
        return ""
    if op == OP_STOP:
        if st.job is None:
            return "No job under way."
        what = _name(s, st.job.section, st.job.slot)
        stop(sim, s, st)
        return f"Stopped work on {what}."
    if st.fight is not None:
        return "Not during a fight."
    if s.destroyed:
        return "Not now."
    part = _part(s, section, slot) if section != HULL else -1
    if section != HULL and not part:
        return "No part there."
    if op == OP_REPAIR:
        if s.docked is not None:
            return "Docked: the station repairs it."
        miss, _ = _deficit(s, section, slot)
        if miss <= 0:
            return "Nothing to repair."
        pay = s.design.hull_alloy if section == HULL else s.design.alloy(section, slot)
        if s.cargo.get(ALLOYS[pay].item, 0) <= 0:
            return f"Needs {ALLOYS[pay].name.lower()} plates in the hold."
        stop(sim, s, st)
        st.job = Job(REPAIR, section, slot, pay)
        return f"Repairing {_name(s, section, slot)}."[:60]
    if op == OP_BUILD:
        if alloy not in ALLOYS:
            return "Unknown alloy."
        if section == HULL:
            slot = 0
        have = s.design.hull_alloy if section == HULL else s.design.alloy(section, slot)
        if alloy <= have:
            return f"Already {ALLOYS[have].name.lower()} or better."
        n = _plates(s, section, slot)
        if s.cargo.get(ALLOYS[alloy].item, 0) < n:
            return f"Needs {n} {ALLOYS[alloy].name.lower()} plates."
        stop(sim, s, st)
        _take_plate(s, alloy, n)
        sim._cargo_changed(s)
        st.job = Job(BUILD, section, slot, alloy,
                     need=_tonnes(s, section, slot) * BUILD_S_PER_TONNE)
        return f"Rebuilding {'the hull ' if section == HULL else ''}in " \
               f"{ALLOYS[alloy].name.lower()}: {n} plates."[:60]
    return "Unknown order."


def step(sim: Sim, s: Ship, st: PlayerState) -> None:
    """One tick of the job, if any."""
    job = st.job
    if job is None:
        return
    if s.destroyed:
        st.job = None
        return
    if st.fight is not None:
        if not job.paused:
            job.paused = True
            _say(sim, s, "Workshop: work paused for the fight.")
        return
    if job.paused:
        job.paused = False
        _say(sim, s, "Workshop: back to work.")
    if job.kind == BUILD:
        job.done += TICK * (STATION_SPEEDUP if near_station(sim, s) else 1.0)
        if job.done >= job.need:
            what = _name(s, job.section, job.slot)
            if job.section == HULL:
                d = s.design.with_hull_alloy(job.alloy)
                s.design = d
                s.hull.rebuild_hull(d)
            else:
                d = s.design.with_alloy(job.section, job.slot, job.alloy)
                s.design = d
                s.hull.rebuild(d, job.section, job.slot)
            st.job = None
            st.design_dirty = True
            _say(sim, s, f"Rebuilt {what} in {ALLOYS[job.alloy].name.lower()}."[:60])
        return
    if s.docked is not None:
        st.job = None                        # the station is repairing it anyway
        return
    miss, per_plate = _deficit(s, job.section, job.slot)
    if miss <= 0:
        st.job = None
        _say(sim, s, f"Repaired {_name(s, job.section, job.slot)}."[:60])
        return
    rate = HULL_POINTS_PER_S if job.section == HULL else 1.0 / REPAIR_S_PER_POINT
    pts = min(miss, rate * TICK)
    if job.credit < pts - 1e-6:            # (float drift must not cost a plate)
        if not _take_plate(s, job.alloy):
            st.job = None
            _say(sim, s, f"Repair stopped: out of {ALLOYS[job.alloy].name.lower()} plates.")
            return
        sim._cargo_changed(s)
        job.credit += per_plate
    job.credit = max(0.0, job.credit - pts)
    _mend(s, job.section, job.slot, pts)


def systems_msg(sim: Sim, pid: int, text: str = "") -> P.Systems:
    s = sim.ships.get(pid)
    st = sim.players.get(pid)
    if s is None or st is None:
        return P.Systems(text=text or "No ship.")
    flags = ((F_FIGHT if st.fight is not None else 0)
             | (F_STATION if near_station(sim, s) else 0)
             | (F_DOCKED if s.docked is not None else 0))
    plates = tuple(min(0xFFFF, s.cargo.get(ALLOYS[a].item, 0)) for a in sorted(ALLOYS))
    h = s.hull
    have = h.keel + sum(max(0.0, x.structure) for x in h.sections)
    full = h.max_keel + sum(x.max_structure for x in h.sections)
    rows = []
    speed = STATION_SPEEDUP if near_station(sim, s) else 1.0
    for sec, slot, p in s.design.parts():
        if p.id == PartId.ARMOR:
            x = h.sections[sec]
            health = x.armor / x.max_armor if x.max_armor else 1.0
        else:
            m = h.module_at(sec, slot)
            health = m.health if m is not None else 1.0
        rows.append(P.SystemRow(int(sec), slot, p.id, s.design.alloy(sec, slot),
                                max(0, min(100, round(health * 100))), build_plates(p.id),
                                min(0xFFFF, round(p.mass * BUILD_S_PER_TONNE / speed))))
    job = st.job
    left = 0
    if job is not None and job.kind == BUILD:
        left = (job.need - job.done) / speed
    elif job is not None:
        miss, _ = _deficit(s, job.section, job.slot)
        left = miss / (HULL_POINTS_PER_S if job.section == HULL else 1.0 / REPAIR_S_PER_POINT)
    return P.Systems(flags, plates, job.kind if job else 0, job.section if job else 0,
                     job.slot if job else 0, job.alloy if job else 0,
                     min(0xFFFF, round(left)), round(100 * have / full) if full else 0,
                     rows, text, hull_alloy=s.design.hull_alloy,
                     hull_plates=min(0xFFFF, hull_plates(s.design.frame)),
                     hull_build_s=min(0xFFFF, round(_tonnes(s, HULL, 0) * BUILD_S_PER_TONNE
                                                    / speed)))


__all__ = ["Job", "start", "step", "stop", "systems_msg"]
