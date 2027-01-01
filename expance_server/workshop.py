"""The ship's own workshop (SYSTEMS / PART): repairs, alloy rebuilds,
module upgrades and hardpoints, queued and worked one at a time in the
background while the pilot flies on. Each finished job is reported on
MESSAGE channel 0, wherever the pilot is.

* Repair: a module back toward full hit points, 1 point per
  REPAIR_S_PER_POINT; an armor plate's row repairs its section's armor the
  same way; the "hull" row (section structure and keel) HULL_POINTS_PER_S.
  Paid in plates of the part's own alloy (the hull: the frame's alloy): a
  repair from nothing to full costs REPAIR_SHARE of a rebuild. A plate's
  worth of repair, once paid, stays paid for that part (st.repair_credit):
  switching jobs never loses it.
* Build: a part, or the hull frame, rebuilt in a better alloy (steel <
  titanium < durasteel). The plates (ships.build_plates, ships.hull_plates)
  come out of the hold when it is ordered; it takes BUILD_S_PER_TONNE per
  tonne of the part (of the empty frame), STATION_SPEEDUP times faster
  docked or near a station. The part keeps working meanwhile and comes back
  at full strength in its new alloy.
* Upgrade: one stat of a module a level up (tech.STATS), docked only; paid
  in credits when ordered (tech.upgrade_cost), worked at the station rate
  while docked (tech.upgrade_seconds).
* Hardpoint: a hardpoint kit from the hold fitted to a section (one more
  slot, up to HullFrame.room), with plates of the frame's alloy
  (ships.slot_plates); docked or near a station.

Jobs queue (QUEUE_MAX); only the first progresses. One that has to wait
for a dock or a station steps aside for the first that doesn't. The pilot
sees hardpoints in the shipyard and the rest on the Systems screen, so
SYSTEMS tells them apart and each has its own stop (OP_STOP, OP_STOP_SLOT):
it ends the first of its kind (what it took comes back). Nothing
progresses during a fight (Fight in fights.py); docked, the station repairs
everything itself, so repairs end there.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import protocol as P
from . import vec as V
from .protocol import Channel
from .ships import (ALLOYS, ARMOR_PER_PLATE, FRAMES, ITEMS, MUNITIONS, NSECT, PARTS,
                    REPAIR_SHARE, SECTION_NAMES, ItemId, PartId, build_plates, hull_plates,
                    munitions_for, resist, slot_plates, switchable)
from . import advanced as AD
from . import harvest as HV
from .tech import (ADVANCED_RANKS, LEVELS_PER_RANK, POINT_STATS, STATS, Launcher, max_level,
                   upgrade_seconds)

if TYPE_CHECKING:                                   # pragma: no cover
    from .sim import PlayerState, Ship, Sim

from .clock import TICK

log = logging.getLogger(__name__)

REPAIR_S_PER_POINT = 5.0      # s per module (or armor) point
HULL_POINTS_PER_S = 1.0       # structure / keel points per s
HULL_PLATE_POINTS = 10.0      # hull points per plate, times the frame alloy's strength
BUILD_S_PER_TONNE = 20.0      # s per tonne of the part, in open space
HARDPOINT_S = 240.0           # s to fit a hardpoint kit, in open space (station rate: 60)
STATION_SPEEDUP = 4.0         # docked, or within STATION_NEAR of a station
STATION_NEAR = 50_000.0       # m
QUEUE_MAX = 6

HULL = 0xFF                   # SYSTEMS section: the hull row
REPAIR, BUILD, UPGRADE, HARDPOINT = 1, 2, 3, 4      # Job.kind (SYSTEMS `job`)
OP_QUERY, OP_REPAIR, OP_BUILD, OP_STOP = 0, 1, 2, 3
OP_PART, OP_UPGRADE, OP_LOAD, OP_HARDPOINT, OP_STOP_SLOT = 4, 5, 6, 7, 8
OP_POWER = 9      # alloy byte: 0 offline, 1 online
F_FIGHT, F_STATION, F_DOCKED = 0x01, 0x02, 0x04


@dataclass
class Job:
    kind: int
    section: int               # HULL for the hull row
    slot: int
    alloy: int                 # REPAIR: what it is paid in; BUILD: the new alloy;
    #                            UPGRADE: the stat
    need: float = 0.0          # BUILD / UPGRADE / HARDPOINT: s of work at the base rate
    done: float = 0.0          # ... s of work done
    level: int = 0             # UPGRADE: the level it brings the stat to
    paid: int = 0              # UPGRADE: credits (back if stopped)
    plates: int = 0            # BUILD / HARDPOINT: plates taken (back if stopped)
    metal: int = 0             # HARDPOINT: the alloy those plates were
    paused: bool = False       # (told the pilot)
    announce: bool = False     # queued behind others: say so when it starts


def _name(s: Ship, section: int, slot: int) -> str:
    if section == HULL:
        return "the hull"
    return f"the {SECTION_NAMES[section]} {PARTS[s.design.slots[section][slot]].name.lower()}"


def switch(s: Ship, st: PlayerState) -> None:
    """The ship's modules follow the pilot's switches (offline_slots). Each
    step: the hull may be another one since (a refit, a duel, a drill)."""
    off = st.offline_slots
    for m in s.hull.modules:
        m.off = bool(off) and off.get((m.section, m.slot)) == m.part and switchable(m.part)
    if off and s.weapons:
        # the selected type switched off: the next one that is on
        n, at = len(s.weapons), s.weapon_sel % len(s.weapons)
        on = [k for k in range(n) if not s.hull.modules[s.weapons[k].module_index].off]
        if on and all(s.weapons[k].part != s.weapons[at].part for k in on):
            s.weapon_sel = min(on, key=lambda k: (k - at) % n)


def _part(s: Ship, section: int, slot: int) -> int:
    try:
        return s.design.slots[section][slot]
    except (IndexError, TypeError):
        return 0


def _what(s: Ship, job: Job) -> str:
    if job.kind == HARDPOINT:
        return f"a {SECTION_NAMES[job.section]} hardpoint"
    if job.kind == UPGRADE:
        return f"{_name(s, job.section, job.slot)}'s {STATS[job.alloy].name.lower()}"
    return _name(s, job.section, job.slot)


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


def _take(s: Ship, item: int, n: int = 1) -> bool:
    if s.cargo.get(item, 0) < n:
        return False
    s.cargo[item] -= n
    if not s.cargo[item]:
        del s.cargo[item]
    return True


def _take_plate(s: Ship, alloy: int, n: int = 1) -> bool:
    return _take(s, ALLOYS[alloy].item, n)


def _say(sim: Sim, s: Ship, text: str) -> None:
    sim.send(s.id, P.Msg(Channel.SYSTEM, text[:60]))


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


def _refund(sim: Sim, s: Ship, st: PlayerState, job: Job) -> None:
    """Give back what an unfinished job took."""
    if job.kind == BUILD and job.plates:
        item = ALLOYS[job.alloy].item
        s.cargo[item] = s.cargo.get(item, 0) + job.plates
        sim._cargo_changed(s)
    elif job.kind == HARDPOINT:
        s.cargo[ItemId.HARDPOINT_KIT] = s.cargo.get(ItemId.HARDPOINT_KIT, 0) + 1
        if job.plates:
            item = ALLOYS[job.metal].item         # (the hull may be another by now)
            s.cargo[item] = s.cargo.get(item, 0) + job.plates
        sim._cargo_changed(s)
    elif job.kind == UPGRADE and job.paid and job.alloy in POINT_STATS:
        st.points[POINT_STATS[job.alloy]] += job.paid
        st.record_dirty = True
    elif job.kind == UPGRADE and job.paid:
        st.credits += job.paid
        st.credits_dirty = True


def stop(sim: Sim, s: Ship, st: PlayerState, text: str | None = None) -> None:
    """End the current job (what it took comes back); the next one starts."""
    if not st.jobs:
        return
    _refund(sim, s, st, st.jobs.pop(0))
    if text:
        _say(sim, s, text)


def stop_all(sim: Sim, s: Ship, st: PlayerState, text: str | None = None) -> None:
    """Empty the queue, giving everything back."""
    while st.jobs:
        _refund(sim, s, st, st.jobs.pop(0))
    if text:
        _say(sim, s, text)


def _queue(st: PlayerState, job: Job) -> str | None:
    """Add a job; a reason if it cannot be."""
    if len(st.jobs) >= QUEUE_MAX:
        return f"The queue is full ({QUEUE_MAX} jobs)."
    if any((j.kind, j.section, j.slot, j.alloy if j.kind == UPGRADE else 0)
           == (job.kind, job.section, job.slot, job.alloy if job.kind == UPGRADE else 0)
           for j in st.jobs):
        return "Already in the queue."
    job.announce = bool(st.jobs)
    st.jobs.append(job)
    return None


def _queued(st: PlayerState, verb: str) -> str:
    return verb if len(st.jobs) == 1 else f"Queued ({len(st.jobs) - 1} ahead): {verb[0].lower()}" \
        + verb[1:]


def start(sim: Sim, s: Ship, st: PlayerState, op: int, section: int, slot: int,
          alloy: int) -> str:
    """A SYSTEMS_OP from the pilot. Returns the line for SYSTEMS `text`."""
    if op == OP_QUERY:
        return ""
    if op == OP_POWER:
        key = (section, slot)
        if alloy:
            if not _part(s, section, slot):
                return "No part there."
            if st.offline_slots.pop(key, None) is not None:
                st.record_dirty = True
                switch(s, st)
            return f"{_name(s, section, slot).capitalize()} set online."[:60]
        else:
            part = _part(s, section, slot)
            if not part:
                return "No part there."
            if not switchable(part):
                return "Only weapons, shields, cloak and teleporter switch off."
            st.offline_slots[key] = int(part)
            st.record_dirty = True
            switch(s, st)
            return f"{_name(s, section, slot).capitalize()} set offline."[:60]
    if op in (OP_STOP, OP_STOP_SLOT):
        job = next(iter(_of_kind(st, op == OP_STOP_SLOT)), None)
        if job is None:
            return "No job under way."
        what = _what(s, job)
        st.jobs.remove(job)
        _refund(sim, s, st, job)
        return f"Stopped work on {what}."[:60]
    if st.fight is not None or s.spar:
        return "Not during a fight."
    if s.destroyed:
        return "Not now."
    if op == OP_HARDPOINT:
        return _order_hardpoint(sim, s, st, section)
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
        if s.cargo.get(ALLOYS[pay].item, 0) <= 0 and \
                st.repair_credit.get((section, slot), 0.0) <= 1e-6:
            return f"Needs {ALLOYS[pay].name.lower()} plates in the hold."
        why = _queue(st, Job(REPAIR, section, slot, pay))
        return why or _queued(st, f"Repairing {_name(s, section, slot)}.")[:60]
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
        why = _queue(st, Job(BUILD, section, slot, alloy,
                             need=_tonnes(s, section, slot) * BUILD_S_PER_TONNE, plates=n))
        if why:
            return why
        _take_plate(s, alloy, n)
        sim._cargo_changed(s)
        return _queued(st, f"Rebuilding {'the hull ' if section == HULL else ''}in "
                           f"{ALLOYS[alloy].name.lower()}: {n} plates.")[:60]
    return "Unknown order."


def _order_hardpoint(sim: Sim, s: Ship, st: PlayerState, section: int) -> str:
    if not 0 <= section < NSECT:
        return "No such section."
    if not near_station(sim, s):
        return "Fitting a hardpoint needs a station."
    pending = sum(1 for j in st.jobs if j.kind == HARDPOINT and j.section == section)
    if len(s.design.slots[section]) + pending >= FRAMES[s.design.frame].room:
        return f"The {SECTION_NAMES[section]} has no room for more."
    if s.cargo.get(ItemId.HARDPOINT_KIT, 0) <= 0:
        return "Needs a hardpoint kit in the hold."
    n = slot_plates(s.design.frame)
    alloy = ALLOYS[s.design.hull_alloy]
    if s.cargo.get(alloy.item, 0) < n:
        return f"Needs {n} {alloy.name.lower()} plates."
    job = Job(HARDPOINT, section, len(s.design.slots[section]) + pending, 0, need=HARDPOINT_S,
              plates=n, metal=s.design.hull_alloy)
    why = _queue(st, job)
    if why:
        return why
    _take(s, ItemId.HARDPOINT_KIT)
    _take_plate(s, s.design.hull_alloy, n)
    sim._cargo_changed(s)
    return _queued(st, f"Fitting a {SECTION_NAMES[section]} hardpoint: {n} plates.")[:60]


def _finish(sim: Sim, s: Ship, st: PlayerState, job: Job) -> str:
    """The job's work goes into the ship. Returns the line to tell the pilot."""
    what = _what(s, job)
    if job.kind == BUILD:
        if job.section == HULL:
            d = s.design.with_hull_alloy(job.alloy)
            s.design = d
            s.hull.rebuild_hull(d)
        else:
            d = s.design.with_alloy(job.section, job.slot, job.alloy)
            s.design = d
            s.hull.rebuild(d, job.section, job.slot)
        text = f"Rebuilt {what} in {ALLOYS[job.alloy].name.lower()}."
    elif job.kind == UPGRADE:
        d = s.design.with_level(job.section, job.slot, job.alloy, job.level)
        s.design = d
        s.hull.refresh(d)
        sim.rearm(s)
        text = f"Upgraded {what} to level {job.level}."
    else:                                    # HARDPOINT
        d = s.design.with_extra_slot(job.section)
        s.design = d
        s.hull.refresh(d)
        text = f"Fitted {what}: refit [window] to use it."
    st.design_dirty = True
    return text


def _waits(sim: Sim, s: Ship, job: Job) -> bool:
    """True while the job's place rules keep it from progressing."""
    return (job.kind == UPGRADE and s.docked is None
            or job.kind == HARDPOINT and not near_station(sim, s))


def step(sim: Sim, s: Ship, st: PlayerState) -> None:
    """One tick of the current job, if any."""
    if not st.jobs:
        return
    if s.destroyed:
        st.jobs.clear()
        return
    job = st.jobs[0]
    if st.fight is not None or s.spar:
        if not job.paused:
            job.paused = True
            _say(sim, s, "Workshop: work paused for the fight.")
        return
    if _waits(sim, s, job):
        # a job that needs a dock or a station lets one that doesn't go first
        nxt = next((j for j in st.jobs[1:] if not _waits(sim, s, j)), None)
        if nxt is not None:
            st.jobs.remove(nxt)
            st.jobs.insert(0, nxt)
            nxt.announce = True
            step(sim, s, st)
            return
        if not job.paused:
            job.paused = True
            _say(sim, s, f"Workshop: {_what(s, job)} waits for "
                         f"{'a dock' if job.kind == UPGRADE else 'a station'}.")
        return
    if job.paused:
        job.paused = False
        _say(sim, s, "Workshop: back to work.")
    if job.announce:
        job.announce = False
        _say(sim, s, f"Workshop: now on {_what(s, job)}.")
    if job.kind in (BUILD, UPGRADE, HARDPOINT):
        speed = STATION_SPEEDUP if job.kind != BUILD or near_station(sim, s) else 1.0
        job.done += sim.dt * speed
        if job.done >= job.need:
            st.jobs.pop(0)
            _say(sim, s, _finish(sim, s, st, job))
            _start_next(st)
        return
    if s.docked is not None:
        st.jobs.pop(0)                       # the station is repairing it anyway
        _start_next(st)
        return
    miss, per_plate = _deficit(s, job.section, job.slot)
    key = (job.section, job.slot)
    if miss <= 0:
        st.jobs.pop(0)
        _say(sim, s, f"Repaired {_name(s, job.section, job.slot)}.")
        _start_next(st)
        return
    rate = HULL_POINTS_PER_S if job.section == HULL else 1.0 / REPAIR_S_PER_POINT
    pts = min(miss, rate * sim.dt)
    credit = st.repair_credit.get(key, 0.0)
    if credit < pts - 1e-6:                  # (float drift must not cost a plate)
        if not _take_plate(s, job.alloy):
            st.jobs.pop(0)
            _say(sim, s, f"Repair stopped: out of {ALLOYS[job.alloy].name.lower()} plates.")
            _start_next(st)
            return
        sim._cargo_changed(s)
        credit += per_plate
    st.repair_credit[key] = max(0.0, credit - pts)
    _mend(s, job.section, job.slot, pts)


# ---- the queue between sessions (Sim.ship_state, Sim.launch) ------------------------

_SAVED = ("kind", "section", "slot", "alloy", "level", "paid", "plates", "metal")


def save_jobs(st: PlayerState) -> list[dict]:
    """The queue, JSON-ready."""
    return [{**{k: int(getattr(j, k)) for k in _SAVED}, "need": j.need, "done": j.done}
            for j in st.jobs]


def _load_job(raw) -> Job:
    """One saved job. ValueError if it makes no sense."""
    if not isinstance(raw, dict):
        raise ValueError("not a job")
    v = {k: raw.get(k, 0) for k in _SAVED}
    if any(isinstance(x, bool) or not isinstance(x, int) or x < 0 for x in v.values()):
        raise ValueError("not a number")
    need, done = raw.get("need"), raw.get("done")
    for x in (need, done):
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x < 0:
            raise ValueError("bad time")
    job = Job(need=float(need), done=min(float(done), float(need)), **v)
    known = STATS if job.kind == UPGRADE else ALLOYS
    if (job.kind not in (REPAIR, BUILD, UPGRADE, HARDPOINT) or job.alloy not in known
            or job.metal not in ALLOYS
            or not (job.section < NSECT or job.section == HULL and job.kind in (REPAIR, BUILD))
            or job.kind == UPGRADE and not 1 <= job.level <= max_level(
                job.alloy, extra=ADVANCED_RANKS * LEVELS_PER_RANK)):
        raise ValueError("no such work")
    return job


def _fits(s: Ship, job: Job) -> bool:
    """The ship still has what the job works on."""
    if job.section == HULL:
        return True
    if job.kind == HARDPOINT:
        return len(s.design.slots[job.section]) < FRAMES[s.design.frame].room
    part = _part(s, job.section, job.slot)
    return bool(part) and (job.kind != UPGRADE or job.alloy in PARTS[part].tech.upgrades)


def load_jobs(s: Ship, rows) -> list[Job]:
    """The saved queue; what makes no sense is left out."""
    jobs = []
    for raw in (rows if isinstance(rows, list) else [])[:QUEUE_MAX]:
        try:
            jobs.append(_load_job(raw))
        except ValueError as e:
            log.warning("%s: saved workshop job dropped (%s): %r", s.name, e, raw)
    return jobs


def take_up(sim: Sim, s: Ship, st: PlayerState, jobs: list[Job], away: float) -> list[str]:
    """The queue goes on aboard the ship it was for, after `away` seconds
    signed off: docked, the station's crew worked through them; elsewhere
    the work waited. Returns what they finished."""
    def fits(j: Job) -> bool:                    # (nor past the top level, if that has come down)
        return _fits(s, j) and (j.kind != UPGRADE or j.level <= AD.top(st, _part(s, j.section, j.slot), j.alloy))
    st.jobs = [j for j in jobs if fits(j)]
    for j in jobs:
        if not fits(j):
            _refund(sim, s, st, j)
    told: list[str] = []
    if s.docked is not None:
        while st.jobs:
            job = st.jobs[0]
            if job.kind != REPAIR:               # (the station does the repairs)
                took = min(away, max(0.0, job.need - job.done) / STATION_SPEEDUP)
                away -= took
                job.done += took * STATION_SPEEDUP
                if job.done < job.need - 1e-6:
                    break
                told.append(_finish(sim, s, st, job))
            st.jobs.pop(0)
    if st.jobs:
        st.jobs[0].announce = True
    return told


def _start_next(st: PlayerState) -> None:
    """(The next job says so when it starts: Job.announce.)"""


def _left(sim: Sim, s: Ship, job: Job) -> float:
    if job.kind == REPAIR:
        miss, _ = _deficit(s, job.section, job.slot)
        return miss / (HULL_POINTS_PER_S if job.section == HULL else 1.0 / REPAIR_S_PER_POINT)
    speed = STATION_SPEEDUP if job.kind != BUILD or near_station(sim, s) else 1.0
    return (job.need - job.done) / speed


def _of_kind(st: PlayerState, slots: bool) -> list[Job]:
    """The queue's hardpoints, or everything else, in order."""
    return [j for j in st.jobs if (j.kind == HARDPOINT) == slots]


def _wait(sim: Sim, s: Ship, st: PlayerState, job: Job) -> int:
    """s until this job is done, with those that go before it."""
    ahead = [j for j in st.jobs[:st.jobs.index(job)] if not _waits(sim, s, j)]
    return min(0xFFFF, round(sum(_left(sim, s, j) for j in (*ahead, job))))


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
        raw_plates = build_plates(p.id)
        offline_flag = 0x80 if st.offline_slots.get((int(sec), slot)) == p.id and switchable(p.id) else 0
        rows.append(P.SystemRow(int(sec), slot, p.id, s.design.alloy(sec, slot),
                                max(0, min(100, round(health * 100))),
                                (raw_plates & 0x7F) | offline_flag,
                                min(0xFFFF, round(p.mass * BUILD_S_PER_TONNE / speed))))
    work, slots = _of_kind(st, False), _of_kind(st, True)
    job = work[0] if work else None
    pending = [sum(1 for j in st.jobs if j.kind == HARDPOINT and j.section == k)
               for k in range(NSECT)]
    mask = sum(1 << k for k in range(NSECT)
               if len(s.design.slots[k]) + pending[k] < FRAMES[s.design.frame].room)
    return P.Systems(flags, plates, job.kind if job else 0, job.section if job else 0,
                     job.slot if job else 0, job.alloy if job else 0,
                     _wait(sim, s, st, job) if job else 0,
                     round(100 * have / full) if full else 0,
                     rows, text, hull_alloy=s.design.hull_alloy,
                     hull_plates=min(0xFFFF, hull_plates(s.design.frame)),
                     hull_build_s=min(0xFFFF, round(_tonnes(s, HULL, 0) * BUILD_S_PER_TONNE
                                                    / speed)),
                     queued=max(0, len(work) - 1),
                     kits=min(0xFFFF, s.cargo.get(ItemId.HARDPOINT_KIT, 0)),
                     slot_plates=min(0xFFFF, slot_plates(s.design.frame)), slot_mask=mask,
                     slot_jobs=len(slots), slot_section=slots[0].section if slots else 0,
                     slot_left=_wait(sim, s, st, slots[0]) if slots else 0)


# ---- a part's stats (PART) -------------------------------------------------------


def _upgrade(sim: Sim, s: Ship, st: PlayerState, section: int, slot: int, stat: int) -> str:
    part = PARTS[_part(s, section, slot)]
    if stat not in part.tech.upgrades:
        return "That stat cannot be upgraded."
    if s.docked is None:
        return "Dock at a station to upgrade."
    if st.fight is not None or s.spar:
        return "Not during a fight."
    queued = sum(1 for j in st.jobs if j.kind == UPGRADE and (j.section, j.slot, j.alloy)
                 == (section, slot, stat))
    level = s.design.level(section, slot, stat) + queued + 1
    if level > AD.top(st, part.id, stat):
        return "Already at the top level."
    points = POINT_STATS.get(stat)
    cost = 1 if points else AD.upgrade_price(st, part.id, stat, level)
    if points and st.points[points] < cost:
        return f"Needs a {points} point."
    if not points and st.credits < cost:
        return f"Needs {cost} credits."
    job = Job(UPGRADE, section, slot, stat, need=upgrade_seconds(part.mass, level),
              level=level, paid=cost)
    if len(st.jobs) >= QUEUE_MAX:
        return f"The queue is full ({QUEUE_MAX} jobs)."
    job.announce = bool(st.jobs)
    st.jobs.append(job)
    if points:
        st.points[points] -= cost
        st.record_dirty = True
    else:
        st.credits -= cost
        st.credits_dirty = True
    return _queued(st, f"Upgrading {STATS[stat].name.lower()} to level {level}: {cost} "
                       + (f"{points} point." if points else "cr."))


def _load(sim: Sim, s: Ship, section: int, slot: int, item: int) -> str:
    w = next((w for w in s.weapons if (w.section, w.slot) == (section, slot)), None)
    if w is None or not isinstance(w.tech, Launcher):
        return "Not a launcher."
    mun = MUNITIONS.get(item)
    if mun is None or mun.family != w.tech.family:
        return "It cannot fire that."
    if w.munition == item:
        return f"Already loaded with {ITEMS[item].name.lower()}s."
    if w.mag and w.munition:                    # the old rounds go back to the hold
        s.cargo[w.munition] = s.cargo.get(w.munition, 0) + w.mag
    w.munition, w.mag, w.reload, w.salvo = item, 0, 0, 0
    s.loadout[(section, slot)] = item
    sim._fit_cargo(s, sell=True)
    sim._cargo_changed(s)
    return f"Loading {ITEMS[item].name.lower()}s."[:60]


def part_msg(sim: Sim, pid: int, op: int, section: int, slot: int, arg: int) -> P.PartInfo:
    """SYSTEMS_OP ops 4-6: a part's stats, and upgrading or loading it."""
    s = sim.ships.get(pid)
    st = sim.players.get(pid)
    if s is None or st is None or s.destroyed:
        return P.PartInfo(section, slot, text="No ship.")
    pid_ = _part(s, section, slot)
    if not pid_:
        return P.PartInfo(section, slot, text="No part there.")
    text = ""
    if op == OP_UPGRADE:
        text = _upgrade(sim, s, st, section, slot, arg)
    elif op == OP_LOAD:
        text = _load(sim, s, section, slot, arg)
    part = PARTS[pid_]
    alloy = s.design.alloy(section, slot)
    tech = s.design.tech_at(section, slot, s.hull.gains)
    m = s.hull.module_at(section, slot)
    if part.id == PartId.ARMOR:
        x = s.hull.sections[section]
        health = x.armor / x.max_armor if x.max_armor else 1.0
        hp, max_hp = round(x.armor), round(x.max_armor)
    else:
        health = m.health if m is not None else 1.0
        hp, max_hp = (round(m.hp), round(m.max_hp)) if m is not None else (0, 0)
    lines = [("Mass", f"{part.mass} t"),
             ("Power", f"{part.power:+.1f} PU/s" if part.power else "none")] + tech.lines() + HV.now(sim, s, tech)
    if m is not None:
        emp = f"offline {m.scrambled:.0f} s" if m.alive and m.scrambled > 0 else \
            f"{m.holds:.0f}, takes {resist(alloy, 'electric'):.0%}"
        lines.insert(2, ("EMP limit", emp))
        if tech.fed_by and (free := s.hull.gains.get(tech.fed_by, 0)):
            lines.insert(3, ("Boost", f"+{free} level{'s' if free > 1 else ''}"))
        if isinstance(tech, Launcher):               # (a full page: the calculator shows 10 beside the rounds)
            lines = [x for x in lines if x[0] != "Family"]
    ups = []
    for stat in tech.upgrades:
        queued = sum(1 for j in st.jobs if j.kind == UPGRADE and (j.section, j.slot, j.alloy)
                     == (section, slot, stat))
        lvl = s.design.level(section, slot, stat) + queued
        top = AD.top(st, part.id, stat)
        nxt = lvl + 1
        ups.append(P.PartUpgrade(stat, STATS[stat].name, lvl, top,
                                 (P.COST_POINTS | 1 if stat in POINT_STATS else
                                  AD.upgrade_price(st, part.id, stat, nxt)) if nxt <= top else 0,
                                 min(0xFFFF, round(upgrade_seconds(part.mass, nxt)
                                                   / STATION_SPEEDUP)) if nxt <= top else 0))
    munition, muns = 0, []
    w = next((w for w in s.weapons if (w.section, w.slot) == (section, slot)), None)
    if w is not None and isinstance(w.tech, Launcher):
        munition = w.munition
        muns = [P.PartMunition(i, ITEMS[i].name, min(0xFFFF, s.cargo.get(i, 0)))
                for i in munitions_for(w.tech.family)
                if ITEMS[i].stocked or s.cargo.get(i) or i == w.munition]
        lines += MUNITIONS[w.munition].faster(tech.speed).lines()
    return P.PartInfo(section, slot, part.id, alloy, max(0, min(100, round(health * 100))),
                      min(0xFFFF, hp), min(0xFFFF, max_hp),
                      tuple(round(100 * resist(alloy, k)) for k in
                            ("thermal", "kinetic", "explosive")),
                      lines, ups, munition, muns, text)


__all__ = ["Job", "part_msg", "start", "step", "stop", "stop_all", "systems_msg"]
