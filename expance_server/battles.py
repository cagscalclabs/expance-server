"""Battle films: every fight a pilot is in is recorded, and afterwards
composed into a short third-person video for the website's World Map page.

Three parts, all in this module except the compositor:

* ``Recorder`` runs in the game process, once a tick, after the sim has
  stepped. A shot fired by or at a pilot (a new bolt or rocket, or a hit)
  starts a battle at that spot; further action within BATTLE_JOIN of it
  joins the same battle. While it lasts, the ships in it (and any other
  ship within BATTLE_FIELD of the action), the bolts, the rockets and the
  new explosions are written each tick to a temporary file (gzip, one JSON
  line a tick). BATTLE_QUIET ticks without action end the battle, unless
  a pilot in it is still engaged (Sim.engaged: a hostile within sensor
  range, circling, lining up, missing), which goes on until it breaks up.
  At BATTLE_MAX_TICKS a recording closes, the fight over or not. Fights
  against a practice drone and tests of a station's defenses (drill.py)
  are not recorded, and nor are scraps too short
  or without a single hit. A battle a starbase had a part in goes straight to
  the FilmMaker; any other, over, is only *offered*: its pilots are
  told they can press [sto->] (ACTION 11) within OFFER_TICKS to have it
  filmed. If one of them does, the recording goes to the FilmMaker; if
  nobody does, it is deleted.
* ``FilmMaker`` is a background thread holding a queue of finished
  recordings. For each it runs the compositor (battlefilm.py) as a child
  process at low priority, one at a time and only while the server is not
  short of CPU or memory: the rendering then never competes with the game
  loop for Python's interpreter lock. The compositor renders on the GPU
  (OpenGL) and encodes H.264 with ffmpeg.
* ``FilmLibrary`` is the finished films in ``{data dir}/battles``: a video,
  a poster image and a JSON record each. Their total is capped (4 GiB by
  default); the oldest films go first.

Ships are always drawn with the stock art (DEFAULT_ART.md): a recording
holds the frame's stock model number, never a player's custom model.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import vec as V
from .clock import TICK_RATE, seconds, ticks
from .protocol import BodyKind, ContactKind
from .sim import body_name
from .spatial import SpatialIndex

STARBASE = ContactKind.STARBASE

log = logging.getLogger("expance.battles")

FORMAT = 3                    # recording format (battlefilm.FORMATS); 3 adds the rounds' targets
BATTLE_QUIET = ticks(10)      # without a shot or a hit: the battle is over
BATTLE_TAIL = ticks(3)        # kept after the last action (the wreck burning out)
BATTLE_MIN_TICKS = ticks(3)   # shorter scraps are not filmed
BATTLE_MAX_TICKS = ticks(300)  # 5 min: then the recording closes; more fighting starts a new one
BATTLE_JOIN = 15_000.0        # m: action this close to a battle's centre is part of it
BATTLE_FIELD = 20_000.0       # m: other ships this close to the centre are filmed too
MAX_SHIPS = 24                # ships recorded per tick, nearest the action first
MAX_BOLTS = 160
MAX_ROCKETS = 48
MAX_BATTLES = 8               # recorded at once (one per cluster of action)
JUMP = 5_000.0                # m in a tick: a respawn or warp, not flight (the track restarts)
BODY_RANGE = 400_000.0        # m: stations (and any planet) this close appear in the film
BODY_MIN_ANGLE = 0.0015       # rad: farther planets appear while at least this big (~1 px)
OFFER_TICKS = ticks(30)       # for a pilot to ask for the film of a battle just over
FILM_NOW = "Filming it: watch for it on the World Map page."
FILM_NIGHTLY = "Film queued: on the World Map after tonight's restart."
OFFER_TEXT = "Battle over: press [sto] within 30 s to film it."
OFFER_ON_TEXT = "Still fighting: [sto] within 30 s films the last 5 min."
MAX_PENDING = 16              # recordings waiting for the compositor (more: the newest are dropped)
NIGHTLY_PENDING = 40          # ... on a server that makes its films in the nightly restart
DEFAULT_QUOTA = 4 << 30       # bytes of finished films kept
COMPOSE_TIMEOUT = 45 * 60     # s for one film
BUSY_SHARE = 0.80             # container CPU or memory share above which films wait
BUSY_WAIT = 15.0              # s between looks at the load while waiting
FILM_ID = re.compile(r"^[0-9a-f]{16}$")
FILM_BACKENDS = ("auto", "gpu", "software", "off")


def _r(v: float, k: int = 1) -> float:
    return round(float(v), k)


def _vec(v: V.Vec, k: int = 1) -> list[float]:
    return [_r(v[0], k), _r(v[1], k), _r(v[2], k)]


@dataclass
class _Anchor:
    """Where a battle began. It moves with the body the fight is near
    (`ref`, Sim.frame_at), so the film sees the fight, not Earth's orbit."""
    sx: int
    sy: int
    pos: V.Vec
    ref: int = -1
    base: V.Vec = V.ZERO         # the ref body's position when it began
    start: V.Vec = V.ZERO        # pos then

    def follow(self, sim) -> None:
        if self.ref >= 0:
            now = sim.where(self.sx, self.sy)[self.ref]
            self.pos = V.add(self.start, V.sub(now, self.base))

    def tow(self, d: V.Vec) -> None:
        """A boss's wake (Sim._boss_wakes) carried the whole fight by d."""
        self.start, self.pos = V.add(self.start, d), V.add(self.pos, d)


@dataclass
class Battle:
    """One battle being recorded. Positions in the file are metres from
    `anchor` (where it began), so they stay small and need no sector maths."""
    id: str
    anchor: _Anchor
    start: int                       # tick of the first action
    last: int                        # tick of the latest
    path: Path
    fh: object                       # the open gzip text stream
    centre: V.Vec = V.ZERO           # of the action, relative to the anchor
    participants: set[int] = field(default_factory=set)
    players: dict[int, str] = field(default_factory=dict)    # id -> callsign
    foes: set[int] = field(default_factory=set)              # Vex in it
    last_pos: dict[int, V.Vec] = field(default_factory=dict)
    gone: set[int] = field(default_factory=set)              # destroyed (counted once)
    shots: int = 0
    hits: int = 0
    kills: int = 0
    losses: int = 0                  # pilots' ships destroyed
    ticks: int = 0                   # ticks written
    has_station: bool = False        # a player starbase is involved


@dataclass
class Offer:
    """A battle over, held for OFFER_TICKS while its pilots may ask for a film."""
    id: str
    path: Path                       # {id}.held.gz
    players: set[int]
    expires: int                     # sim tick
    kept: bool = False               # a pilot asked: queued for filming


class Recorder:
    """Watches the sim for combat and records each battle to a temporary
    file in `rec_dir`. A finished recording worth filming is offered to its
    pilots (`notices`, for the server to send); `done(path)` is called with
    it once one of them asks for the film (`keep`)."""

    def __init__(self, rec_dir: Path, done: Callable[[Path], None],
                 world: str = "", clock: Callable[[], float] = time.time) -> None:
        self.rec_dir = Path(rec_dir)
        self.rec_dir.mkdir(parents=True, exist_ok=True)
        self.done = done
        self.world = world
        self.clock = clock
        self.battles: list[Battle] = []
        self.offers: list[Offer] = []
        self.notices: list[tuple[int, str]] = []     # (pilot, text) to send
        self.prev_bolts: set[int] = set()
        self.prev_rockets: set[int] = set()
        self.failed = False
        self.full: Callable[[], bool] = lambda: False    # no room for another film
        self.answer = FILM_NOW                           # to a pilot who asks for one

    # ---- per tick
    def observe(self, sim) -> None:
        self._expire(sim.ticks)
        if self.failed:
            return
        try:
            self._observe(sim)
        except OSError as e:          # a full disk must not stop the game
            log.error("battle recording failed (%s): recording is off until restart", e)
            self.failed = True
            for b in self.battles:
                self._abandon(b)
            self.battles = []

    def _observe(self, sim) -> None:
        for b in self.battles:
            b.anchor.follow(sim)
            d = next((sim.towed[i] for i in b.participants if i in sim.towed), None)
            if d is not None:
                b.anchor.tow(d)
        bolts = sim.bolts
        rockets = sim.rockets
        new_bolts = [b for i, b in bolts.items() if i not in self.prev_bolts]
        new_rockets = [r for i, r in rockets.items() if i not in self.prev_rockets]
        self.prev_bolts = set(bolts)
        self.prev_rockets = set(rockets)
        if not (new_bolts or new_rockets or self.battles or sim.effects):
            return
        for b in new_bolts:
            self._action(sim, b.sx, b.sy, b.pos, (b.owner, b.target), shot=True)
        for r in new_rockets:
            self._action(sim, r.sx, r.sy, r.pos, (r.owner, r.target), shot=True)
        for e in sim.effects:
            if e.age == 0:
                self._action(sim, e.sx, e.sy, e.pos, (e.on,), hit=True)
        self._merge()
        # All frames read the same settled world. Index it once for simultaneous
        # fights, keeping the direct path for a single recording.
        indexes = None
        if len(self.battles) > 1:
            indexes = (SpatialIndex(sim.ships.values()), SpatialIndex(sim.bolts.values()),
                       SpatialIndex(sim.rockets.values()),
                       SpatialIndex(e for e in sim.effects if e.age == 0))
        for b in list(self.battles):
            quiet = sim.ticks - b.last
            on = quiet < BATTLE_QUIET or any(sim.engaged(i) for i in b.participants
                                             if i in sim.players and not sim.drills.testing(i))
            if not on or sim.ticks - b.start >= BATTLE_MAX_TICKS:
                self._finish(b, sim, on)
            else:
                self._frame(b, sim, indexes)

    def _filmable(self, sim, ids) -> bool:
        """Action by or at a pilot (or a player starbase), and not practice."""
        ships = [sim.ships.get(i) for i in ids if i]
        if any(s is not None and s.practice for s in ships):
            return False
        return any(s is not None and (s.is_player or s.kind == STARBASE) for s in ships)

    def _action(self, sim, sx: int, sy: int, pos: V.Vec, ids, shot: bool = False,
                hit: bool = False) -> None:
        # the battle one of these ships is already in, wherever the shot is
        # (reinforcements open fire from far off; a chase drifts), else the
        # nearest within BATTLE_JOIN
        if any(i and (s := sim.ships.get(i)) is not None and s.warp for i in ids):
            return                           # at warp (a Ghost's chase): no place to film it from
        if any(i and sim.drills.testing(i) for i in ids):
            return                           # a test of a station's defenses (drill.py), not a battle
        best, bd, shared = None, BATTLE_JOIN, False
        who = {i for i in ids if i}
        for b in self.battles:
            if abs(sx - b.anchor.sx) > 1 or abs(sy - b.anchor.sy) > 1:
                continue
            d = V.dist(sim.rel_to(b.anchor, sx, sy, pos), b.centre)
            mine = bool(who & b.participants)
            if (mine and (not shared or d < bd)) or (not shared and not mine and d <= bd):
                best, bd, shared = b, d, mine or shared
        if best is None:
            if not shot or not self._filmable(sim, ids) or len(self.battles) >= MAX_BATTLES:
                return
            best = self._open(sim, sx, sy, pos)
        elif any(i and (s := sim.ships.get(i)) is not None and s.practice for i in ids):
            return
        best.last = sim.ticks
        best.shots += shot
        best.hits += hit
        for i in ids:
            s = sim.ships.get(i) if i else None
            if s is not None and not s.destroyed and s.kind != STARBASE:
                best.participants.add(i)
            elif s is not None and s.kind == STARBASE:
                best.has_station = True

    def _merge(self) -> None:
        """Two battles under way with a ship in common are one battle: the
        one recorded longer carries on with everything the other knew (its
        ships are recorded wherever they are, being participants now)."""
        i = 0
        while i < len(self.battles):
            a = self.battles[i]
            for b in self.battles[i + 1:]:
                if (a.participants & b.participants and abs(a.anchor.sx - b.anchor.sx) <= 1
                        and abs(a.anchor.sy - b.anchor.sy) <= 1):
                    keep, drop = (a, b) if a.ticks >= b.ticks else (b, a)
                    keep.participants |= drop.participants
                    keep.players.update(drop.players)
                    keep.foes |= drop.foes
                    keep.gone |= drop.gone
                    keep.start, keep.last = min(keep.start, drop.start), max(keep.last, drop.last)
                    keep.shots += drop.shots
                    keep.hits += drop.hits
                    keep.kills += drop.kills
                    keep.losses += drop.losses
                    self.battles.remove(drop)
                    self._abandon(drop)
                    log.info("battle %s: joined into %s", drop.id, keep.id)
                    i = -1
                    break
            i += 1

    # ---- one battle
    def _open(self, sim, sx: int, sy: int, pos: V.Vec) -> Battle:
        bid = secrets.token_hex(8)
        path = self.rec_dir / f"{bid}.rec.gz.part"
        fh = gzip.open(path, "wt", encoding="ascii", compresslevel=5)
        ref = sim.frame_at(sx, sy, pos)
        base = sim.where(sx, sy)[ref] if ref >= 0 else V.ZERO
        b = Battle(bid, _Anchor(sx, sy, pos, ref, base, pos), sim.ticks, sim.ticks, path, fh)
        fh.write(json.dumps(self._header(sim, b), separators=(",", ":")) + "\n")
        self.battles.append(b)
        log.info("battle %s: recording (sector %d,%d)", bid, sx, sy)
        return b

    def _header(self, sim, b: Battle) -> dict:
        bodies, near_name, near_d = [], "", float("inf")
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                sx, sy = b.anchor.sx + dx, b.anchor.sy + dy
                if not sim.galaxy.valid(sx, sy):
                    continue
                info = sim.galaxy.sector(sx, sy)
                where = sim.where(sx, sy)
                for i, body in enumerate(info.bodies):
                    r = sim.rel_to(b.anchor, sx, sy, where[i])
                    d = V.length(r) - body.radius
                    # what shines (glow.SOURCES) always; planets while they look bigger
                    # than a dot; stations nearby
                    far_ok = body.kind in (BodyKind.STAR, BodyKind.NEBULA, BodyKind.BLACK_HOLE) or (
                        body.kind == BodyKind.PLANET and not (dx or dy)
                        and body.radius / max(V.length(r), 1.0) > BODY_MIN_ANGLE)
                    if not far_ok and (dx or dy or d > BODY_RANGE):
                        continue
                    if body.kind == BodyKind.ASTEROIDS:
                        continue
                    seed = (info.seed16 * 131 + i * 7919) & 0xFFFF
                    bodies.append({"kind": int(body.kind), "pos": _vec(r, 0),
                                   "radius": _r(body.radius, 0), "seed": seed,
                                   "look": body.look, "lum": body.lum})
                    if (dx, dy) == (0, 0) and body.kind != BodyKind.NEBULA and d < near_d:
                        near_name, near_d = body_name(info, i), d
        return {"format": FORMAT, "id": b.id, "world": self.world,
                "sector": [b.anchor.sx, b.anchor.sy], "near": near_name,
                "time": int(self.clock()), "tick_rate": TICK_RATE, "start": b.start,
                "bodies": bodies}

    def _frame(self, b: Battle, sim, indexes=None) -> None:
        # who is in it: the participants, then anything else close by
        ships = []
        cx = cy = cz = 0.0
        n = 0
        for i in list(b.participants):
            s = sim.ships.get(i)
            if s is None or s.docked is not None:
                b.participants.discard(i)
                if s is None and i in b.foes and i not in b.gone:
                    b.gone.add(i)               # a Vex leaves the sim when destroyed
                    b.kills += 1
                continue
            r = sim.rel_to(b.anchor, s.sx, s.sy, s.pos)
            if s.destroyed:
                if i not in b.gone:
                    b.gone.add(i)
                    if s.is_player:
                        b.losses += 1
                    else:
                        b.kills += 1
                continue
            prev = b.last_pos.get(i)
            if i in b.gone and prev is not None and V.dist(prev, r) > JUMP:
                b.participants.discard(i)       # respawned somewhere else
                continue
            cx, cy, cz, n = cx + r[0], cy + r[1], cz + r[2], n + 1
        if n:
            b.centre = (cx / n, cy / n, cz / n)
        if indexes is None:
            nearby_ships, nearby_bolts = sim.ships.values(), sim.bolts.values()
            nearby_rockets, nearby_effects = sim.rockets.values(), sim.effects
        else:
            centre = V.add(b.anchor.pos, b.centre)
            nearby_ships = indexes[0].query(b.anchor, BATTLE_FIELD, centre=centre,
                                             include=b.participants)
            nearby_bolts, nearby_rockets, nearby_effects = (
                index.query(b.anchor, BATTLE_FIELD, centre=centre) for index in indexes[1:])
        for s in nearby_ships:
            if s.docked is not None or s.cloaked or not sim.near(b.anchor, s.sx, s.sy):
                continue                     # (cloaked: not to be seen)
            r = sim.rel_to(b.anchor, s.sx, s.sy, s.pos)
            d = V.dist(r, b.centre)
            part = s.id in b.participants
            if not part and (d > BATTLE_FIELD or s.destroyed or s.practice):
                continue
            ships.append((0 if part else 1, d, s, r))
        ships.sort(key=lambda x: (x[0], x[1]))
        rows = []
        for order, _, s, r in ships[:MAX_SHIPS]:
            part = order == 0
            prev = b.last_pos.get(s.id)
            jump = prev is not None and V.dist(prev, r) > JUMP
            b.last_pos[s.id] = r
            if s.is_player:
                st = sim.players.get(s.id)
                b.players[s.id] = st.name if st is not None else "pilot"
            else:
                b.foes.add(s.id)
            dead = hot = 0
            for k, sec in enumerate(s.hull.sections[:6]):
                if sec.structure <= 0:
                    dead |= 1 << k
                if sec.heat > 60:
                    hot |= 1 << k
            thrust = sim._target_speed(s) > 1.0
            rows.append([s.id, s.model, 0 if s.is_player or s.ally else 1, *_vec(r), *_vec(s.frame.fwd, 3),
                         *_vec(s.frame.up, 3), int(not s.destroyed), int(thrust), dead, hot,
                         int(part), int(jump), int(s.shield > 0.5)])
        bolts = []
        for bo in nearby_bolts:
            if not sim.near(b.anchor, bo.sx, bo.sy):
                continue
            r = sim.rel_to(b.anchor, bo.sx, bo.sy, bo.pos)
            if V.dist(r, b.centre) > BATTLE_FIELD:
                continue
            bolts.append([bo.id, bo.owner, *_vec(r), *_vec(bo.dir, 3), _r(bo.spec.speed, 0),
                          _r(min(bo.spec.streak, bo.travelled), 0), bo.team, bo.spec.style,
                          bo.target])
            if len(bolts) >= MAX_BOLTS:
                break
        rockets = []
        for rk in nearby_rockets:
            if not sim.near(b.anchor, rk.sx, rk.sy):
                continue
            r = sim.rel_to(b.anchor, rk.sx, rk.sy, rk.pos)
            if V.dist(r, b.centre) > BATTLE_FIELD:
                continue
            rockets.append([rk.id, rk.owner, *_vec(r), *_vec(rk.vel, 1), int(rk.fuel > 0),
                            rk.spec.style, rk.target])
            if len(rockets) >= MAX_ROCKETS:
                break
        effects = []
        for e in nearby_effects:
            if e.age != 0 or not sim.near(b.anchor, e.sx, e.sy):
                continue
            r = sim.rel_to(b.anchor, e.sx, e.sy, e.pos)
            o = sim.ships.get(e.on) if e.way is not None else None
            if o is not None and sim.near(b.anchor, o.sx, o.sy):
                # on the ship, on the side it was hit: the ship has moved since (or
                # the round went on past it) by more than its own length, at speed
                r = V.add(sim.rel_to(b.anchor, o.sx, o.sy, o.pos), V.mul(e.way, 0.6 * o.radius))
            if V.dist(r, b.centre) > BATTLE_FIELD:
                continue
            effects.append([e.id, e.on, *_vec(r), *_vec(e.vel), e.kind, _r(e.size),
                            int(e.shield), e.victim, e.by])
        # rows (battlefilm.py reads them by position):
        #  s: id model team x y z fwd(3) up(3) alive thrust dead_mask hot_mask part jump shield
        #  b: id owner x y z dir(3) speed streak team style target (0: none; format 3)
        #  r: id owner x y z vel(3) burning style target
        #  e: id on x y z vel(3) kind size shield victim by (DEATH: who died, who killed)
        line = {"t": sim.ticks, "s": rows, "b": bolts, "r": rockets, "e": effects,
                "c": _vec(b.centre, 0)}
        b.fh.write(json.dumps(line, separators=(",", ":")) + "\n")
        b.ticks += 1

    def _finish(self, b: Battle, sim, on: bool = False) -> None:
        """The recording closes. `on`: the fight is not over, only the film full."""
        self.battles.remove(b)
        length = b.last - b.start
        names = sorted(set(b.players.values()))
        if length < BATTLE_MIN_TICKS or b.hits == 0 or (not names and not b.has_station):
            log.info("battle %s: %.1f s, %d hits: too slight to film", b.id, seconds(length), b.hits)
            self._abandon(b)
            return
        trailer = {"end": b.last + BATTLE_TAIL, "last": b.last, "pilots": names,
                   "players": {str(k): v for k, v in b.players.items()},
                   "vex": len(b.foes), "shots": b.shots, "hits": b.hits, "kills": b.kills,
                   "losses": b.losses}
        b.fh.write(json.dumps(trailer, separators=(",", ":")) + "\n")
        b.fh.close()
        held = b.path.with_name(f"{b.id}.held.gz")
        os.replace(b.path, held)
        if b.has_station and not self.full():
            final = held.with_name(f"{b.id}.rec.gz")
            os.replace(held, final)
            log.info("battle %s: over after %.1f s (%s; %d Vex, %d kills): auto-queued (starbase)",
                     b.id, seconds(length), ", ".join(names) or "AI", len(b.foes), b.kills)
            self.done(final)
            # its pilots are told, not asked (and are told again if they press [sto->])
            self.offers.append(Offer(b.id, final, set(b.players), sim.ticks + OFFER_TICKS, kept=True))
            self.notices.extend((pid, self.answer) for pid in sorted(b.players))
        else:
            log.info("battle %s: over after %.1f s (%s; %d Vex, %d kills): offered for filming",
                     b.id, seconds(length), ", ".join(names), len(b.foes), b.kills)
            self.offers.append(Offer(b.id, held, set(b.players), sim.ticks + OFFER_TICKS))
            self.notices.extend((pid, OFFER_ON_TEXT if on else OFFER_TEXT) for pid in sorted(b.players))

    # ---- the pilots' choice
    def take_notices(self) -> list[tuple[int, str]]:
        out, self.notices = self.notices, []
        return out

    def keep(self, pid: int, tick: int) -> str:
        """Pilot `pid` asks for the film of their latest battle (ACTION 11).
        Answers with the text to show them."""
        self._expire(tick)
        mine = [o for o in self.offers if pid in o.players]
        if not mine:
            return "No battle to film: ask within 30 s of one ending."
        o = mine[-1]
        if o.kept:
            return "That battle is being filmed already."
        if self.full():
            return "Too many films are waiting: this one can't be made."
        final = o.path.with_name(f"{o.id}.rec.gz")
        try:
            os.replace(o.path, final)
        except OSError as e:
            log.error("battle %s: cannot keep the recording: %s", o.id, e)
            self.offers.remove(o)
            return "The recording of that battle is lost, sorry."
        o.kept = True
        log.info("battle %s: film asked for by pilot %d", o.id, pid)
        self.done(final)
        return self.answer

    def _expire(self, tick: int) -> None:
        for o in [o for o in self.offers if tick > o.expires]:
            self.offers.remove(o)
            if not o.kept:
                o.path.unlink(missing_ok=True)
                log.info("battle %s: no film asked for, recording deleted", o.id)

    def _abandon(self, b: Battle) -> None:
        try:
            b.fh.close()
        except OSError:
            pass
        try:
            b.path.unlink()
        except OSError:
            pass

    def close(self) -> None:
        """Server stopping: the battles under way are not filmed."""
        for b in self.battles:
            self._abandon(b)
        self.battles = []
        for o in self.offers:                    # nobody asked in time: never filmed
            if not o.kept:
                o.path.unlink(missing_ok=True)
        self.offers = []


# --------------------------------------------------------------------- library
# In a folder, tells the hosting platform's backups (ccl-infrastructure's
# deployer) to leave it out: films are gigabytes that do not compress.
NO_BACKUP = ".nobackup"


class FilmLibrary:
    """The finished films: ``<id>.mp4``, ``<id>.jpg`` and ``<id>.json`` in
    `root`, at most `quota` bytes in all (oldest out first)."""

    def __init__(self, root: Path, quota: int = DEFAULT_QUOTA) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / NO_BACKUP).touch()
        self.quota = quota
        self._lock = threading.Lock()
        self._cache: tuple[float, list[dict]] | None = None

    def path(self, fid: str, ext: str) -> Path | None:
        """The file of film `fid`, if `fid` is a film id and it exists (no
        other path can come out of here)."""
        if not FILM_ID.match(fid) or ext not in ("mp4", "jpg"):
            return None
        p = self.root / f"{fid}.{ext}"
        return p if p.is_file() else None

    def films(self) -> list[dict]:
        """Every film's record, newest first."""
        with self._lock:
            try:
                stamp = self.root.stat().st_mtime
            except OSError:
                return []
            if self._cache is not None and self._cache[0] == stamp:
                return self._cache[1]
            out = []
            for p in self.root.glob("*.json"):
                try:
                    rec = json.loads(p.read_text("utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(rec, dict) and FILM_ID.match(str(rec.get("id", ""))) \
                        and (self.root / f"{rec['id']}.mp4").is_file():
                    out.append(rec)
            out.sort(key=lambda r: (-int(r.get("time", 0)), r["id"]))
            self._cache = (stamp, out)
            return out

    def add(self, rec: dict, video: Path, poster: Path | None) -> None:
        fid = rec["id"]
        os.replace(video, self.root / f"{fid}.mp4")
        if poster is not None and poster.is_file():
            os.replace(poster, self.root / f"{fid}.jpg")
        tmp = self.root / f".{fid}.json.tmp"
        tmp.write_text(json.dumps(rec, ensure_ascii=True), "utf-8")
        os.replace(tmp, self.root / f"{fid}.json")
        self.rotate()

    def size(self) -> int:
        return sum(p.stat().st_size for p in self.root.iterdir() if p.is_file())

    def rotate(self) -> list[str]:
        """Delete the oldest films until the rest fit in the quota."""
        groups: dict[str, list[Path]] = {}
        for p in self.root.iterdir():
            if p.is_file() and p.name != NO_BACKUP:
                groups.setdefault(p.name.split(".")[0] or p.name, []).append(p)
        sizes = {k: sum(p.stat().st_size for p in v) for k, v in groups.items()}
        total = sum(sizes.values())

        def age(k: str) -> float:
            return min(p.stat().st_mtime for p in groups[k])
        gone = []
        for k in sorted(groups, key=age):
            if total <= self.quota:
                break
            for p in groups[k]:
                try:
                    p.unlink()
                except OSError:
                    pass
            total -= sizes[k]
            gone.append(k)
        if gone:
            log.info("battle films: removed %d old film%s to stay under %d MiB",
                     len(gone), "" if len(gone) == 1 else "s", self.quota >> 20)
        return gone

    def tidy(self) -> None:
        """Start-up: drop half-written files and films missing a part."""
        for p in self.root.iterdir():
            if p.name != NO_BACKUP and (p.name.startswith(".") or p.name.endswith(".part")):
                p.unlink(missing_ok=True)
        for p in list(self.root.glob("*.mp4")):
            if not p.with_suffix(".json").is_file():
                p.unlink(missing_ok=True)
                p.with_suffix(".jpg").unlink(missing_ok=True)


# ----------------------------------------------------------------------- maker
class FilmMaker:
    """A thread that turns recordings into films, one at a time."""

    def __init__(self, library: FilmLibrary, rec_dir: Path, backend: str = "auto",
                 busy: Callable[[], bool] | None = None,
                 command: list[str] | None = None, nightly: bool = False) -> None:
        self.library = library
        self.rec_dir = Path(rec_dir)
        self.backend = backend
        self.busy = busy or (lambda: False)
        self.command = command or [sys.executable, "-m", "expance_server.battlefilm"]
        self.jobs: queue.Queue[Path | None] = queue.Queue()
        self.stopping = threading.Event()
        self.child: subprocess.Popen | None = None
        self.made = 0
        self.nightly = nightly            # films wait for render_queue() or render_now()
        self.working = threading.Lock()   # held by whichever of the two is at work
        self.handover = threading.Event() # the nightly restart takes over from render_now()
        self.limit = NIGHTLY_PENDING if nightly else MAX_PENDING
        self.thread = threading.Thread(target=self._run, name="battle-films", daemon=True)

    def start(self) -> None:
        for pat in ("*.part", "*.held.gz"):                # cut off by a restart, or
            for p in self.rec_dir.glob(pat):               # offered and never asked for
                p.unlink(missing_ok=True)
        for p in sorted(self.rec_dir.glob("*.rec.gz"), key=lambda p: p.stat().st_mtime):
            self.submit(p)                                   # finished, not yet filmed
        if not self.nightly:
            self.thread.start()

    def full(self) -> bool:
        return self.jobs.qsize() >= self.limit

    def submit(self, rec: Path) -> None:
        if self.full():
            log.warning("battle films: %d recordings waiting already; %s is dropped",
                        self.jobs.qsize(), rec.name)
            rec.unlink(missing_ok=True)
            return
        self.jobs.put(rec)

    def close(self) -> None:
        self.stopping.set()
        self.jobs.put(None)
        child = self.child
        if child is not None and child.poll() is None:
            child.terminate()
        if self.thread.is_alive():
            self.thread.join(5.0)

    def _run(self) -> None:
        while not self.stopping.is_set():
            rec = self.jobs.get()
            if rec is None:
                break
            while self.busy() and not self.stopping.is_set():
                self.stopping.wait(BUSY_WAIT)
            if self.stopping.is_set():
                break
            self._film(rec)

    def render_queue(self, window: float) -> tuple[int, int]:
        """Nightly: make the films waiting, oldest first, for at most `window`
        seconds (one cut short waits for the next night). Returns (films
        made, recordings still waiting)."""
        end = time.monotonic() + window
        self.handover.set()               # (render_now() stops after the film it is at)
        if not self.working.acquire(timeout=window):
            return 0, self.waiting()
        try:
            before = self.made
            while not self.stopping.is_set() and (left := end - time.monotonic()) > 0:
                try:
                    rec = self.jobs.get_nowait()
                except queue.Empty:
                    break
                if rec is not None and not self._film(rec, left):
                    break
            return self.made - before, self.waiting()
        finally:
            self.working.release()

    def render_now(self) -> tuple[int, int]:
        """An admin's /vidgennow: make the films waiting while the game goes on,
        each once the container has the CPU and memory to spare. Returns as
        render_queue() does."""
        with self.working:
            before = self.made
            while not (self.stopping.is_set() or self.handover.is_set()):
                if self.busy():
                    self.stopping.wait(BUSY_WAIT)
                    continue
                try:
                    rec = self.jobs.get_nowait()
                except queue.Empty:
                    break
                if rec is not None and not self._film(rec):
                    break
            return self.made - before, self.waiting()

    def waiting(self) -> int:
        return len(list(self.rec_dir.glob("*.rec.gz")))

    def _film(self, rec: Path, limit: float = COMPOSE_TIMEOUT) -> bool:
        """One film. The recording is used up, made or failed, but not if the
        work was cut short (the server stopping, or out of time): then it is
        there for the next start, and this is False."""
        done = True
        try:
            done = self._make(rec, limit)
        except Exception:
            log.exception("battle film from %s failed", rec.name)
        if self.stopping.is_set() and not (self.library.root / f"{rec.name.split('.')[0]}.mp4").is_file():
            done = False
        if done:
            rec.unlink(missing_ok=True)
        return done

    def _make(self, rec: Path, limit: float = COMPOSE_TIMEOUT) -> bool:
        fid = rec.name.split(".")[0]
        out = self.library.root
        video, poster = out / f"{fid}.mp4.part", out / f"{fid}.jpg.part"
        t0 = time.monotonic()
        self.child = subprocess.Popen(
            self.command + ["--backend", self.backend, str(rec), str(video), str(poster)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if self.stopping.is_set():        # (close() came before there was a child to end)
            self.child.terminate()
        try:
            outs, errs = self.child.communicate(timeout=min(limit, COMPOSE_TIMEOUT))
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.communicate()
            if limit < COMPOSE_TIMEOUT:
                self.child = None
                video.unlink(missing_ok=True)
                poster.unlink(missing_ok=True)
                log.info("battle film %s: out of time tonight, it waits", fid)
                return False
            log.error("battle film %s: still composing after %d min, given up", fid,
                      COMPOSE_TIMEOUT // 60)
            outs, errs = "", ""
        code, self.child = (self.child.returncode if self.child else -1), None
        for line in (errs or "").splitlines()[-20:]:
            log.info("battle film %s: %s", fid, line)
        rec_meta = None
        for line in (outs or "").splitlines():
            if line.startswith("{"):
                try:
                    rec_meta = json.loads(line)
                except ValueError:
                    pass
        if code != 0 or rec_meta is None or not video.is_file():
            video.unlink(missing_ok=True)
            poster.unlink(missing_ok=True)
            if not self.stopping.is_set():
                log.error("battle film %s: compositor exited %s", fid, code)
            return True
        self.library.add(rec_meta, video, poster)
        self.made += 1
        log.info("battle film %s: %.0f s of video in %.0f s (%s, %.1f MiB)", fid,
                 rec_meta.get("seconds", 0), time.monotonic() - t0,
                 rec_meta.get("renderer", "?"), rec_meta.get("bytes", 0) / (1 << 20))
        return True


def films_available(backend: str) -> str | None:
    """Why battle films cannot be made here, or None if they can."""
    if backend == "off":
        return "turned off (--battle-films off)"
    if shutil.which("ffmpeg") is None:
        return "no ffmpeg on this machine"
    try:
        import moderngl  # noqa: F401
    except ImportError:
        return "no moderngl (OpenGL) installed"
    return None


def start_films(data_dir: str | None, backend: str, quota: int, busy: Callable[[], bool],
                world: str, nightly: bool = False) -> tuple[Recorder | None, FilmMaker | None, FilmLibrary | None]:
    """The recorder, maker and library for a server, or Nones (logged) if
    films are off or impossible here. `nightly`: films are only queued, for
    the nightly restart to make (nightly.py)."""
    if data_dir is None:
        if backend != "off":
            log.info("battle films off: they need --data-dir")
        return None, None, None
    root = Path(data_dir) / "battles"
    try:
        library = FilmLibrary(root, quota)
        library.tidy()
    except OSError as e:
        log.error("battle films off: %s: %s", root, e)
        return None, None, None
    why = films_available(backend)
    if why is not None:
        log.info("battle films off: %s (the films already made are still shown)", why)
        return None, None, library
    rec_dir = root / "rec"
    maker = FilmMaker(library, rec_dir, backend, busy, nightly=nightly)
    recorder = Recorder(rec_dir, maker.submit, world)
    recorder.full = maker.full
    if nightly:
        recorder.answer = FILM_NIGHTLY
    maker.start()
    log.info("battle films: on (%s rendering" + (" in the nightly restart" if nightly else "") + "; %d films, %.0f of %d MiB)", backend,
             len(library.films()), library.size() / (1 << 20), quota >> 20)
    return recorder, maker, library
