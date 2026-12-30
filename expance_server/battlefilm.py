"""Battle film compositor: a battle recording (battles.py) -> an H.264 video
and a poster image, rendered on the GPU.

    python -m expance_server.battlefilm [--backend auto|gpu|software]
                                        [--size 1280x720] [--fps 30]
                                        RECORDING VIDEO POSTER

The server's FilmMaker thread runs this as a child process, at low
priority, one film at a time; it prints one JSON line (the film's record
for the website) and exits 0, or exits non-zero with the reason on stderr.

The film is shot in third person by a virtual camera director:

* The hero is the pilot who did the most fighting. The usual shot looks over
  the hero's shoulder at the foe they are engaging; it alternates with a
  wide shot framing both, and a reverse shot from behind the foe. A ship
  destroyed takes the camera to the explosion for a few seconds.
* Every shot is a target for the camera, not a cut: the desired eye and
  look-at points are smoothed (a zero-phase filter: no lag on steady
  motion) and the eye's speed is capped, so the camera flies from one
  framing to the next and never jumps.

The renderer draws the stock art only (ships by their frame's model
number, scenery from defaults.py), at the recording's own tick rate (its
header's `tick_rate`; 10 a second before protocol 1.19) interpolated to the film's frame rate: lit meshes for ships and stations,
textured spheres for planets and suns, a starfield, and additive glows for
bolts, rockets, engines, shields and explosions. Text (title, callsigns)
goes on with Pillow, the encoding is ffmpeg's libx264.

Without a GPU, `--backend auto` falls back to Mesa's software renderer at
a lower resolution (`gpu` refuses to); the result is the same film, slower.
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from types import SimpleNamespace

import numpy as np

from . import defaults as D
from . import fx as FX
from . import glow as GL
from . import physics as PH
from . import raster as R
from . import view as VW
from .galaxy import star_like
from .protocol import BodyKind, Color

FORMATS = (1, 2, 3)           # recording formats read (battles.FORMAT); 2 adds who died,
#                               3 what each round was fired at
BOLT_COLS, ROCKET_COLS = 13, 11   # b and r rows, the target last (0 before format 3)
EFF_COLS = 14                 # tick index + an e row: id on xyz vel kind size shield victim by
TICK_S = 0.1                  # s a tick of the recording being rendered (use_rate)
SIZE = (1280, 720)
SOFT_SIZE = (854, 480)
FPS = 30
FOV_Y = 50.0                  # degrees
ASPECT = 16 / 9
TAN_HALF_Y = math.tan(math.radians(FOV_Y) / 2)
TAN_HALF_X = TAN_HALF_Y * ASPECT
NEAR, FAR = 0.5, 2.0e5        # m: the battle pass
FAR_NEAR, FAR_FAR = 50.0, 1.0e11   # m: the starfield
MSAA = 4
STARS = 3200
IN_FRAME = 0.7               # the subject is kept within this share of the half-frame
ANCHOR_S = 0.6               # s, easing the camera over to the next shot's ship
GLIDE_MAX_S = 2.5            # s: the longest such glide (farther ships are flown to faster)
IN_FRAME_HARD = 0.85         # ... and never outside this one (after smoothing)
EASE_S = 0.25                 # s, a last light smoothing after the speed cap
SMOOTH_S = 0.4                # s, the camera's smoothing time constant
CAM_SPEED = 900.0             # m/s the eye may move beyond the hero's own speed
TITLE_S = 4.5
LABEL_MIN_PX = 3.0            # ships smaller than this on screen get a marker
TEAM_RGB = {0: R.UI_RGB[Color.CYAN], 1: R.UI_RGB[Color.RED]}
ENGINE_RGB = {0: (255, 170, 80), 1: (255, 90, 170)}
SHIELD_RGB = (90, 170, 255)
SHIELD_SKIN = 0.02           # how far off the hull a shield's flare runs, in ship radii
FLARE_S = 0.9                # how long a shield flare lasts
SHIELDED_BLAST = 0.2         # x its size: an explosion that a shield stops
FLARE_BEAT = 8.0             # shapes its arcs take a second
FLARE_REACH = (0.5, 1.7)     # how far over the hull it spreads, in ship radii: at least, at most
FLARE_TICKS = 9.0            # (in the recording's ticks: use_rate)
TRAIL_GLOW_S = 0.8           # a rocket's glowing trail


# ------------------------------------------------------------------ recording
@dataclass
class Track:
    id: int
    model: int
    team: int
    pos: np.ndarray           # (n, 3), NaN where absent
    fwd: np.ndarray
    up: np.ndarray
    alive: np.ndarray         # (n,) bool
    thrust: np.ndarray
    dead: np.ndarray          # (n,) int: section bitmask
    hot: np.ndarray
    part: np.ndarray          # in the fight (not a bystander)
    jump: np.ndarray          # arrived by a jump at this tick (no interpolation into it)
    shield: np.ndarray
    activity: np.ndarray = field(default=None)   # (n,) recent fighting, 0..


@dataclass
class Recording:
    header: dict
    trailer: dict
    ticks: np.ndarray                         # (n,) tick numbers
    tracks: dict[int, Track]
    bolts: list[np.ndarray]                   # per tick, (k, 12)
    rockets: list[np.ndarray]                 # per tick, (k, 10)
    effects: np.ndarray                       # (m, EFF_COLS): tick index + the e row
    names: dict[int, str]                     # ship id -> callsign
    centres: np.ndarray                       # (n, 3): the action's centre each tick

    @property
    def n(self) -> int:
        return len(self.ticks)


def _rows(rows: list, cols: int) -> np.ndarray:
    """Rows as a (k, cols) array, short ones (older formats) padded with 0."""
    out = np.zeros((len(rows), cols))
    for j, row in enumerate(rows):
        row = row[:cols]
        out[j, :len(row)] = row
    return out


def _every_tick(frames: list[dict]) -> list[dict]:
    """One line a base tick: a server running slower under load records a
    line every 1-2 ticks, so a gap is filled with the line before it (its
    positions held; one-off effects not repeated)."""
    out: list[dict] = []
    for fr in frames:
        if out:
            prev = out[-1]
            for t in range(int(prev["t"]) + 1, int(fr["t"])):
                out.append({**prev, "t": t, "e": []})
        out.append(fr)
    return out


def load(path: str) -> Recording:
    header, trailer, frames = None, None, []
    with gzip.open(path, "rt", encoding="ascii") as f:
        for line in f:
            rec = json.loads(line)
            if header is None:
                header = rec
            elif "t" in rec:
                frames.append(rec)
            else:
                trailer = rec
    if header is None or header.get("format") not in FORMATS:
        raise ValueError("not a battle recording (or a different format)")
    if trailer is None:
        raise ValueError("recording has no end (cut off)")
    rate = header.get("tick_rate", 10)
    if not isinstance(rate, int) or not 1 <= rate <= 100:
        raise ValueError("recording has a bad tick rate")
    use_rate(rate)
    end = trailer.get("end", frames[-1]["t"] if frames else 0)
    frames = _every_tick([fr for fr in frames if fr["t"] <= end])
    if len(frames) < 2:
        raise ValueError("recording too short")
    n = len(frames)
    ticks = np.array([fr["t"] for fr in frames], np.int64)
    ids: dict[int, tuple[int, int]] = {}
    for fr in frames:
        for row in fr["s"]:
            ids.setdefault(int(row[0]), (int(row[1]), int(row[2])))
    tracks = {}
    for sid, (model, team) in ids.items():
        nan = np.full((n, 3), np.nan)
        tracks[sid] = Track(sid, model, team, nan.copy(), nan.copy(), nan.copy(),
                            np.zeros(n, bool), np.zeros(n, bool), np.zeros(n, np.int32),
                            np.zeros(n, np.int32), np.zeros(n, bool), np.zeros(n, bool),
                            np.zeros(n, bool))
    bolts, rockets, effects = [], [], []
    for k, fr in enumerate(frames):
        for row in fr["s"]:
            t = tracks[int(row[0])]
            t.pos[k] = row[3:6]
            t.fwd[k] = row[6:9]
            t.up[k] = row[9:12]
            t.alive[k] = bool(row[12])
            t.thrust[k] = bool(row[13])
            t.dead[k] = int(row[14])
            t.hot[k] = int(row[15])
            t.part[k] = bool(row[16])
            t.jump[k] = bool(row[17])
            t.shield[k] = bool(row[18])
        bolts.append(_rows(fr["b"], BOLT_COLS))
        rockets.append(_rows(fr["r"], ROCKET_COLS))
        for row in fr["e"]:
            row = [k, *row][:EFF_COLS]
            effects.append(row + [0] * (EFF_COLS - len(row)))      # (format 1: no victim)
    eff = np.array(effects, np.float64).reshape(-1, EFF_COLS)
    # activity: shots fired and hits taken, decaying over ~3 s
    for t in tracks.values():
        act = np.zeros(n)
        for k in range(n):
            b = bolts[k]
            r = rockets[k]
            act[k] += np.count_nonzero(b[:, 1] == t.id) * 0.3 + np.count_nonzero(r[:, 1] == t.id)
        if len(eff):
            for k, on in zip(eff[:, 0].astype(int), eff[:, 2].astype(int)):
                if on == t.id:
                    act[k] += 1.0
        decay = math.exp(-TICK_S / 3.0)
        out = np.zeros(n)
        acc = 0.0
        for k in range(n):
            acc = acc * decay + act[k]
            out[k] = acc
        back = 0.0
        for k in range(n - 1, -1, -1):           # a little anticipation too
            back = back * math.exp(-TICK_S / 1.0) + act[k]
            out[k] += 0.5 * back
        t.activity = out
    names = {}
    for key, v in (trailer.get("players") or {}).items():     # callsigns, by ship id
        try:
            names[int(key)] = str(v)[:32]
        except ValueError:
            pass
    centres = np.array([fr.get("c", (0, 0, 0)) for fr in frames], np.float64)
    return Recording(header, trailer, ticks, tracks, bolts, rockets, eff, names, centres)


# ------------------------------------------------------------- interpolation
def _norm(v: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.maximum(n, 1e-9)


def sample_track(t: Track, tau: float) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """(pos, fwd, up) of a ship at time tau (ticks from the start), or None
    if it isn't there (or is destroyed)."""
    n = len(t.alive)
    k = int(math.floor(tau))
    if k < 0 or k >= n or not t.alive[k] or np.isnan(t.pos[k, 0]):
        return None
    f = tau - k
    if k + 1 < n and t.alive[k + 1] and not np.isnan(t.pos[k + 1, 0]) and not t.jump[k + 1]:
        p = t.pos[k] * (1 - f) + t.pos[k + 1] * f
        fw = _norm(t.fwd[k] * (1 - f) + t.fwd[k + 1] * f)
        up = t.up[k] * (1 - f) + t.up[k + 1] * f
    else:
        p, fw, up = t.pos[k], _norm(t.fwd[k]), t.up[k]
    right = _norm(np.cross(fw, up))
    up = np.cross(right, fw)
    return p, fw, up


def _velocity(t: Track, k: int) -> np.ndarray:
    n = len(t.alive)
    a, b = max(0, k - 1), min(n - 1, k + 1)
    if b == a or np.isnan(t.pos[a, 0]) or np.isnan(t.pos[b, 0]):
        return np.zeros(3)
    return (t.pos[b] - t.pos[a]) / ((b - a) * TICK_S)


# ------------------------------------------------------------------- director
#
# The camera rides with the *pilot in the action*: the player firing, or
# being fired at, right now. It sits close behind that pilot, a little to
# the side and above, looking past them at the hostile they are engaged
# with (the one they shoot at, or the one shooting at them), so the pilot
# is large in the foreground and the enemy is out in the distance. Who is
# engaged comes from the rounds fired (their target, or else the hostile
# they are aimed at) and from kills. An engagement holds while it is busy;
# when it goes quiet and another starts, the camera moves on to it. It never
# cuts: a new hostile swings the camera round the pilot, a new pilot is
# flown to (`_anchors`), and the eye and look point are smoothed relative to
# the pilot and kept in frame (`plan`).
FOLLOW, SOLO = range(2)
UP = np.array((0.0, 0.0, 1.0))
BACK = (4.0, 25.0)            # the eye: this many pilot radii + metres behind the pilot ...
BESIDE = (1.6, 8.0)           # ... to the side ...
RISE = (1.1, 6.0)             # ... and above, looking past them at the hostile
NEAR_LOOK = 3.0               # a hostile nearer than this many BACKs: look between the two
ENGAGE_HOLD_S = 1.5           # s quiet before an engagement gives way to a busy one
ENGAGE_LEAD_S = 1.5           # s: the camera takes an engagement up this early ...
FAR_PILOT = 2000.0            # m: ... and one of a pilot this far off a glide's length sooner
SAME_PILOT = 1.5              # an engagement of the pilot in view is preferred by this much
AIM_CONE = math.radians(25.0)  # an untargeted round counts for the hostile this near its line
AIM_RANGE = 8000.0            # m: ... and this near its pilot
KILL_POST_S = 3.0             # s the camera stays on an explosion (a foe's, or the pilot's)
SWING_S = 1.0                 # s: the camera swinging round the pilot (a new bearing)


def pick_hero(rec: Recording) -> Track | None:
    players = [t for t in rec.tracks.values() if t.team == 0 and t.part.any()]
    if not players:
        return None
    return max(players, key=lambda t: (float(t.activity.sum()), -t.id))


def _side(a: np.ndarray, prev: np.ndarray | None) -> np.ndarray:
    s = np.cross(a, UP)
    if np.linalg.norm(s) < 1e-6:
        s = np.cross(a, (1.0, 0.0, 0.0))
    s = s / np.linalg.norm(s)
    if prev is not None and np.dot(s, prev) < 0:
        s = -s
    return s


@dataclass
class Kill:
    """A ship destroyed, and the shot that did it."""
    death: int                 # tick index
    victim: Track | None
    killer: Track | None
    pos: np.ndarray            # the explosion, at `death`
    vel: np.ndarray
    size: float
    fire: int                  # tick the killing round left the killer (= death if unknown)
    path: dict = field(default_factory=dict)   # tick -> the killing round's position


KILL_PRE_MAX_S = 9.0          # s back the killing round is looked for


def use_rate(rate: int) -> None:
    """Time in ticks of a recording made at `rate` ticks a second (the
    tick constants above follow it; load() calls this)."""
    global TICK_S, FLARE_TICKS, ENGAGE_HOLD, ENGAGE_LEAD, KILL_POST, KILL_PRE_MAX, TRAIL_GLOW
    TICK_S = 1.0 / rate
    FLARE_TICKS = FLARE_S * rate
    ENGAGE_HOLD = round(ENGAGE_HOLD_S * rate)
    ENGAGE_LEAD = round(ENGAGE_LEAD_S * rate)
    KILL_POST = round(KILL_POST_S * rate)
    KILL_PRE_MAX = round(KILL_PRE_MAX_S * rate)
    TRAIL_GLOW = round(TRAIL_GLOW_S * rate)


use_rate(10)


def _killing_round(rec: Recording, killer: int, victim_pos: np.ndarray, death: int
                   ) -> tuple[int, dict]:
    """The killer's last round to end near the victim by its death: (the
    tick it was fired, its position by tick); (death, {}) if none is found."""
    best = None
    for k in range(min(rec.n - 1, death), max(-1, death - KILL_PRE_MAX - 1), -1):
        nxt = set()
        if k + 1 < rec.n:
            nxt = {int(x[0]) for x in rec.bolts[k + 1]} | {int(x[0]) for x in rec.rockets[k + 1]}
        for tab in (rec.bolts[k], rec.rockets[k]):
            for row in tab:
                if int(row[1]) != killer or int(row[0]) in nxt:
                    continue
                d = float(np.linalg.norm(row[2:5] - victim_pos))
                if d < 600.0 and (best is None or d < best[2]):
                    best = (int(row[0]), k, d)
        if best is not None:
            break
    if best is None:
        return death, {}
    rid, last, _ = best
    path = {}
    for k in range(last, max(-1, last - KILL_PRE_MAX * 2), -1):
        row = next((r for tab in (rec.bolts[k], rec.rockets[k]) for r in tab if int(r[0]) == rid),
                   None)
        if row is None:
            break
        path[k] = row[2:5].copy()
    return min(path), path


def find_kills(rec: Recording) -> list[Kill]:
    """Every ship destroyed in the recording, with its killer and the
    killing round where the recording says (format 2 on)."""
    kills = []
    for row in rec.effects:
        if int(row[9]) != FX.DEATH:
            continue
        k = int(row[0])
        victim = rec.tracks.get(int(row[12])) if row[12] else None
        if victim is None:                    # (format 1) the ship nearest the blast
            best, bd = None, 300.0
            for t in rec.tracks.values():
                j = max(0, k - 1)
                if np.isnan(t.pos[j, 0]):
                    continue
                d = float(np.linalg.norm(t.pos[j] - row[3:6]))
                if d < bd:
                    best, bd = t, d
            victim = best
        killer = rec.tracks.get(int(row[13])) if row[13] else None
        if killer is victim:
            killer = None
        fire, path = (_killing_round(rec, killer.id, row[3:6], k) if killer is not None
                      else (k, {}))
        kills.append(Kill(k, victim, killer, row[3:6].copy(), row[6:9].copy(), float(row[10]),
                          fire, path))
    kills.sort(key=lambda x: x.death)
    return kills


def _aimed_at(rec: Recording, k: int, owner: Track, pos: np.ndarray, d: np.ndarray
              ) -> Track | None:
    """The other side's ship a round (fired by `owner` at pos, heading d)
    is aimed at: the nearest to its line, within AIM_CONE and AIM_RANGE."""
    d, n = _unit(d)
    if n < 1e-6:
        return None
    best, ba = None, AIM_CONE
    for t in rec.tracks.values():
        if t.team == owner.team or not t.alive[k] or np.isnan(t.pos[k, 0]):
            continue
        v, dist = _unit(t.pos[k] - pos)
        if dist > AIM_RANGE or dist < 1e-3:
            continue
        ang = _angle(v, d)
        if ang < ba:
            best, ba = t, ang
    return best


def engagements(rec: Recording) -> list[list[tuple[int, int, float]]]:
    """Per tick, the actions starting then: (pilot id, hostile id, weight).
    A pilot's round at a hostile, a hostile's round at a pilot (each by the
    round's recorded target, else the ship it is aimed at), and a kill."""
    out: list[list[tuple[int, int, float]]] = [[] for _ in range(rec.n)]
    tracks = rec.tracks
    seen: set[int] = set()
    for k in range(rec.n):
        for tab, dcol, tcol in ((rec.bolts[k], 5, 12), (rec.rockets[k], 5, 10)):
            for row in tab:
                rid = int(row[0])
                if rid in seen:
                    continue
                seen.add(rid)
                owner = tracks.get(int(row[1]))
                if owner is None:
                    continue
                tgt = tracks.get(int(row[tcol])) if row[tcol] else None
                if tgt is None or tgt.team == owner.team:
                    tgt = _aimed_at(rec, k, owner, row[2:5], row[dcol:dcol + 3])
                if tgt is None:
                    continue
                if owner.team == 0:
                    out[k].append((owner.id, tgt.id, 1.0))
                elif tgt.team == 0:
                    out[k].append((tgt.id, owner.id, 0.8))
    for x in find_kills(rec):
        if x.killer is None or x.victim is None or x.killer.team == x.victim.team:
            continue
        pilot, foe = (x.killer, x.victim) if x.killer.team == 0 else (x.victim, x.killer)
        out[min(rec.n - 1, x.death)].append((pilot.id, foe.id, 2.0))
    return out


def _end_of(t: Track) -> int:
    """The tick index after a ship's last alive tick."""
    alive = np.nonzero(t.alive)[0]
    return int(alive[-1]) + 1 if len(alive) else 0


def schedule(rec: Recording) -> list[tuple[int, int] | None]:
    """Per tick, the engagement the camera is on: (pilot id, hostile id;
    0 for none) or None (no pilot to film). It holds while it is busy
    (an action within ENGAGE_HOLD) and its pilot is in the film (alive,
    or blown up within KILL_POST); a quiet one gives way to the busiest
    starting within ENGAGE_LEAD ticks, the pilot in view's own first."""
    acts = engagements(rec)
    n = rec.n
    tracks = rec.tracks
    ends = {t.id: _end_of(t) for t in tracks.values()}
    last: dict[tuple[int, int], int] = {}        # pair -> its latest action at or before k
    glide = int(GLIDE_MAX_S / TICK_S)
    soon: dict[tuple[int, int], float] = {}      # pair -> weight of actions in [k, k + LEAD]
    far: dict[tuple[int, int], float] = {}       # ... in [k, k + LEAD + glide]
    for j in range(min(n, ENGAGE_LEAD)):
        for p, f, w in acts[j]:
            soon[(p, f)] = soon.get((p, f), 0.0) + w
    for j in range(min(n, ENGAGE_LEAD + glide)):
        for p, f, w in acts[j]:
            far[(p, f)] = far.get((p, f), 0.0) + w

    def gap(a: int, b: int, k: int) -> float:
        d = tracks[a].pos[k] - tracks[b].pos[k]
        return 0.0 if np.isnan(d[0]) else float(np.linalg.norm(d))

    def there(pid: int, k: int, post: int = 0) -> bool:
        """In the film at tick k: present, or destroyed less than `post` ago."""
        t = tracks.get(pid)
        if t is None:
            return False
        if k < ends[pid]:
            return not np.isnan(t.pos[k, 0])
        return k < ends[pid] + post

    cur: tuple[int, int] | None = None
    out: list[tuple[int, int] | None] = []
    for k in range(n):
        if k + ENGAGE_LEAD < n:
            for p, f, w in acts[k + ENGAGE_LEAD]:
                soon[(p, f)] = soon.get((p, f), 0.0) + w
        if k + ENGAGE_LEAD + glide < n:
            for p, f, w in acts[k + ENGAGE_LEAD + glide]:
                far[(p, f)] = far.get((p, f), 0.0) + w
        for p, f, w in acts[k]:
            last[(p, f)] = k
        ok = cur is not None and there(cur[0], k, KILL_POST) and (
            not cur[1] or there(cur[1], k, KILL_POST))
        busy = ok and (k - last.get(cur, -10_000) <= ENGAGE_HOLD or soon.get(cur, 0.0) > 1e-6
                       or (bool(cur[1]) and ends[cur[1]] <= k))   # (on its explosion)
        if not busy:
            cands = [(w * (SAME_PILOT if cur is not None and pr[0] == cur[0] else 1.0), pr)
                     for pr, w in soon.items() if w > 1e-6 and there(pr[0], k) and there(pr[1], k)]
            if cur is not None and k < ends[cur[0]]:     # far off: a glide's length sooner
                cands += [(w, pr) for pr, w in far.items()
                          if w > 1e-6 and soon.get(pr, 0.0) <= 1e-6 and there(pr[0], k)
                          and there(pr[1], k) and gap(pr[0], cur[0], k) > FAR_PILOT]
            cands += [(0.5, pr) for pr, kk in last.items()      # (busy a moment ago)
                      if k - kk <= ENGAGE_HOLD and there(pr[0], k) and there(pr[1], k)]
            if cands:
                cur = max(cands, key=lambda c: (c[0], -c[1][0], -c[1][1]))[1]
            elif not ok:
                cur = _fallback(rec, k, cur, ends)
        out.append(cur)
        for p, f, w in acts[k]:                 # (out of the windows from the next tick)
            soon[(p, f)] -= w
            far[(p, f)] -= w
    # before the first action: the first engagement, already in place
    first = next((x for x in out if x is not None and x[1]), None)
    for k in range(n):
        if out[k] is not None and out[k][1]:
            break
        if first is not None and there(first[0], k):
            out[k] = first
    return out


def _fallback(rec: Recording, k: int, cur, ends) -> tuple[int, int] | None:
    """No action anywhere: stay with a pilot still in the fight (the one in
    view if it is; not one respawned far off), facing the nearest hostile
    (0 if none)."""
    pilots = [t for t in rec.tracks.values() if t.team == 0 and k < ends[t.id]
              and not np.isnan(t.pos[k, 0]) and t.part[k]]
    if not pilots:
        return cur
    pick = next((t for t in pilots if cur is not None and t.id == cur[0]), None) \
        or max(pilots, key=lambda t: (float(t.activity[k]), -t.id))
    foes = [t for t in rec.tracks.values() if t.team != 0 and k < ends[t.id]
            and not np.isnan(t.pos[k, 0])]
    foe = min(foes, key=lambda t: float(np.linalg.norm(t.pos[k] - pick.pos[k])), default=None)
    return (pick.id, foe.id if foe is not None else 0)


def _where(t: Track, tau: float, kills: dict[int, Kill]) -> np.ndarray | None:
    """A ship's position at tau; after it is destroyed, its explosion's
    (drifting on), for KILL_POST ticks; None otherwise."""
    s = sample_track(t, tau)
    if s is not None:
        return s[0]
    x = kills.get(t.id)
    if x is not None and x.death - 1 <= tau < x.death + KILL_POST:
        return x.pos + x.vel * max(0.0, tau - x.death) * TICK_S
    end = _end_of(t)
    if end and end - 1 <= tau < end + KILL_POST and not np.isnan(t.pos[end - 1, 0]):
        return t.pos[end - 1]
    return None


def plan(rec: Recording, fps: int = FPS) -> tuple[np.ndarray, np.ndarray, list]:
    """The camera: (eye, look) for every film frame, and the engagement it
    films then ((pilot id, hostile id), or None)."""
    nframes = int((rec.n - 1) * TICK_S * fps) + 1
    per_tick = 1.0 / (TICK_S * fps)
    sched = schedule(rec)
    kills = {x.victim.id: x for x in find_kills(rec) if x.victim is not None}
    for t in rec.tracks.values():             # a respawn or a jump starts a new track segment
        t.seg = np.cumsum(t.jump)
    eye = np.zeros((nframes, 3))
    look = np.zeros((nframes, 3))
    subject = np.full((nframes, 3), np.nan)       # what must stay in frame (the pilot)
    second = np.full((nframes, 3), np.nan)        # and what should too (the hostile)
    target = np.zeros((nframes, 3))               # the anchor: the camera rides with it
    tkey: list = []
    shots = []
    side_prev = None
    last = (rec.centres[0], np.array((1.0, 0.0, 0.0)), ("start",), 15.0)
    for i in range(nframes):
        tau = i * per_tick
        k = min(rec.n - 1, int(tau))
        pair = sched[k]
        pilot = rec.tracks.get(pair[0]) if pair is not None else None
        foe = rec.tracks.get(pair[1]) if pair is not None and pair[1] else None
        p = _where(pilot, tau, kills) if pilot is not None else None
        if p is None:
            p, a, key, r = last
            q = None
        else:
            r = _radius(pilot)
            key = ("ship", pilot.id, int(pilot.seg[k]))
            q = _where(foe, tau, kills) if foe is not None else None
            if q is not None and float(np.linalg.norm(q - p)) > 1.0:
                a = _norm(q - p)
            else:
                s_ = sample_track(pilot, tau)
                a = s_[1] if s_ is not None else last[1]
            last = (p, a, key, r)
        back = BACK[0] * r + BACK[1]
        side_prev = _side(a, side_prev)
        e = p - a * back + side_prev * (BESIDE[0] * r + BESIDE[1]) + UP * (RISE[0] * r + RISE[1])
        if q is None:
            lk = p + a * back
        else:
            dpq = float(np.linalg.norm(q - p))
            lk = q if dpq > NEAR_LOOK * back else (p + q) / 2
            second[i] = q
        eye[i], look[i], target[i] = e, lk, p
        subject[i] = p
        tkey.append(key)
        shots.append(pair)
    # Smooth and speed-cap the camera relative to the pilot it rides with,
    # not in the world: the ships move hundreds of m/s. Relative to it only
    # the framing changes are smoothed: a new bearing (another hostile, or
    # the two passing) swings the camera round the pilot at its distance.
    # When the film moves to another pilot the anchor glides over to it
    # (speed-capped), so the camera flies there, never jumps.
    alpha = 1.0 - math.exp(-1.0 / (SMOOTH_S * fps))
    swing = 1.0 - math.exp(-1.0 / (SWING_S * fps))
    anchor = _anchors(target, tkey, fps)
    eye -= target
    look -= target
    for arr in (eye, look):
        _zero_phase_polar(arr, alpha, swing)
    _cap_speed(eye, np.full(nframes, CAM_SPEED / fps))
    _cap_speed(look, np.full(nframes, CAM_SPEED * 2.5 / fps))
    ease = 1.0 - math.exp(-1.0 / (EASE_S * fps))    # (round off where the cap let go)
    for arr in (eye, look):
        _zero_phase_polar(arr, ease)
    eye += anchor
    look += anchor
    _keep_in_frame(eye, look, subject, second, alpha)
    return eye, look, shots


def _anchors(target: np.ndarray, keys: list, fps: int) -> np.ndarray:
    """The target, except that a change of target is flown: an offset that
    starts as the jump (and the camera's velocity then) and eases to
    nothing along a minimum-jerk curve, so the flight starts and ends
    without a jolt. It takes long enough to peak near CAM_SPEED, between
    ANCHOR_S and GLIDE_MAX_S (a far one is flown faster: a fly-over, still
    no cut)."""
    out = target.copy()
    dt = 1.0 / fps
    start, off0, v0, dur = -1, np.zeros(3), np.zeros(3), 1.0
    for i in range(1, len(target)):
        if keys[i] != keys[i - 1]:
            v_was = (out[i - 1] - out[i - 2]) / dt if i >= 2 else np.zeros(3)
            v_new = (target[i + 1] - target[i]) / dt if i + 1 < len(target) else np.zeros(3)
            off0 = out[i - 1] + v_was * dt - target[i]     # where the camera would be now
            v0 = v_was - v_new
            n = float(np.linalg.norm(off0))
            dur = min(GLIDE_MAX_S, max(ANCHOR_S, 1.875 * n / CAM_SPEED))
            start = i
        if start >= 0:
            t = (i - start) * dt
            if t >= dur:
                start = -1
            else:
                x = t / dur
                ease = 1.0 - x * x * x * (10.0 - 15.0 * x + 6.0 * x * x)   # 1 -> 0, flat ends
                out[i] = target[i] + (off0 + v0 * t * (1.0 - x)) * ease
                continue
        out[i] = target[i]
    return out


NEAR_FADE = (1.0, 3.0)        # a glow within this many sizes of the camera fades out ...
NEAR_FADE_MIN = 0.12          # ... to this


def _near_fade(off, size: float) -> float:
    """Alpha for a glow `off` from the eye: 1, fading as it comes within
    NEAR_FADE sizes of the camera."""
    d = float(np.linalg.norm(off))
    return min(1.0, max(NEAR_FADE_MIN, (d - NEAR_FADE[0] * size) / (NEAR_FADE[1] * size)))


def _radius(t: Track | None) -> float:
    if t is None:
        return 15.0
    from .view import MODELS
    m = MODELS.get(t.model)
    return float(m["radius"]) if m else 15.0


def _axes(s: tuple) -> np.ndarray:
    """A sampled ship's axes (sample_track): model (fwd, right, up) -> world."""
    return np.array([s[1], np.cross(s[1], s[2]), s[2]]).T


def skin(model: dict) -> tuple[np.ndarray, np.ndarray]:
    """A model's triangles (n, 3 corners, xyz) and, at each corner, the way out of
    the hull: one for all the faces that meet there, so that a larger copy of it
    has no gaps at the edges."""
    verts = np.array(model["verts"], float)
    tris = np.array([[verts[f[0]], verts[f[1]], verts[f[2]]] for f in model["faces"]])
    face = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    # (whichever way round a face's corners are listed: out is away from the middle)
    given = np.array([np.sum(np.array(f[7], float), axis=0) for f in model["faces"]])
    face *= np.where(np.sum(face * given, axis=1) < 0, -1.0, 1.0)[:, None]
    at: dict[tuple, np.ndarray] = {}
    for tri, n in zip(tris, face):
        for v in tri:
            key = tuple(np.round(v, 4))
            at[key] = at.get(key, 0.0) + n
    out = np.array([[at[tuple(np.round(v, 4))] for v in tri] for tri in tris])
    size = np.linalg.norm(out, axis=2, keepdims=True)
    return tris, out / np.maximum(size, 1e-9)


def struck(tris: np.ndarray, way: np.ndarray) -> np.ndarray:
    """Where a shot from direction `way` (model axes) at a hull's middle meets it
    first; if it passes through a gap, the place that sticks out most that way."""
    n = float(np.linalg.norm(way))
    way = way / n if n > 1e-6 else np.array((1.0, 0.0, 0.0))
    a, e1, e2 = tris[:, 0], tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]
    h = np.cross(way, e2)
    det = np.sum(e1 * h, axis=1)
    inv = 1.0 / np.where(np.abs(det) < 1e-9, np.inf, det)
    u = -np.sum(a * h, axis=1) * inv
    q = np.cross(-a, e1)
    v = np.sum(q * way, axis=1) * inv
    t = np.sum(e2 * q, axis=1) * inv
    ok = (np.abs(det) >= 1e-9) & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 0)
    if ok.any():
        return way * float(t[ok].max())
    mid = tris.mean(axis=1)
    along = mid @ way
    return mid[int(np.argmax(along - 0.7 * np.linalg.norm(mid - along[:, None] * way, axis=1)))]


def flare_reach(blast: float, radius: float) -> float:
    """How far a flare spreads over a hull, in ship radii: a laser's is a crackle
    round the hole it would have made, a torpedo's runs over all of a small ship."""
    return min(FLARE_REACH[1], max(FLARE_REACH[0], (4.0 + 0.4 * blast) / radius))


def _turn_toward(a: np.ndarray, b: np.ndarray, ang: float, t: float) -> np.ndarray:
    """Unit vector t of the way from a to b (unit vectors ang apart), slerped."""
    so = math.sin(ang)
    if so < 1e-6:
        return a
    return (math.sin((1 - t) * ang) * a + math.sin(t * ang) * b) / so


def _angle(a: np.ndarray, b: np.ndarray) -> float:
    return math.acos(max(-1.0, min(1.0, float(np.dot(a, b)))))


def _unit(v: np.ndarray) -> tuple[np.ndarray, float]:
    n = float(np.linalg.norm(v))
    return (v / n if n > 1e-3 else v), n


def _frame_one(eye, look, subject, limit) -> np.ndarray:
    """The look point turned just enough that subject is within `limit` of
    the view axis (unchanged if it already is)."""
    a, dl = _unit(look - eye)
    b, ds = _unit(subject - eye)
    if dl < 1e-3 or ds < 1e-3:
        return look
    ang = _angle(a, b)
    if ang <= limit:
        return look
    return eye + _turn_toward(a, b, ang, 1.0 - limit / ang) * dl


def _fits(eye: np.ndarray, view: np.ndarray, p: np.ndarray, share: float) -> bool:
    """Is p inside `share` of the frame (each axis), looking along view?"""
    f, r, u = camera_basis(eye, eye + view, None)
    d = p - eye
    z = float(np.dot(d, f))
    if z <= 1e-3:
        return False
    return (abs(float(np.dot(d, u))) <= z * TAN_HALF_Y * share
            and abs(float(np.dot(d, r))) <= z * TAN_HALF_X * share)


def _keep_in_frame(eye: np.ndarray, look: np.ndarray, subject: np.ndarray,
                   second: np.ndarray, alpha: float) -> None:
    """Turn the camera just enough that the subject stays inside the frame
    (IN_FRAME of the half-height from the centre) and, where both fit, the
    second subject (the foe) too; smooth that turn, then make sure of the
    subject once more without smoothing (a looser bound, so this rarely acts:
    nothing the film is about leaves the frame)."""
    limit = math.atan(math.tan(math.radians(FOV_Y) / 2) * IN_FRAME)
    for i in range(len(eye)):
        if np.isnan(subject[i, 0]):
            continue
        look[i] = _frame_one(eye[i], look[i], subject[i], limit)
        if np.isnan(second[i, 0]):
            continue
        a, dl = _unit(look[i] - eye[i])
        b, _ = _unit(subject[i] - eye[i])
        c, dc = _unit(second[i] - eye[i])
        if dl < 1e-3 or dc < 1e-3:
            continue
        ang = _angle(a, c)
        if ang <= limit:
            continue
        if _fits(eye[i], a, second[i], IN_FRAME):
            continue
        # turn toward the foe as far as the subject allows (bisect the turn)
        lo, hi = 0.0, 1.0
        for _ in range(12):
            mid = (lo + hi) / 2
            v = _turn_toward(a, c, ang, mid)
            if not _fits(eye[i], v, subject[i], IN_FRAME):
                hi = mid
            elif _fits(eye[i], v, second[i], IN_FRAME):
                hi = mid                          # both in: turn no further than needed
                lo = mid
                break
            else:
                lo = mid
        look[i] = eye[i] + _turn_toward(a, c, ang, lo) * dl
    _zero_phase(look, min(1.0, alpha * 3.0))
    hard = math.atan(math.tan(math.radians(FOV_Y) / 2) * IN_FRAME_HARD)
    for i in range(len(eye)):
        if not np.isnan(subject[i, 0]):
            look[i] = _frame_one(eye[i], look[i], subject[i], hard)


def _zero_phase_polar(a: np.ndarray, alpha: float, turn: float | None = None) -> None:
    """_zero_phase on offsets from the anchor, smoothing their direction (by
    `turn`, default alpha) and length apart: when the framing flips to the
    other side of the ship (two ships passing), the camera swings round it
    at its distance rather than cutting through it."""
    n = np.linalg.norm(a, axis=1)
    u = a / np.maximum(n, 1e-6)[:, None]
    _zero_phase(u, alpha if turn is None else turn)
    nn = n[:, None].copy()
    _zero_phase(nn, alpha)
    a[:] = u / np.maximum(np.linalg.norm(u, axis=1), 1e-6)[:, None] * nn


def _zero_phase(a: np.ndarray, alpha: float) -> None:
    for _ in range(2):                        # two passes each way: a smoother curve
        for i in range(1, len(a)):
            a[i] = a[i - 1] + (a[i] - a[i - 1]) * alpha
        for i in range(len(a) - 2, -1, -1):
            a[i] = a[i + 1] + (a[i] - a[i + 1]) * alpha


def _cap_speed(a: np.ndarray, step: np.ndarray) -> None:
    for i in range(1, len(a)):
        d = a[i] - a[i - 1]
        n = float(np.linalg.norm(d))
        if n > step[i]:
            a[i] = a[i - 1] + d * (step[i] / n)


def camera_basis(eye: np.ndarray, look: np.ndarray, prev_up: np.ndarray | None
                 ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    f = look - eye
    f = f / max(float(np.linalg.norm(f)), 1e-6)
    up = UP if prev_up is None else prev_up
    if abs(float(np.dot(f, UP))) < 0.97:
        up = UP
    r = np.cross(f, up)
    r = r / max(float(np.linalg.norm(r)), 1e-6)
    u = np.cross(r, f)
    return f, r, u


# -------------------------------------------------------------------- shaders
_NOISE = """
float hash(vec3 p) {
    p = fract(p * 0.3183099 + 0.1);
    p *= 17.0;
    return fract(p.x * p.y * p.z * (p.x + p.y + p.z));
}
float noise(vec3 x) {
    vec3 i = floor(x);
    vec3 f = fract(x);
    f = f * f * (3.0 - 2.0 * f);
    return mix(mix(mix(hash(i), hash(i + vec3(1, 0, 0)), f.x),
                   mix(hash(i + vec3(0, 1, 0)), hash(i + vec3(1, 1, 0)), f.x), f.y),
               mix(mix(hash(i + vec3(0, 0, 1)), hash(i + vec3(1, 0, 1)), f.x),
                   mix(hash(i + vec3(0, 1, 1)), hash(i + vec3(1, 1, 1)), f.x), f.y), f.z);
}
"""
_MESH_VS = """
#version 330
uniform mat4 proj;
uniform mat3 view;
uniform mat3 rot;
uniform vec3 offs;
uniform float scale;
in vec3 in_pos;
in vec3 in_nrm;
in vec3 in_col;
in vec3 in_mat;      // spec, emit, accent
in float in_sec;
out vec3 v_n;
out vec3 v_w;
flat out vec3 v_col;
flat out vec3 v_mat;
flat out float v_sec;
void main() {
    vec3 w = rot * (in_pos * scale) + offs;
    v_w = w;
    v_n = rot * in_nrm;
    v_col = in_col;
    v_mat = in_mat;
    v_sec = in_sec;
    gl_Position = proj * vec4(view * w, 1.0);
}
"""
_MESH_FS = """
#version 330
uniform vec3 light;
uniform vec3 key;             // how much of its r, g, b a surface facing the light shows ...
uniform vec3 fill;            // ... and one in shadow (glow.hull_light)
uniform vec3 accent;
uniform int dead;
uniform int hot;
uniform float flick;
in vec3 v_n;
in vec3 v_w;
flat in vec3 v_col;
flat in vec3 v_mat;
flat in float v_sec;
out vec4 color;
void main() {
    vec3 n = normalize(v_n);
    vec3 V = normalize(-v_w);
    if (dot(n, V) < 0.0) n = -n;
    vec3 base = v_mat.z > 0.5 ? accent : v_col;
    int sec = int(v_sec + 0.5);
    bool isdead = sec < 6 && ((dead >> sec) & 1) == 1;
    bool ishot = sec < 6 && ((hot >> sec) & 1) == 1;
    if (isdead) base *= 0.32;
    float lam = max(dot(n, light), 0.0);
    vec3 h = normalize(light + V);
    float sp = pow(max(dot(n, h), 0.0), 28.0) * v_mat.x;
    float rim = pow(1.0 - max(dot(n, V), 0.0), 3.0);
    vec3 lit = base * (fill + key * lam) + key / 0.95 * sp + vec3(0.10, 0.14, 0.22) * rim;
    if (v_mat.y > 0.0) lit = mix(lit, base * 1.15, v_mat.y);
    if (ishot) lit += vec3(1.0, 0.45, 0.1) * (0.35 + 0.25 * flick);
    color = vec4(lit, 1.0);
}
"""
# a shield soaking a hit: the hull once more, a little larger, lit round where it was struck
_SKIN_VS = """
#version 330
uniform mat4 proj;
uniform mat3 view;
uniform mat3 rot;
uniform vec3 offs;
uniform float scale;
uniform float lift;
in vec3 in_pos;
in vec3 in_out;              // away from the hull (shared by the faces that meet there)
out vec3 v_p;                // on the hull, in ship radii
void main() {
    v_p = in_pos;
    gl_Position = proj * vec4(view * (rot * ((in_pos + in_out * lift) * scale) + offs), 1.0);
}
"""
_SKIN_FS = """
#version 330
uniform vec3 hit;            // where it was struck, in ship radii
uniform vec3 rgb;
uniform float t;             // 0..1 of its life
uniform float reach;         // ship radii
uniform float seed;
uniform float beat;          // which shape the arcs have (they melt from one to the next)
in vec3 v_p;
out vec4 color;
""" + _NOISE + """
float ridge(vec3 p, float sharp) { return pow(1.0 - abs(2.0 * noise(p) - 1.0), sharp); }
float arcs(vec3 p, float n) {
    vec3 o = vec3(n * 3.7 + seed, n * 1.9, seed * 2.3);
    vec3 q = p + 0.09 * (vec3(noise(p * 11.0 + o), noise(p * 11.0 + o + 9.0), noise(p * 11.0 + o + 19.0)) - 0.5);
    return ridge(q * 5.0 + o, 20.0) + 0.6 * ridge(q * 11.0 - o, 14.0);
}
void main() {
    float at = distance(v_p, hit), d = at / reach;
    float fade = 1.0 - t;
    float front = 0.45 + 0.55 * sqrt(t);                     // it runs out over the hull
    float within = 1.0 - smoothstep(front * 0.35, front, d);
    if (within <= 0.0) discard;
    float arc = mix(arcs(v_p, floor(beat)), arcs(v_p, floor(beat) + 1.0), smoothstep(0.5, 1.0, fract(beat)));
    float core = exp(-at * at * 60.0) * fade * fade;         // (as small for a big blast)
    float haze = exp(-at * at * 9.0) * fade * 0.35;
    float bolt = arc * within * fade;
    color = vec4(rgb * (bolt * 1.7 + haze + core) + vec3(0.8, 0.92, 1.0) * (core * 1.1 + bolt * bolt * 0.5), 1.0);
}
"""
_SPHERE_VS = """
#version 330
uniform mat4 proj;
uniform mat3 view;
uniform vec3 offs;
uniform float radius;
in vec3 in_dir;
out vec3 v_d;
out vec3 v_w;
void main() {
    vec3 w = offs + in_dir * radius;
    v_d = in_dir;
    v_w = w;
    gl_Position = proj * vec4(view * w, 1.0);
}
"""
_SPHERE_FS = """
#version 330
uniform sampler2D tex;
uniform vec3 light;
uniform int self_lit;
uniform vec3 atmo;
uniform float has_atmo;
in vec3 v_d;
in vec3 v_w;
out vec4 color;
const float PI = 3.14159265;
void main() {
    vec3 d = normalize(v_d);
    float lon = atan(d.y, d.x);
    if (lon < 0.0) lon += 2.0 * PI;
    float lat = asin(clamp(d.z, -1.0, 1.0));
    vec3 c = texture(tex, vec2(lon / (2.0 * PI), 0.5 - lat / PI)).rgb;
    vec3 V = normalize(-v_w);
    float rim = pow(1.0 - max(dot(d, V), 0.0), 2.5);
    if (self_lit == 1) {
        color = vec4(c * 1.1 + vec3(1.0, 0.9, 0.7) * rim * 0.6, 1.0);
        return;
    }
    float lam = dot(d, light);
    float day = smoothstep(-0.08, 0.25, lam);
    vec3 lit = c * (0.03 + 0.97 * day * max(lam, 0.0) * 1.1 + 0.05 * day);
    lit += atmo * has_atmo * rim * (0.25 + 0.75 * smoothstep(-0.2, 0.4, lam));
    color = vec4(lit, 1.0);
}
"""
# camera-facing quads, additive: soft glows, rings, fireballs
_GLOW_VS = """
#version 330
uniform mat4 proj;
uniform mat3 view;
uniform float px;            // world m per pixel at 1 m (for the minimum size)
in vec2 in_corner;
in vec3 i_pos;
in float i_size;
in vec4 i_col;               // rgb, intensity
in vec3 i_kind;              // kind, t (0..1), seed
out vec2 v_uv;
flat out vec4 v_col;
flat out vec3 v_kind;
void main() {
    vec3 c = view * i_pos;
    float size = max(i_size, 2.5 * px * max(-c.z, 0.0));
    c.xy += in_corner * size;
    v_uv = in_corner;
    v_col = i_col;
    v_kind = i_kind;
    gl_Position = proj * vec4(c, 1.0);
}
"""
_GLOW_FS = """
#version 330
in vec2 v_uv;
flat in vec4 v_col;
flat in vec3 v_kind;
out vec4 color;
""" + _NOISE + """float fbm(vec3 p) {
    float a = 0.5, s = 0.0;
    for (int i = 0; i < 4; i++) { s += a * noise(p); p *= 2.03; a *= 0.5; }
    return s;
}
vec3 fire(float t) {
    vec3 c = mix(vec3(0.20, 0.18, 0.19), vec3(0.75, 0.20, 0.08), smoothstep(0.0, 0.36, t));
    c = mix(c, vec3(1.0, 0.55, 0.10), smoothstep(0.36, 0.6, t));
    c = mix(c, vec3(1.0, 0.85, 0.45), smoothstep(0.6, 0.85, t));
    return mix(c, vec3(1.0), smoothstep(0.85, 1.0, t));
}
void main() {
    float r = length(v_uv);
    if (r > 1.0) discard;
    int kind = int(v_kind.x + 0.5);
    float t = v_kind.y;
    vec3 rgb = v_col.rgb;
    float k = v_col.a;
    vec3 outc;
    if (kind == 0) {                       // soft glow with a hot centre
        float g = exp(-r * r * 9.0);
        float core = exp(-r * r * 60.0);
        outc = rgb * g * k + vec3(1.0) * core * k * 0.8;
    } else if (kind == 1) {                // shock ring
        float ring = exp(-pow((r - 0.85) / 0.06, 2.0));
        outc = rgb * ring * k;
    } else if (kind == 4) {                // the light round a star, from its edge (t) out
        outc = rgb * pow(clamp((1.0 - r) / (1.0 - t), 0.0, 1.0), 1.6) * k;
    } else {                               // fireball
        float n = fbm(vec3(v_uv * 3.2, v_kind.z * 7.1 + t * 2.0));
        float front = 0.3 + 0.7 * (1.0 - pow(1.0 - t, 2.2));
        float edge = front * (0.62 + 0.5 * n);
        float inside = clamp((edge - r) / (0.08 * front) + 0.5, 0.0, 1.0);
        float temp = clamp((1.15 - t * 1.05) * (1.0 - 0.75 * r / max(edge, 1e-3)) + (n - 0.5) * 0.5,
                           0.0, 1.0);
        float dens = clamp((2.2 - t * 2.4 + (n - 0.5) * 3.0) * 1.5, 0.0, 1.0);
        float flash = exp(-pow(r / (0.35 + 0.3 * t), 2.0)) * pow(1.0 - t, 4.0) * 1.6;
        outc = fire(temp) * inside * dens * k * 1.2 + vec3(1.0, 0.95, 0.85) * flash * k;
    }
    color = vec4(outc, 1.0);
}
"""
# beams from tail to head, camera-facing
_BOLT_VS = """
#version 330
uniform mat4 proj;
uniform mat3 view;
uniform float px;
in vec2 in_corner;           // x: 0 tail .. 1 head, y: -1 .. 1 across
in vec3 i_tail;
in vec3 i_head;
in float i_width;
in vec3 i_col;
out vec2 v_uv;
flat out vec3 v_col;
void main() {
    vec3 t = view * i_tail;
    vec3 h = view * i_head;
    vec3 p = mix(t, h, in_corner.x);
    vec3 ax = h - t;
    float len = length(ax);
    ax = len > 1e-4 ? ax / len : vec3(1.0, 0.0, 0.0);
    vec3 side = cross(ax, normalize(p));
    side = length(side) > 1e-5 ? normalize(side) : vec3(0.0, 1.0, 0.0);
    float w = max(i_width, 1.6 * px * max(-p.z, 0.0));
    p += side * in_corner.y * w;
    p += ax * (in_corner.x * 2.0 - 1.0) * w;      // round the ends a little
    v_uv = in_corner;
    v_col = i_col;
    gl_Position = proj * vec4(p, 1.0);
}
"""
_BOLT_FS = """
#version 330
in vec2 v_uv;
flat in vec3 v_col;
out vec4 color;
void main() {
    float y = v_uv.y;
    float taper = 0.25 + 0.75 * pow(clamp(v_uv.x, 0.0, 1.0), 1.4);
    float core = exp(-y * y * 30.0) * taper;
    float glow = exp(-y * y * 4.0) * taper;
    color = vec4(v_col * glow * 0.9 + vec3(1.0) * core * 0.9, 1.0);
}
"""
_STARS_VS = """
#version 330
uniform mat4 proj;
uniform mat3 view;
in vec3 in_dir;
in vec3 in_col;
in float in_size;
out vec3 v_col;
void main() {
    vec3 c = view * (in_dir * 1.0e10);
    v_col = in_col;
    gl_PointSize = in_size;
    gl_Position = proj * vec4(c, 1.0);
}
"""
_STARS_FS = """
#version 330
in vec3 v_col;
out vec4 color;
void main() {
    vec2 d = gl_PointCoord * 2.0 - 1.0;
    float g = exp(-dot(d, d) * 1.6);
    color = vec4(v_col * g, 1.0);
}
"""
_FLAT_VS = """
#version 330
uniform mat4 proj;
uniform mat3 view;
uniform vec3 offs;
uniform float radius;
in vec2 in_corner;
out vec2 v_uv;
void main() {
    vec3 c = view * offs;
    c.xy += in_corner * radius;
    v_uv = in_corner * 0.5 + 0.5;
    gl_Position = proj * vec4(c, 1.0);
}
"""
_FLAT_FS = """
#version 330
uniform sampler2D tex;
uniform sampler2D alpha;
in vec2 v_uv;
out vec4 color;
void main() {
    float a = texture(alpha, v_uv).r;
    color = vec4(texture(tex, v_uv).rgb * a * 0.8, a);
}
"""


def perspective(fov_y: float, aspect: float, near: float, far: float) -> np.ndarray:
    f = 1.0 / math.tan(math.radians(fov_y) / 2)
    m = np.zeros((4, 4))
    m[0, 0] = f / aspect
    m[1, 1] = f
    m[2, 2] = (far + near) / (near - far)
    m[2, 3] = 2 * far * near / (near - far)
    m[3, 2] = -1.0
    return m


def _body(row: dict) -> SimpleNamespace:
    """A body of the recording's header (one from before they had it: its light by its size)."""
    b = SimpleNamespace(kind=row["kind"], pos=np.array(row["pos"], float), radius=float(row["radius"]),
                        seed=row["seed"], look=row["look"], lum=row.get("lum"))
    if b.lum is None:
        b.lum = star_like(b.radius, b.look).lum if b.kind == BodyKind.STAR else 0.0
    return b


def _f4(m: np.ndarray) -> bytes:
    """A matrix for a GLSL uniform (column-major)."""
    return np.ascontiguousarray(m.T, dtype="f4").tobytes()


# ------------------------------------------------------------------- renderer
def open_context(backend: str):
    """(context, renderer name, software?) or raises RuntimeError."""
    import moderngl
    from . import gpu
    attempts = ([{"backend": "egl", "device_index": i} for i in range(4)]
                if sys.platform.startswith("linux") else [{}])
    soft = None
    err = None
    for kw in attempts:
        try:
            ctx = moderngl.create_standalone_context(require=330, **kw)
        except Exception as e:                   # no driver, no device
            err = err or e
            continue
        name = ctx.info.get("GL_RENDERER", "?")
        if any(s in name.lower() for s in gpu.SOFTWARE):
            if soft is None:
                soft = (ctx, name)
            else:
                ctx.release()
            continue
        if soft is not None:
            soft[0].release()
        return ctx, name, False
    if soft is not None and backend != "gpu":
        return soft[0], soft[1], True
    if soft is not None:
        soft[0].release()
    why = gpu.dri_problem() or (f"only a software renderer ({soft[1]})" if soft else str(err))
    raise RuntimeError(f"no GPU for battle films: {why}")


class Renderer:
    def __init__(self, ctx, size: tuple[int, int], rec: Recording) -> None:
        import moderngl
        self.mgl = moderngl
        self.ctx = ctx
        self.W, self.H = size
        samples = min(MSAA, ctx.max_samples)
        self.color = ctx.renderbuffer(size, 4, samples=samples)
        self.depth = ctx.depth_renderbuffer(size, samples=samples)
        self.fbo = ctx.framebuffer([self.color], self.depth)
        self.out_rb = ctx.renderbuffer(size, 4)
        self.out = ctx.framebuffer([self.out_rb])
        self.rec = rec
        self.p_mesh = ctx.program(vertex_shader=_MESH_VS, fragment_shader=_MESH_FS)
        self.p_skin = ctx.program(vertex_shader=_SKIN_VS, fragment_shader=_SKIN_FS)
        self.p_sphere = ctx.program(vertex_shader=_SPHERE_VS, fragment_shader=_SPHERE_FS)
        self.p_glow = ctx.program(vertex_shader=_GLOW_VS, fragment_shader=_GLOW_FS)
        self.p_bolt = ctx.program(vertex_shader=_BOLT_VS, fragment_shader=_BOLT_FS)
        self.p_stars = ctx.program(vertex_shader=_STARS_VS, fragment_shader=_STARS_FS)
        self.p_flat = ctx.program(vertex_shader=_FLAT_VS, fragment_shader=_FLAT_FS)
        self.proj = perspective(FOV_Y, self.W / self.H, NEAR, FAR)
        self.proj_far = perspective(FOV_Y, self.W / self.H, FAR_NEAR, FAR_FAR)
        self.px = 2 * math.tan(math.radians(FOV_Y) / 2) / self.H
        self.meshes: dict[object, tuple] = {}
        self.skins: dict[int, tuple] = {}
        self.hits: dict[tuple, np.ndarray | None] = {}
        self.quad = ctx.buffer(np.array([-1, -1, 1, -1, -1, 1, 1, 1], "f4").tobytes())
        self.strip = ctx.buffer(np.array([0, -1, 1, -1, 0, 1, 1, 1], "f4").tobytes())
        self._spheres: dict[str, object] = {}
        self._sphere_vao = self._sphere_mesh()
        self._stars = self._starfield(int(rec.header.get("id", "0")[:8] or "0", 16))
        self.flick = 0.0
        self.bodies = [_body(b) for b in rec.header.get("bodies", [])]
        star = min((b for b in self.bodies if b.kind == BodyKind.STAR), default=None,
                   key=lambda b: float(np.linalg.norm(b.pos)))         # (the others are other sectors')
        self.star = star
        self.sun_look = star.look if star else ""
        # the ships' light: the fight is small beside the way to a star, so one for all
        lit = GL.hull_light(self._shining(np.zeros(3)))
        way, key, fill = lit or (None, (R.DIFFUSE,) * 3, (R.AMBIENT,) * 3)
        self.sun = _norm(np.array((-0.4, 0.6, 0.5) if way is None else way, float))
        self.p_mesh["key"].value, self.p_mesh["fill"].value = tuple(key), tuple(fill)

    def _shining(self, eye: np.ndarray) -> list:
        """What gives light, nearest first (glow.lights)."""
        rows = [(b, b.seed, tuple(float(x) for x in b.pos - eye)) for b in self.bodies]
        rows.sort(key=lambda r: math.hypot(*r[2]))
        return GL.lights(rows)

    # ---- one-off geometry
    def _sphere_mesh(self):
        n_lat, n_lon = 48, 96
        lat = np.linspace(-math.pi / 2, math.pi / 2, n_lat + 1)
        lon = np.linspace(0, 2 * math.pi, n_lon + 1)
        tris = []
        for i in range(n_lat):
            for j in range(n_lon):
                quad = [(lat[i], lon[j]), (lat[i], lon[j + 1]), (lat[i + 1], lon[j + 1]),
                        (lat[i + 1], lon[j])]
                p = [(math.cos(a) * math.cos(b), math.cos(a) * math.sin(b), math.sin(a))
                     for a, b in quad]
                tris += [p[0], p[1], p[2], p[0], p[2], p[3]]
        buf = self.ctx.buffer(np.array(tris, "f4").tobytes())
        return self.ctx.vertex_array(self.p_sphere, [(buf, "3f", "in_dir")])

    def _starfield(self, seed: int):
        rng = np.random.default_rng(seed or 1)
        d = _norm(rng.normal(size=(STARS, 3)))
        mag = rng.power(0.35, STARS)               # many faint, a few bright
        tint = np.array([(1.0, 0.92, 0.8), (0.8, 0.88, 1.0), (1.0, 1.0, 1.0)])[
            rng.integers(0, 3, STARS)]
        col = tint * (0.35 + 1.1 * mag[:, None])
        size = (1.8 + 3.2 * mag ** 2) * max(1.0, self.H / 720)
        data = np.hstack([d, col, size[:, None]]).astype("f4")
        buf = self.ctx.buffer(data.tobytes())
        return self.ctx.vertex_array(self.p_stars, [(buf, "3f 3f 1f", "in_dir", "in_col", "in_size")])

    def _mesh(self, key, model: dict):
        vao = self.meshes.get(key)
        if vao is not None:
            return vao
        verts = np.array(model["verts"], np.float64)
        rows = []
        for f in model["faces"]:
            a, b, c, sec, mat, two, n, corner = f
            if isinstance(mat, R.Material):
                col = np.array(mat.rgb) / 255.0
                m = (mat.spec, mat.emit, 0.0)
            else:                                  # 0: the faction colour
                col = np.zeros(3)
                m = (0.3, 0.0, 1.0)
            for vi, cn in zip((a, b, c), corner):
                rows.append([*verts[vi], *cn, *col, *m, float(sec if sec is not None else 7)])
        data = np.array(rows, "f4")
        buf = self.ctx.buffer(data.tobytes())
        vao = self.ctx.vertex_array(self.p_mesh, [(buf, "3f 3f 3f 3f 1f", "in_pos", "in_nrm",
                                                   "in_col", "in_mat", "in_sec")])
        engines = [np.array(e, float) for e in model.get("engines", [])]
        self.meshes[key] = (vao, engines)
        return self.meshes[key]

    def _skin(self, number: int, model: dict) -> tuple:
        """A hull as its shield's flare is drawn on it (_SKIN_VS), and its triangles."""
        got = self.skins.get(number)
        if got is None:
            tris, out = skin(model)
            buf = self.ctx.buffer(np.concatenate([tris, out], axis=2).astype("f4").tobytes())
            got = self.skins[number] = (self.ctx.vertex_array(
                self.p_skin, [(buf, "3f 3f", "in_pos", "in_out")]), tris)
        return got

    def _sphere_tex(self, look):
        tex = self._spheres.get(look.name)
        if tex is None:
            img = np.ascontiguousarray(look.tex, dtype=np.uint8)
            tex = self.ctx.texture((img.shape[1], img.shape[0]), 3, img.tobytes())
            tex.build_mipmaps()
            tex.repeat_y = False
            self._spheres[look.name] = tex
        return tex

    # ---- a frame
    def render(self, tau: float, eye: np.ndarray, basis, frame_no: int) -> np.ndarray:
        ctx = self.ctx
        f, r, u = basis
        view = np.array([r, u, -f])               # world -> camera (OpenGL: looks down -z)
        self.flick = 0.5 + 0.5 * math.sin(frame_no * 1.7)
        self.fbo.use()
        # the light that fills space here (glow.py), as the calculator shows it
        lit = GL.tint(self._shining(eye), tuple(float(x) for x in f))
        ambient, shines = lit or (GL.DARK, None)
        ctx.clear(*(c / 255 for c in ambient), 1.0)
        # scenery: the starfield, then nebulae, suns, black holes and planets
        ctx.enable(self.mgl.DEPTH_TEST | self.mgl.BLEND)
        ctx.blend_func = self.mgl.ONE, self.mgl.ONE
        self.fbo.depth_mask = False
        vt = np.ascontiguousarray(view.T, "f4").tobytes()
        for p in (self.p_stars, self.p_flat, self.p_sphere, self.p_glow, self.p_bolt, self.p_mesh, self.p_skin):
            p["view"].write(vt)
        self.p_stars["proj"].write(_f4(self.proj_far))
        ctx.enable(self.mgl.PROGRAM_POINT_SIZE)
        ctx.disable(self.mgl.DEPTH_TEST)          # (at the far plane: depth can't tell them apart)
        self._stars.render(self.mgl.POINTS)
        stations = []
        # Farthest first, each over the last with a depth range of its own: one that
        # held them all could not tell a sun from the far plane, and none was drawn
        for b in sorted(self.bodies, key=lambda b: -float(np.linalg.norm(b.pos - eye))):
            off = b.pos - eye
            if b.kind == BodyKind.STATION:
                stations.append((off, b.radius))
            else:
                halo = shines is not None and shines[4] == b.kind and np.allclose(shines[3], off)
                self._scenery(b, off, (shines[0], shines[1], shines[2], ambient) if halo else None)
        ctx.enable(self.mgl.DEPTH_TEST)
        # the battle itself, in front of all that: a fresh depth buffer
        ctx.disable(self.mgl.BLEND)
        self.fbo.depth_mask = True
        self.fbo.color_mask = (False, False, False, False)
        self.fbo.clear(depth=1.0)
        self.fbo.color_mask = (True, True, True, True)
        self.fbo.use()                            # (masks apply when it is bound)
        p = self.p_mesh
        p["proj"].write(_f4(self.proj))
        p["light"].write(np.asarray(self.sun, "f4").tobytes())
        p["flick"].value = self.flick
        for off, radius in stations:
            if float(np.linalg.norm(off)) > FAR * 0.9:
                continue
            vao, _ = self._mesh("station", D.station())
            self._draw_mesh(vao, off, np.eye(3), radius, (0.6, 0.6, 0.6), 0, 0)
        glows = []
        bolts = []
        k = min(self.rec.n - 1, int(tau))
        frac = tau - k
        for t in self.rec.tracks.values():
            s = sample_track(t, tau)
            if s is None:
                continue
            pos, fw, up = s
            right = np.cross(fw, up)
            rot = np.array([fw, right, up]).T            # model (fwd, right, up) -> world
            model = D.ship_model(t.model)
            radius = _radius(t)
            if model is None:
                continue
            vao, engines = self._mesh(("ship", t.model), model)
            off = pos - eye
            accent = np.array(TEAM_RGB.get(t.team, TEAM_RGB[0])) / 255.0
            self._draw_mesh(vao, off, rot, radius, accent, int(t.dead[k]), int(t.hot[k]))
            if t.thrust[k]:
                ecol = np.array(ENGINE_RGB[t.team]) / 255.0
                for e in engines:
                    ep = off + rot @ (e * radius)
                    glows.append((ep, radius * (0.28 + 0.06 * self.flick), ecol, 1.0, 0, 0, 0))
        # bolts: heads interpolated between ticks (or flown on along their path)
        nxt = self.rec.bolts[k + 1] if k + 1 < self.rec.n else np.zeros((0, BOLT_COLS))
        nxt_by_id = {int(row[0]): row for row in nxt}
        for row in self.rec.bolts[k]:
            bid = int(row[0])
            head = row[2:5]
            d = row[5:8]
            if bid in nxt_by_id:
                head = head * (1 - frac) + nxt_by_id[bid][2:5] * frac
            elif frac > 0.5:
                continue                           # it hit (or ran out) before the next tick
            else:
                head = head + d * row[8] * TICK_S * frac
            streak = max(row[9], 40.0)
            tail = head - d * streak
            team, style = int(row[10]), int(row[11])
            col = np.array(FX.bolt_rgb(team, style)) / 255.0
            width = FX.BOLT_STYLES.get(style, FX.BOLT_STYLES[0])[0] * 0.9
            bolts.append((tail - eye, head - eye, width, col))
        # rockets: motor glow and a trail of fading puffs
        hist = range(max(0, k - TRAIL_GLOW), k + 1)
        for row in self.rec.rockets[k]:
            rid = int(row[0])
            pos = row[2:5] + row[5:8] * TICK_S * frac
            hot, cold = FX.MOTOR_RGB.get(int(row[9]), FX.MOTOR_RGB[0])
            col = np.array(hot if row[8] else cold) / 255.0
            glows.append((pos - eye, 4.5, col, 1.2, 0, 0, 0))
            for j, kk in enumerate(hist):
                if kk == k:
                    continue
                for prow in self.rec.rockets[kk]:
                    if int(prow[0]) == rid:
                        age = (k - kk + frac) / TRAIL_GLOW
                        glows.append((prow[2:5] - eye, 3.0 + 5.0 * age,
                                      col * (1 - age) + np.array((0.25, 0.25, 0.28)) * age,
                                      0.45 * (1 - age), 0, 0, 0))
                        break
        # explosions and shield flares
        flares = []
        eff = self.rec.effects
        if len(eff):
            for row in eff:
                kind = int(row[9])
                life = FX.frames_for(kind) / FX.FX_RATE * 1.4 / TICK_S
                age = tau - row[0]
                seed = float(int(row[1]) % 97)
                if row[11] and 0 <= age < FLARE_TICKS:            # against a shield
                    flares.append((row, age / FLARE_TICKS, seed))
                if not 0 <= age < life:
                    continue
                t01 = age / life
                pos = row[3:6] + row[6:9] * age * TICK_S - eye
                on = self._hit_at(row, tau) if kind != FX.DEATH else None
                if on is not None:                   # on the hull, where it was struck
                    pos = on - eye
                size = float(row[10]) * (1.6 if kind == FX.DEATH else 1.2)
                if row[11]:                          # a shield took it: its flare is the thing to see
                    size *= SHIELDED_BLAST
                glows.append((pos, size, (1.0, 0.6, 0.2), 0.7 * (1.0 - t01) ** 2 if row[11] else 1.0, 2, t01, seed))
                if kind == FX.DEATH:
                    glows.append((pos, size * (0.6 + 2.2 * t01), (1.0, 0.75, 0.45),
                                  0.8 * (1 - t01), 1, t01, seed))
                    glows.append((pos, size * 3.0, (1.0, 0.55, 0.25), 0.6 * (1 - t01) ** 2,
                                  0, t01, seed))
        ctx.enable(self.mgl.BLEND)
        ctx.blend_func = self.mgl.ONE, self.mgl.ONE
        self.fbo.depth_mask = False
        for flare in flares:
            self._shield_flare(*flare, eye, tau, glows)
        if bolts:
            self._bolts(bolts)
        if glows:
            self._glows(glows, self.proj)
        self.fbo.depth_mask = True
        ctx.disable(self.mgl.BLEND)
        ctx.copy_framebuffer(self.out, self.fbo)
        raw = self.out.read(components=3)
        img = np.frombuffer(raw, np.uint8).reshape(self.H, self.W, 3)
        return img[::-1].copy()

    def _scenery(self, b, off: np.ndarray, halo) -> None:
        """A nebula, sun, black hole or planet. `halo`: (level, colour, the shining
        thing's radius, the colour of space) if space glows round it."""
        ctx, d = self.ctx, float(np.linalg.norm(off))
        disc = b.radius
        if b.kind == BodyKind.BLACK_HOLE:
            disc = PH.disc_radius(b.radius)           # the hot matter round it
        near = max(1.0, (d - b.radius) * 0.5 if d > b.radius else d * 1e-3)
        proj = perspective(FOV_Y, self.W / self.H, near, (d + disc) * 4.0)
        ctx.enable(self.mgl.BLEND)
        ctx.disable(self.mgl.DEPTH_TEST)
        self.fbo.depth_mask = False
        if b.kind == BodyKind.NEBULA:
            self.p_flat["proj"].write(_f4(proj))
            self._flat(D.nebula(b.seed), off, b.radius)
            return
        if halo is not None:
            level, rgb, r0, ambient = halo
            r = r0 + d * GL.halo_width(level) / VW.FOCAL
            col = np.subtract(GL.core(level, rgb, ambient), ambient) / 255.0
            self._glows([(off, r, col, 1.0, 4, r0 / r, 0)], proj, fade=False)
        if b.kind == BodyKind.BLACK_HOLE:
            self.p_flat["proj"].write(_f4(proj))
            ctx.blend_func = self.mgl.ONE, self.mgl.ONE_MINUS_SRC_ALPHA      # (its shadow hides what is behind)
            self._flat(D.hole(b.look), off, disc)
            ctx.blend_func = self.mgl.ONE, self.mgl.ONE
            return
        if d < b.radius * 1.001:
            return                                    # (the camera is inside it)
        if b.kind == BodyKind.STAR:
            rgb = tuple(c / 255 for c in D.star_kind(b.look).rgb)
            self._glows([(off, b.radius * 2.6, rgb, 0.9, 0, 0, 0)], proj, fade=False)
        ctx.disable(self.mgl.BLEND)
        ctx.enable(self.mgl.DEPTH_TEST)
        self.fbo.color_mask = (False, False, False, False)
        self.fbo.depth_mask = True
        self.fbo.clear(depth=1.0)
        self.fbo.color_mask = (True, True, True, True)
        self.fbo.use()                                # (masks apply when it is bound)
        star = b.kind == BodyKind.STAR
        look = D.star(b.seed, b.look) if star else D.planet(b.seed, b.look, self.sun_look)
        self._sphere_tex(look).use(0)
        p = self.p_sphere
        p["proj"].write(_f4(proj))
        p["tex"].value = 0
        p["offs"].write(np.asarray(off, "f4").tobytes())
        p["radius"].value = float(b.radius)
        way = _norm(self.star.pos - b.pos) if self.star is not None and not star else self.sun
        p["light"].write(np.asarray(way, "f4").tobytes())
        p["self_lit"].value = 1 if star else 0
        atmo = look.atmosphere
        p["atmo"].write(np.asarray(np.array(atmo or (0, 0, 0)) / 255.0, "f4").tobytes())
        p["has_atmo"].value = 1.0 if atmo else 0.0
        self._sphere_vao.render()

    def _struck(self, row) -> np.ndarray | None:
        """Where on the hull (ship radii, model axes) an effect's shot hit the ship
        it is on; None without one, or a hull to hit."""
        key = (float(row[0]), int(row[1]))
        if key not in self.hits:
            tr = self.rec.tracks.get(int(row[2]))
            then = sample_track(tr, float(row[0])) if tr is not None else None
            model = D.ship_model(tr.model) if tr is not None else None
            self.hits[key] = None if then is None or model is None else struck(
                self._skin(tr.model, model)[1], _axes(then).T @ (row[3:6] - then[0]))
        return self.hits[key]

    def _hit_at(self, row, tau: float) -> np.ndarray | None:
        """... and where that is now."""
        hit = self._struck(row)
        s = sample_track(self.rec.tracks[int(row[2])], tau) if hit is not None else None
        return None if s is None else s[0] + _axes(s) @ (hit * _radius(self.rec.tracks[int(row[2])]) * 1.03)

    def _shield_flare(self, row, t01: float, seed: float, eye: np.ndarray, tau: float, glows: list) -> None:
        """A shield soaking a hit: arcs crawling over the struck ship's hull from
        where it was hit, and a flash there. It stays at that place on the hull as
        the ship turns, and spreads further the bigger the blast."""
        rgb = np.array(SHIELD_RGB) / 255.0
        tr = self.rec.tracks.get(int(row[2]))
        s = sample_track(tr, tau) if tr is not None else None
        hit = self._struck(row)
        if s is None or hit is None:                        # the ship is gone: where it was struck
            glows.append((row[3:6] - eye, 12.0, rgb, (1.0 - t01) ** 2, 0, 0, 0))
            return
        vao, _ = self._skin(tr.model, D.ship_model(tr.model))
        radius = _radius(tr)
        rot, off = _axes(s), s[0] - eye
        p = self.p_skin
        p["proj"].write(_f4(self.proj))
        p["rot"].write(np.ascontiguousarray(rot.T, "f4").tobytes())
        p["offs"].write(np.asarray(off, "f4").tobytes())
        p["scale"].value, p["lift"].value = radius, SHIELD_SKIN
        p["hit"].value, p["rgb"].value = tuple(map(float, hit)), tuple(map(float, rgb))
        p["t"].value, p["seed"].value = float(t01), float(seed)
        p["beat"].value = float(t01 * FLARE_S * FLARE_BEAT)
        p["reach"].value = flare_reach(float(row[10]), radius)
        vao.render()
        glows.append((self._hit_at(row, tau) - eye, radius * 0.45, rgb, 1.1 * (1.0 - t01) ** 3, 0, 0, 0))

    def _draw_mesh(self, vao, off, rot, scale, accent, dead, hot) -> None:
        p = self.p_mesh
        p["rot"].write(np.ascontiguousarray(rot.T, "f4").tobytes())
        p["offs"].write(np.asarray(off, "f4").tobytes())
        p["scale"].value = float(scale)
        p["accent"].write(np.asarray(accent, "f4").tobytes())
        p["dead"].value = int(dead)
        p["hot"].value = int(hot)
        vao.render()

    def _glows(self, glows, proj, fade: bool = True) -> None:
        # a blast right on the camera (a hit on the pilot it rides with) is
        # seen through, not as a wall of fire over the whole frame
        data = np.array([[*g[0], g[1], *g[2], g[3] * (_near_fade(g[0], g[1]) if fade else 1.0), g[4], g[5], g[6]]
                         for g in glows], "f4")
        inst = self.ctx.buffer(data.tobytes())
        p = self.p_glow
        p["proj"].write(_f4(proj))
        p["px"].value = self.px
        vao = self.ctx.vertex_array(p, [(self.quad, "2f", "in_corner"),
                                        (inst, "3f 1f 4f 3f/i", "i_pos", "i_size", "i_col", "i_kind")])
        vao.render(self.mgl.TRIANGLE_STRIP, instances=len(glows))
        vao.release()
        inst.release()

    def _bolts(self, bolts) -> None:
        data = np.array([[*t, *h, w, *c] for t, h, w, c in bolts], "f4")
        inst = self.ctx.buffer(data.tobytes())
        p = self.p_bolt
        p["proj"].write(_f4(self.proj))
        p["px"].value = self.px
        vao = self.ctx.vertex_array(p, [(self.strip, "2f", "in_corner"),
                                        (inst, "3f 3f 1f 3f/i", "i_tail", "i_head", "i_width",
                                         "i_col")])
        vao.render(self.mgl.TRIANGLE_STRIP, instances=len(bolts))
        vao.release()
        inst.release()

    def _flat(self, look, off, radius) -> None:
        key = "flat:" + look.name
        tex = self._spheres.get(key)
        if tex is None:
            rgb = np.ascontiguousarray(np.clip(look.rgb[::-1], 0, 255).astype(np.uint8))   # (OpenGL: from the bottom up)
            a = np.ascontiguousarray((np.clip(look.alpha[::-1], 0, 1) * 255).astype(np.uint8))
            tex = (self.ctx.texture((rgb.shape[1], rgb.shape[0]), 3, rgb.tobytes()),
                   self.ctx.texture((a.shape[1], a.shape[0]), 1, a.tobytes()))
            self._spheres[key] = tex
        tex[0].use(0)
        tex[1].use(1)
        p = self.p_flat
        p["tex"].value = 0
        p["alpha"].value = 1
        p["offs"].write(np.asarray(off, "f4").tobytes())
        p["radius"].value = float(radius)
        vao = self.ctx.vertex_array(p, [(self.quad, "2f", "in_corner")])
        vao.render(self.mgl.TRIANGLE_STRIP)
        vao.release()

    def project(self, eye, basis, p: np.ndarray) -> tuple[float, float, float] | None:
        """Screen position (px) and distance of a world point, or None if behind."""
        f, r, u = basis
        d = p - eye
        z = float(np.dot(d, f))
        if z < 1.0:
            return None
        k = 1.0 / (math.tan(math.radians(FOV_Y) / 2) * z)
        x = self.W / 2 + float(np.dot(d, r)) * k * self.H / 2
        y = self.H / 2 - float(np.dot(d, u)) * k * self.H / 2
        return x, y, z


# ------------------------------------------------------------------- overlays
def _font(size: int):
    from PIL import ImageFont
    try:
        return ImageFont.load_default(size=size)
    except TypeError:                              # Pillow < 10.1
        return ImageFont.load_default()


class Overlay:
    def __init__(self, size: tuple[int, int], rec: Recording) -> None:
        self.W, self.H = size
        s = self.H / 720
        self.big = _font(int(34 * s))
        self.mid = _font(int(20 * s))
        self.small = _font(int(15 * s))
        self.title, self.sub = film_titles(rec)

    def draw(self, img: np.ndarray, sec: float, labels) -> np.ndarray:
        from PIL import Image, ImageDraw
        im = Image.fromarray(img)
        d = ImageDraw.Draw(im, "RGBA")
        s = self.H / 720
        for x, y, text, team, tiny in labels:
            col = TEAM_RGB.get(team, TEAM_RGB[0])
            if tiny:
                rr = 7 * s
                d.rectangle((x - rr, y - rr, x + rr, y + rr), outline=(*col, 200), width=1)
            d.text((x, y - 16 * s), text, font=self.small, fill=(*col, 220), anchor="ms")
        if sec < TITLE_S:
            a = min(1.0, sec / 0.6, (TITLE_S - sec) / 0.8)
            a = max(0.0, a)
            pad = int(36 * s)
            d.rectangle((0, self.H - int(118 * s), self.W, self.H), fill=(0, 0, 10, int(150 * a)))
            d.text((pad, self.H - int(76 * s)), self.title, font=self.big,
                   fill=(255, 255, 255, int(255 * a)))
            d.text((pad, self.H - int(36 * s)), self.sub, font=self.mid,
                   fill=(150, 200, 255, int(255 * a)))
        d.text((self.W - int(18 * s), int(16 * s)), "EXPANCE", font=self.mid,
               fill=(255, 255, 255, 110), anchor="ra")
        return np.asarray(im)


def film_titles(rec: Recording) -> tuple[str, str]:
    h, t = rec.header, rec.trailer
    sx, sy = h.get("sector", (0, 0))
    where = f"Sector {sx},{sy}" + (f", near {h['near']}" if h.get("near") else "")
    pilots = list(t.get("pilots", []))
    who = ", ".join(pilots[:3]) + (f" +{len(pilots) - 3}" if len(pilots) > 3 else "")
    vex = int(t.get("vex", 0))
    sub = who + (f" vs {vex} Vex" if vex else "")
    kills = int(t.get("kills", 0))
    if kills:
        sub += f"  //  {kills} destroyed"
    return where, sub


# ---------------------------------------------------------------------- film
def compose(rec_path: str, video: str, poster: str, backend: str = "auto",
            size: tuple[int, int] | None = None, fps: int = FPS,
            ffmpeg: str = "ffmpeg") -> dict:
    """Render and encode one film; returns its record for the website."""
    rec = load(rec_path)
    ctx, gl_name, software = open_context(backend)
    if size is None:
        size = SOFT_SIZE if software else SIZE
    W, H = size
    eye, look, shots = plan(rec, fps)
    ren = Renderer(ctx, size, rec)
    over = Overlay(size, rec)
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(fps), "-i", "pipe:0",
           "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
           "-threads", "2", "-movflags", "+faststart", "-f", "mp4", video]
    enc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    per_tick = 1.0 / (TICK_S * fps)
    best, best_score, prev_up = None, -1.0, None
    t0 = time.monotonic()
    try:
        for i in range(len(eye)):
            tau = i * per_tick
            basis = camera_basis(eye[i], look[i], prev_up)
            prev_up = basis[2]
            img = ren.render(tau, eye[i], basis, i)
            labels = []
            k = min(rec.n - 1, int(tau))
            for t in rec.tracks.values():
                if not t.part[k]:
                    continue
                s = sample_track(t, tau)
                if s is None:
                    continue
                pr = ren.project(eye[i], basis, s[0])
                if pr is None or not (0 <= pr[0] < W and 0 <= pr[1] < H):
                    continue
                px_size = _radius(t) / (math.tan(math.radians(FOV_Y) / 2) * pr[2]) * H / 2
                name = rec.names.get(t.id) or ("Vex" if t.team == 1 else "")
                if name or px_size < LABEL_MIN_PX:
                    labels.append((pr[0], pr[1] - px_size, name, t.team, px_size < LABEL_MIN_PX))
            img = over.draw(img, i / fps, labels)
            enc.stdin.write(img.tobytes())
            score = float(img.mean()) * (1.0 if i / fps > TITLE_S else 0.1)
            if score > best_score:
                best, best_score = img, score
        enc.stdin.close()
        err = enc.stderr.read().decode("utf-8", "replace")
        if enc.wait() != 0:
            raise RuntimeError(f"ffmpeg failed: {err.strip()[-400:]}")
    except BaseException:
        if enc.poll() is None:
            enc.kill()
        raise
    from PIL import Image
    if best is not None:
        im = Image.fromarray(best)
        im.thumbnail((640, 360))
        im.save(poster, "JPEG", quality=82)
    title, sub = film_titles(rec)
    h, t = rec.header, rec.trailer
    return {"id": h["id"], "time": int(h.get("time", 0)), "world": h.get("world", ""),
            "sector": list(h.get("sector", (0, 0))), "near": h.get("near", ""),
            "title": title, "subtitle": sub, "pilots": list(t.get("pilots", []))[:12],
            "vex": int(t.get("vex", 0)), "kills": int(t.get("kills", 0)),
            "losses": int(t.get("losses", 0)), "seconds": round(len(eye) / fps, 1),
            "width": W, "height": H, "renderer": ("software: " if software else "") + gl_name,
            "render_s": round(time.monotonic() - t0, 1),
            "bytes": os.path.getsize(video)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m expance_server.battlefilm",
                                 description="Compose a battle recording into a video.")
    ap.add_argument("--backend", choices=("auto", "gpu", "software"), default="auto")
    ap.add_argument("--size", default="", help="WxH (default 1280x720; 854x480 in software)")
    ap.add_argument("--fps", type=int, default=FPS)
    ap.add_argument("--nice", type=int, default=10, help="lower this process's priority by N")
    ap.add_argument("recording")
    ap.add_argument("video")
    ap.add_argument("poster")
    a = ap.parse_args(argv)
    if a.nice > 0 and hasattr(os, "nice"):
        try:
            os.nice(a.nice)
        except OSError:
            pass
    size = None
    if a.size:
        try:
            w, h = (int(x) for x in a.size.lower().split("x"))
        except ValueError:
            ap.error("--size must be WxH")
        if not (64 <= w <= 3840 and 64 <= h <= 2160) or w % 2 or h % 2:
            ap.error("--size: even numbers, 64x64 to 3840x2160")
        size = (w, h)
    if not 1 <= a.fps <= 60:
        ap.error("--fps must be 1-60")
    try:
        meta = compose(a.recording, a.video, a.poster, a.backend, size, a.fps)
    except (RuntimeError, ValueError, OSError) as e:
        print(f"battlefilm: {e}", file=sys.stderr)
        return 2
    print(json.dumps(meta))
    return 0


if __name__ == "__main__":
    sys.exit(main())
