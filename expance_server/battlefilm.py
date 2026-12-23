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
number, scenery from defaults.py), at the recorded 10 ticks a second
interpolated to the film's frame rate: lit meshes for ships and stations,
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

import numpy as np

from . import defaults as D
from . import fx as FX
from . import raster as R
from .protocol import BodyKind, Color

FORMATS = (1, 2)              # recording formats read (battles.FORMAT); 2 adds who died
EFF_COLS = 14                 # tick index + an e row: id on xyz vel kind size shield victim by
TICK_S = 0.1
SIZE = (1280, 720)
SOFT_SIZE = (854, 480)
FPS = 30
FOV_Y = 50.0                  # degrees
ASPECT = 16 / 9
TAN_HALF_Y = math.tan(math.radians(FOV_Y) / 2)
TAN_HALF_X = TAN_HALF_Y * ASPECT
NEAR, FAR = 0.5, 2.0e5        # m: the battle pass
FAR_NEAR, FAR_FAR = 50.0, 1.0e11   # m: scenery pass (planets, suns)
MSAA = 4
STARS = 3200
SHOT_S = 9.0                  # s per shot before the director changes framing
KILL_SHOT_S = 3.5             # s on an explosion
WIDE_MAX = 1400.0             # m: a wide shot pulls back at most this far (ships stay visible)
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
SHIELD_BUBBLE = 1.3          # a shield's radius, in ship radii
FLARE_TICKS = 9.0            # how long a shield flare lasts (ticks)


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
    end = trailer.get("end", frames[-1]["t"] if frames else 0)
    frames = [fr for fr in frames if fr["t"] <= end]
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
        bolts.append(np.array(fr["b"], np.float64).reshape(-1, 12))
        rockets.append(np.array(fr["r"], np.float64).reshape(-1, 10))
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
        decay = math.exp(-1.0 / 30.0)
        out = np.zeros(n)
        acc = 0.0
        for k in range(n):
            acc = acc * decay + act[k]
            out[k] = acc
        back = 0.0
        for k in range(n - 1, -1, -1):           # a little anticipation too
            back = back * math.exp(-1.0 / 10.0) + act[k]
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
# Every frame the director picks a *shot*: a direction to look from, the
# things that must be in the picture (ships with their size, a round in
# flight, an explosion), and the ship the camera rides with (its anchor).
# The camera then goes as close as it can while every one of those things
# stays inside the frame (`_fit`). Kills take over the film: from just
# before the killing round leaves the killer, over the killer's shoulder at
# the victim (source, tracer, impact), then in on the explosion. Between
# kills it cuts between over-the-shoulder views of the focus ship and its
# foe both ways and a side view of both. Then the eye and look point are
# smoothed relative to their anchors and kept in frame (`plan`).
CHASE, WIDE, REVERSE, KILL, SOLO = range(5)
SHOTS = ((CHASE, 8.0), (REVERSE, 6.0), (CHASE, 8.0), (WIDE, 5.0))   # (shot, s), in turn
UP = np.array((0.0, 0.0, 1.0))
SHOULDER = (0.06, 0.45)       # over-the-shoulder: the view is off the line of fire by (tan) ...
SHOULDER_M = (5.0, 40.0)      # ... what puts the near ship this many radii + metres off it
LIFT = (0.03, 0.12)           # ... and looks down on it by (tan) ...
LIFT_M = (2.5, 20.0)          # ... what puts the far ship this many radii + metres below
WIDE_RANGE = 1200.0           # m: a side view of both only when they are this close ...
REVERSE_RANGE = 2500.0        # ... and the view from behind the foe (else the chase view)
FRAME_RANGE = 6000.0          # m: a foe farther than this from the focus is not framed with it
NEAR_GAP = 20.0               # m (+ 3.5 radii): the camera keeps this far from the nearest ship
FIT_SHARE = 0.72              # the share of the half-frame the fitted things fill
KILL_LEAD = 10                # ticks before the killing round is fired that the kill shot starts
KILL_PRE_MIN, KILL_PRE_MAX = 15, 90    # ticks of kill shot before the death, at least / at most
KILL_POST = 30                # ticks on the explosion
BLAST_FIT = 2.2               # the explosion framed as a sphere this many times its size
FAR_KILL = 2000.0             # m: a kill this far from the camera is flown to early ...
FAR_EARLY = int(GLIDE_MAX_S / TICK_S) + 5   # ... by this many ticks
KILL_NEAR = 3000.0            # m: another kill this close is framed with the one in view


def pick_hero(rec: Recording) -> Track | None:
    players = [t for t in rec.tracks.values() if t.team == 0 and t.part.any()]
    if not players:
        return None
    return max(players, key=lambda t: (float(t.activity.sum()), -t.id))


FOE_STICK = 1.6               # another foe must score this much better to take the shot


def _foe_of(rec: Recording, hero: Track, k: int, hp: np.ndarray,
            current: Track | None = None) -> Track | None:
    """The ship the hero is fighting at tick k (the other side, within
    FRAME_RANGE): busy and close scores high. The current foe keeps the shot
    unless another clearly beats it (the camera would swing between two Vex
    otherwise)."""
    best, bs = None, -1.0
    keep = -1.0
    for t in rec.tracks.values():
        if t is hero or t.team == hero.team or not t.alive[k] or not t.part[k] \
                or np.isnan(t.pos[k, 0]):
            continue
        d = float(np.linalg.norm(t.pos[k] - hp))
        if d > FRAME_RANGE:
            continue
        score = (1.0 + t.activity[k]) / (1.0 + d / 800.0)
        if t is current:
            keep = score
        if score > bs:
            best, bs = t, score
    if keep >= 0 and bs < keep * FOE_STICK:
        return current
    return best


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
    start: int = 0             # the kill shot: [start, end)
    end: int = 0
    view: np.ndarray | None = None             # the kill shot's direction (set once)
    from_victim: bool = False  # filmed from the victim's side (the killer was too far off)
    checked: bool = False      # its distance from the camera has been looked at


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
    killing round where the recording says (format 2), and the span of the
    film each kill shot takes."""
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
    for x in kills:
        x.start = max(0, min(x.fire - KILL_LEAD, x.death - KILL_PRE_MIN), x.death - KILL_PRE_MAX)
        x.end = x.death + KILL_POST
    return kills


def _lead_kill(active: list[Kill], tau: float) -> Kill:
    """Of the kills under way, the one the shot is built on: the next to
    happen (its round may be in flight), else the latest explosion."""
    coming = [x for x in active if tau < x.death]
    if coming:
        return min(coming, key=lambda x: x.death)
    return max(active, key=lambda x: x.death)


def _fit(view: np.ndarray, things: list[tuple[np.ndarray, float]], near: list[tuple[np.ndarray, float]]
         ) -> tuple[np.ndarray, np.ndarray]:
    """(eye, look): looking along `view`, as close as the camera can be with
    every (point, radius) in `things` inside FIT_SHARE of the frame and the
    ships in `near` at least NEAR_GAP + 3.5 radii in front of it."""
    f = view / max(float(np.linalg.norm(view)), 1e-9)
    r = np.cross(f, UP)
    if np.linalg.norm(r) < 1e-6:
        r = np.cross(f, (1.0, 0.0, 0.0))
    r /= np.linalg.norm(r)
    u = np.cross(r, f)
    xs = np.array([np.dot(p, r) for p, _ in things])
    ys = np.array([np.dot(p, u) for p, _ in things])
    zs = np.array([np.dot(p, f) for p, _ in things])
    rad = np.array([q for _, q in things])
    cx = (float((xs + rad).max()) + float((xs - rad).min())) / 2
    cy = (float((ys + rad).max()) + float((ys - rad).min())) / 2
    ez = float(np.min(zs - np.maximum((np.abs(xs - cx) + rad) / (TAN_HALF_X * FIT_SHARE),
                                       (np.abs(ys - cy) + rad) / (TAN_HALF_Y * FIT_SHARE))))
    for p, q in near:
        ez = min(ez, float(np.dot(p, f)) - (NEAR_GAP + 3.5 * q))
    eye = cx * r + cy * u + ez * f
    reach = max(float(zs.max()) - ez, 1.0)
    look = eye + f * min(reach, 0.5 * (float(zs.min()) + float(zs.max())) - ez + 1.0)
    return eye, look


def _shoulder(a: np.ndarray, side: np.ndarray, dist: float = 1000.0, radius: float = 15.0
              ) -> np.ndarray:
    """Looking along a (the line of fire, `dist` long), a little off it and
    from above: the far ship SHOULDER_M off the near one sideways, so the
    camera can stay close behind the near one at any range."""
    tilt = (SHOULDER_M[0] * radius + SHOULDER_M[1]) / max(dist, 1.0)
    lift = (LIFT_M[0] * radius + LIFT_M[1]) / max(dist, 1.0)
    return (a + side * min(SHOULDER[1], max(SHOULDER[0], tilt))
            - UP * min(LIFT[1], max(LIFT[0], lift)))


def plan(rec: Recording, fps: int = FPS) -> tuple[np.ndarray, np.ndarray, list[int]]:
    """The camera: (eye, look) for every film frame, and the shot of each."""
    nframes = int((rec.n - 1) * TICK_S * fps) + 1
    per_tick = 1.0 / (TICK_S * fps)
    hero = pick_hero(rec)
    kills = find_kills(rec)
    for t in rec.tracks.values():             # a respawn or a jump starts a new track segment
        t.seg = np.cumsum(t.jump)
    eye = np.zeros((nframes, 3))
    look = np.zeros((nframes, 3))
    subject = np.full((nframes, 3), np.nan)       # what must stay in frame
    second = np.full((nframes, 3), np.nan)        # and what should too, if it fits
    target = np.zeros((nframes, 3))               # the anchor: the camera rides with it
    tkey: list = []
    shots = []
    side_prev = None
    focus = hero
    foe = None
    last = (rec.centres[0], np.array((1.0, 0.0, 0.0)), "start")
    cycle = sum(s for _, s in SHOTS)
    for i in range(nframes):
        tau = i * per_tick
        k = min(rec.n - 1, int(tau))
        sec = i / fps
        for x in kills:                       # far from the camera: begin a glide's length sooner
            if not x.checked and tau >= x.start - FAR_EARLY and i:
                x.checked = True
                who = x.killer if x.killer is not None else x.victim
                s_ = sample_track(who, float(x.start)) if who is not None else None
                if s_ is not None and float(np.linalg.norm(s_[0] - target[i - 1])) > FAR_KILL:
                    x.start = max(0, x.start - FAR_EARLY)
        active = [x for x in kills if x.start <= tau < x.end]
        kill = _lead_kill(active, tau) if active else None
        if kill is not None:
            shot, things, near, key, anchor_p, subj, sec2 = _kill_shot(
                kill, tau, side_prev, target[i - 1] if i else None)
            for other in active:              # the others under way, if close: in the picture too
                if other is not kill:
                    o_things = _kill_things(other, tau)
                    if all(float(np.linalg.norm(p_ - things[0][0])) < KILL_NEAR
                           for p_, _ in o_things):
                        things += o_things
            side_prev = _side(kill.view, side_prev)
        else:
            # the focus: the hero while it is in the fight, else whoever is busiest
            hs_ = sample_track(hero, tau) if hero is not None else None
            if hs_ is not None and hero.part[k]:
                focus, fs_ = hero, hs_
            else:
                fs_ = sample_track(focus, tau) if focus is not None else None
                if fs_ is None or not focus.part[k]:
                    focus = _busiest(rec, k, tau) or focus
                    fs_ = sample_track(focus, tau) if focus is not None else None
            if fs_ is None:
                p, fw, key = last
            else:
                p, fw = fs_[0], fs_[1]
                key = ("ship", focus.id, int(focus.seg[k]))
            last = (p, fw, key)
            fr = _radius(focus)
            foe = _foe_of(rec, focus, k, p, foe) if focus is not None else None
            fo = sample_track(foe, tau) if foe is not None else None
            t_in = sec % cycle
            shot = SHOTS[-1][0]
            for s_, d_ in SHOTS:
                if t_in < d_:
                    shot = s_
                    break
                t_in -= d_
            subj, sec2 = p, None
            if fo is None:
                shot = SOLO
                ang = sec * math.radians(8.0)
                side_prev = _side(fw, side_prev)
                view = fw * math.cos(ang) + side_prev * math.sin(ang) - UP * 0.35   # (solo)
                things = [(p, fr * 1.6)]
                near = [(p, fr)]
                anchor_p = p
            else:
                q = fo[0]
                qr = _radius(foe)
                a = _norm(q - p)
                side_prev = _side(a, side_prev)
                sec2 = q
                dpq = float(np.linalg.norm(q - p))
                if (shot == WIDE and dpq > WIDE_RANGE) or (shot == REVERSE and dpq > REVERSE_RANGE):
                    shot = CHASE                  # (the ships would be specks)
                if shot == CHASE:
                    view, anchor_p = _shoulder(a, side_prev, dpq, fr), p
                    near = [(p, fr)]
                elif shot == REVERSE:
                    view, anchor_p = _shoulder(-a, side_prev, dpq, qr), q
                    key = ("ship", foe.id, int(foe.seg[k]))
                    near = [(q, qr)]          # (the focus stays the subject: the far ship here)
                else:
                    view, anchor_p = -side_prev + a * 0.2 - UP * 0.3, p
                    near = [(p, fr), (q, qr)]
                things = [(p, fr * 1.3), (q, qr * 1.3)]
        e, lk = _fit(view if kill is None else kill.view, things, near)
        eye[i], look[i], target[i] = e, lk, anchor_p
        tkey.append(key)
        subject[i] = subj
        if sec2 is not None:
            second[i] = sec2
        shots.append(shot)
    # Smooth and speed-cap the camera relative to what the shot is built on,
    # not in the world: the ships move hundreds of m/s, and a world-space
    # average over a second or two drifts off them. Relative to it only the
    # framing changes are smoothed. When the shot moves to another ship (or
    # an explosion) the anchor glides over to it (speed-capped), so the
    # camera flies there, never jumps.
    alpha = 1.0 - math.exp(-1.0 / (SMOOTH_S * fps))
    anchor = _anchors(target, tkey, fps)
    eye -= target
    look -= target
    for arr in (eye, look):
        _zero_phase_polar(arr, alpha)
    _cap_speed(eye, np.full(nframes, CAM_SPEED / fps))
    _cap_speed(look, np.full(nframes, CAM_SPEED * 2.5 / fps))
    ease = 1.0 - math.exp(-1.0 / (EASE_S * fps))    # (round off where the cap let go)
    for arr in (eye, look):
        _zero_phase_polar(arr, ease)
    eye += anchor
    look += anchor
    _keep_in_frame(eye, look, subject, second, alpha)
    return eye, look, shots


def _busiest(rec: Recording, k: int, tau: float) -> Track | None:
    best, bs = None, -1.0
    for t in rec.tracks.values():
        if not t.part[k] or sample_track(t, tau) is None:
            continue
        s = float(t.activity[k]) + (0.5 if t.team == 0 else 0.0)
        if s > bs:
            best, bs = t, s
    return best


def _kill_shot(kill: Kill, tau: float, side_prev, cam: np.ndarray | None):
    """The kill shot at tau: (shot, things, near, anchor key, anchor point,
    subject, second subject). Before the death, over the killer's shoulder
    at the victim with the round in flight; after it, the explosion (and any
    other close by)."""
    k = int(tau)
    vs = sample_track(kill.victim, tau) if kill.victim is not None else None
    ks = sample_track(kill.killer, tau) if kill.killer is not None else None
    if kill.view is None:                  # fixed for the whole kill shot: no swing
        src = None
        if kill.killer is not None:
            s0 = sample_track(kill.killer, min(float(kill.death), max(tau, float(kill.fire))))
            src = s0[0] if s0 is not None else None
        if src is not None:
            span = float(np.linalg.norm(kill.pos - src))
            a = _norm(kill.pos - src)
            # can the camera reach the killer's shoulder before the round
            # lands? If not, and the victim is nearer, film it from the
            # victim's side, the round coming at it
            if cam is not None and ks is not None and vs is not None:
                lead = max(0.0, (kill.death - tau) * TICK_S)
                far = float(np.linalg.norm(ks[0] - cam))
                if far > CAM_SPEED * 0.5 * lead and float(np.linalg.norm(vs[0] - cam)) < far:
                    kill.from_victim = True
                    a = -a
        elif vs is not None:
            a = vs[1]
        else:
            a = np.array((1.0, 0.0, 0.0))
        near_ship = kill.victim if kill.from_victim else kill.killer
        kill.view = _shoulder(a, _side(a, side_prev), span if src is not None else 1000.0,
                              _radius(near_ship))
    if tau < kill.death:
        vr = _radius(kill.victim)
        vp = vs[0] if vs is not None else kill.pos
        things = [(vp, vr * 1.3)]
        near = []
        if ks is not None:
            kr = _radius(kill.killer)
            things.append((ks[0], kr * 1.3))
        if ks is not None and not kill.from_victim:
            near.append((ks[0], kr))
            key = ("ship", kill.killer.id, int(kill.killer.seg[min(k, len(kill.killer.seg) - 1)]))
            anchor_p = ks[0]
        else:
            near.append((vp, vr))
            key = (("ship", kill.victim.id, int(kill.victim.seg[min(k, len(kill.victim.seg) - 1)]))
                   if kill.victim is not None else ("kill", kill.death, float(kill.pos[0])))
            anchor_p = vp
        rp = kill.path.get(k)
        if rp is not None:
            things.append((rp, 10.0))
        return KILL, things, near, key, anchor_p, vp, (ks[0] if ks is not None else None)
    centre = kill.pos + kill.vel * (tau - kill.death) * TICK_S
    things = [(centre, kill.size * BLAST_FIT)]
    return KILL, things, [], ("kill", kill.death, float(kill.pos[0])), centre, centre, None


def _kill_things(kill: Kill, tau: float) -> list[tuple[np.ndarray, float]]:
    """What of a kill must be in the picture at tau: before the death the
    killer, the victim and the round; after it the explosion."""
    if tau >= kill.death:
        return [(kill.pos + kill.vel * (tau - kill.death) * TICK_S, kill.size * BLAST_FIT)]
    out = []
    for t in (kill.victim, kill.killer):
        s = sample_track(t, tau) if t is not None else None
        if s is not None:
            out.append((s[0], _radius(t) * 1.3))
    rp = kill.path.get(int(tau))
    if rp is not None:
        out.append((rp, 10.0))
    return out


def _anchors(target: np.ndarray, keys: list, fps: int) -> np.ndarray:
    """The target, except that a change of target is eased over: an offset
    that starts as the jump and springs back to nothing (critically damped,
    so the glide starts and ends at rest; slower for longer jumps, so it
    stays near CAM_SPEED)."""
    out = target.copy()
    off = np.zeros(3)
    vel = np.zeros(3)
    w = 1.0 / ANCHOR_S
    dt = 1.0 / fps
    for i in range(1, len(target)):
        if keys[i] != keys[i - 1]:
            # carry on at the camera's own speed: the offset takes up the
            # difference in position and in velocity between the two ships
            v_was = (out[i - 1] - out[i - 2]) / dt if i >= 2 else np.zeros(3)
            v_new = (target[i + 1] - target[i]) / dt if i + 1 < len(target) else np.zeros(3)
            vel = v_was - v_new
            off = out[i - 1] - target[i] + v_new * dt   # (+ vel * dt below: v_was * dt on)
            n = float(np.linalg.norm(off))
            # peak speed of a critically damped glide is n * w / e: near CAM_SPEED,
            # but a long way (a kill across the battle) is flown faster, so the
            # camera is there within GLIDE_MAX_S (a fly-over, still no cut)
            w = max(min(1.0 / ANCHOR_S, math.e * CAM_SPEED / max(n, 1.0)), 4.7 / GLIDE_MAX_S)
        if off.any() or vel.any():
            acc = -w * w * off - 2.0 * w * vel
            vel = vel + acc * dt
            off = off + vel * dt
            if float(np.linalg.norm(off)) < 0.05 and float(np.linalg.norm(vel)) < 0.05:
                off, vel = np.zeros(3), np.zeros(3)
        out[i] = target[i] + off
    return out


def _radius(t: Track | None) -> float:
    if t is None:
        return 15.0
    from .view import MODELS
    m = MODELS.get(t.model)
    return float(m["radius"]) if m else 15.0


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


def _zero_phase_polar(a: np.ndarray, alpha: float) -> None:
    """_zero_phase on offsets from the anchor, smoothing their direction and
    length apart: when the framing flips to the other side of the ship (two
    ships passing), the camera swings round it at its distance rather than
    cutting through it."""
    n = np.linalg.norm(a, axis=1)
    u = a / np.maximum(n, 1e-6)[:, None]
    _zero_phase(u, alpha)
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
    vec3 lit = base * (0.10 + 0.95 * lam) + vec3(sp) + vec3(0.10, 0.14, 0.22) * rim;
    if (v_mat.y > 0.0) lit = mix(lit, base * 1.15, v_mat.y);
    if (ishot) lit += vec3(1.0, 0.45, 0.1) * (0.35 + 0.25 * flick);
    color = vec4(lit, 1.0);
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
in vec3 i_hit;               // shield flare: the impact's direction from the ship (world)
out vec2 v_uv;
flat out vec4 v_col;
flat out vec3 v_kind;
flat out vec3 v_hit;
void main() {
    vec3 c = view * i_pos;
    float size = max(i_size, 2.5 * px * max(-c.z, 0.0));
    v_hit = view * i_hit;
    if (int(i_kind.x + 0.5) == 3)          // the bubble's near side, in front of the hull
        c.z += min(i_size, max(-c.z - 1.0, 0.0));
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
flat in vec3 v_hit;
out vec4 color;
// distance from the centre of the hexagonal cell p is in: 0 there, 0.5 on an edge
float hex_cell(vec2 p) {
    const vec2 s = vec2(1.0, 1.7320508);
    vec4 hc = floor(vec4(p, p - vec2(0.5, 1.0)) / s.xyxy) + 0.5;
    vec4 h = vec4(p - hc.xy * s, p - (hc.zw + 0.5) * s);
    vec2 g = abs(dot(h.xy, h.xy) < dot(h.zw, h.zw) ? h.xy : h.zw);
    return max(dot(g, s * 0.5), g.x);
}
// a shield flare on one side of the bubble (normal n): hex cells lit around
// the impact h, a ripple running out across the bubble, a hot spot at h
float flare(vec3 n, vec3 h, vec3 t1, vec3 t2, float t) {
    float d = acos(clamp(dot(n, h), -1.0, 1.0));             // radians from the impact
    vec2 q = vec2(dot(n, t1), dot(n, t2)) / (1.0 + dot(n, h)) * 5.0;   // (stereographic)
    float edge = smoothstep(0.36, 0.48, hex_cell(q));
    float fade = 1.0 - t;
    float wave = exp(-pow((d - 0.2 - t * 1.6) / 0.22, 2.0)) * fade * fade;
    float spot = exp(-d * d * 9.0) * pow(fade, 1.5);
    float near = exp(-d * d * 2.5) * fade;
    float lit = (spot * 1.2 + wave * 0.8 + near * 0.35) * (0.08 + edge);
    return lit * exp(-d * d * 0.5) + spot * 0.5;      // (fading out round the bubble)
}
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
float fbm(vec3 p) {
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
    } else if (kind == 3) {                // shield flare across the bubble
        vec3 h = normalize(v_hit);
        vec3 t1 = normalize(abs(h.z) < 0.9 ? cross(h, vec3(0, 0, 1)) : cross(h, vec3(1, 0, 0)));
        vec3 t2 = cross(h, t1);
        float z = sqrt(max(1.0 - r * r, 0.0));
        float lit = flare(vec3(v_uv, z), h, t1, t2, t)
                  + 0.25 * flare(vec3(v_uv, -z), h, t1, t2, t);  // the far side, through it
        float rim = pow(1.0 - z, 4.0) * 0.25 * (1.0 - t) * (1.0 - t);
        float hot = exp(-pow(acos(clamp(dot(vec3(v_uv, z), h), -1.0, 1.0)), 2.0) * 9.0)
                  * pow(1.0 - t, 2.0);
        outc = rgb * (lit + rim) * k + vec3(0.75, 0.9, 1.0) * hot * 0.7 * k;
        outc *= smoothstep(1.0, 0.96, r);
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
    color = vec4(texture(tex, v_uv).rgb * texture(alpha, v_uv).r * 0.8, 1.0);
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
        self.p_sphere = ctx.program(vertex_shader=_SPHERE_VS, fragment_shader=_SPHERE_FS)
        self.p_glow = ctx.program(vertex_shader=_GLOW_VS, fragment_shader=_GLOW_FS)
        self.p_bolt = ctx.program(vertex_shader=_BOLT_VS, fragment_shader=_BOLT_FS)
        self.p_stars = ctx.program(vertex_shader=_STARS_VS, fragment_shader=_STARS_FS)
        self.p_flat = ctx.program(vertex_shader=_FLAT_VS, fragment_shader=_FLAT_FS)
        self.proj = perspective(FOV_Y, self.W / self.H, NEAR, FAR)
        self.proj_far = perspective(FOV_Y, self.W / self.H, FAR_NEAR, FAR_FAR)
        self.px = 2 * math.tan(math.radians(FOV_Y) / 2) / self.H
        self.meshes: dict[object, tuple] = {}
        self.quad = ctx.buffer(np.array([-1, -1, 1, -1, -1, 1, 1, 1], "f4").tobytes())
        self.strip = ctx.buffer(np.array([0, -1, 1, -1, 0, 1, 1, 1], "f4").tobytes())
        self._spheres: dict[str, object] = {}
        self._sphere_vao = self._sphere_mesh()
        self._stars = self._starfield(int(rec.header.get("id", "0")[:8] or "0", 16))
        self.flick = 0.0
        hdr_bodies = rec.header.get("bodies", [])
        star = next((b for b in hdr_bodies if b["kind"] == BodyKind.STAR), None)
        self.sun = _norm(np.array(star["pos"], float)) if star else _norm(np.array((-0.4, 0.6, 0.5)))
        self.bodies = hdr_bodies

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
        ctx.clear(0.0, 0.0, 0.012, 1.0)
        # scenery: suns, planets, nebulae, the starfield
        ctx.enable(self.mgl.DEPTH_TEST | self.mgl.BLEND)
        ctx.blend_func = self.mgl.ONE, self.mgl.ONE
        self.fbo.depth_mask = False
        vt = np.ascontiguousarray(view.T, "f4").tobytes()
        for p in (self.p_stars, self.p_flat, self.p_sphere, self.p_glow, self.p_bolt, self.p_mesh):
            p["view"].write(vt)
        self.p_stars["proj"].write(_f4(self.proj_far))
        ctx.enable(self.mgl.PROGRAM_POINT_SIZE)
        ctx.disable(self.mgl.DEPTH_TEST)          # (at the far plane: depth can't tell them apart)
        self._stars.render(self.mgl.POINTS)
        ctx.enable(self.mgl.DEPTH_TEST)
        glows = []
        self.p_flat["proj"].write(_f4(self.proj_far))
        for b in self.bodies:
            if b["kind"] == BodyKind.NEBULA:
                look = D.nebula(b["seed"])
                self._flat(look, np.array(b["pos"], float) - eye, b["radius"])
        ctx.disable(self.mgl.BLEND)
        self.fbo.depth_mask = True
        self.p_sphere["proj"].write(_f4(self.proj_far))
        stations = []
        for b in self.bodies:
            off = np.array(b["pos"], float) - eye
            kind = b["kind"]
            if kind == BodyKind.STATION:
                stations.append((off, b["radius"]))
            elif kind in (BodyKind.PLANET, BodyKind.STAR):
                if float(np.linalg.norm(off)) < b["radius"] * 1.001:
                    continue                      # (the camera is inside it)
                look = D.star(b["seed"]) if kind == BodyKind.STAR else D.planet(b["seed"], b["look"])
                self._sphere_tex(look).use(0)
                p = self.p_sphere
                p["tex"].value = 0
                p["offs"].write(np.asarray(off, "f4").tobytes())
                p["radius"].value = float(b["radius"])
                p["light"].write(np.asarray(_norm(self.sun * 1e9 - np.array(b["pos"], float)),
                                            "f4").tobytes())
                p["self_lit"].value = 1 if kind == BodyKind.STAR else 0
                atmo = look.atmosphere
                p["atmo"].write(np.asarray(np.array(atmo or (0, 0, 0)) / 255.0, "f4").tobytes())
                p["has_atmo"].value = 1.0 if atmo else 0.0
                self._sphere_vao.render()
                if kind == BodyKind.STAR:
                    glows.append((off, b["radius"] * 2.6, (1.0, 0.85, 0.6), 0.9, 0, 0, 0))
        if glows:
            ctx.enable(self.mgl.BLEND)
            self.fbo.depth_mask = False
            self._glows(glows, self.proj_far)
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
        nxt = self.rec.bolts[k + 1] if k + 1 < self.rec.n else np.zeros((0, 12))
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
            col = np.array(FX.LASER_RGB.get(team, FX.LASER_RGB[0])) / 255.0
            width = FX.BOLT_STYLES.get(style, FX.BOLT_STYLES[0])[0] * 0.9
            bolts.append((tail - eye, head - eye, width, col))
        # rockets: motor glow and a trail of fading puffs
        hist = range(max(0, k - 8), k + 1)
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
                        age = (k - kk + frac) / 8.0
                        glows.append((prow[2:5] - eye, 3.0 + 5.0 * age,
                                      col * (1 - age) + np.array((0.25, 0.25, 0.28)) * age,
                                      0.45 * (1 - age), 0, 0, 0))
                        break
        # explosions and shield flares
        eff = self.rec.effects
        if len(eff):
            for row in eff:
                kind = int(row[9])
                life = FX.frames_for(kind) * 1.4
                age = tau - row[0]
                seed = float(int(row[1]) % 97)
                if row[11] and 0 <= age < FLARE_TICKS:            # against a shield
                    glows.append(self._shield_flare(row, eye, tau, seed))
                if not 0 <= age < life:
                    continue
                t01 = age / life
                pos = row[3:6] + row[6:9] * age * TICK_S - eye
                size = float(row[10]) * (1.6 if kind == FX.DEATH else 1.2)
                glows.append((pos, size, (1.0, 0.6, 0.2), 1.0, 2, t01, seed))
                if kind == FX.DEATH:
                    glows.append((pos, size * (0.6 + 2.2 * t01), (1.0, 0.75, 0.45),
                                  0.8 * (1 - t01), 1, t01, seed))
                    glows.append((pos, size * 3.0, (1.0, 0.55, 0.25), 0.6 * (1 - t01) ** 2,
                                  0, t01, seed))
        ctx.enable(self.mgl.BLEND)
        ctx.blend_func = self.mgl.ONE, self.mgl.ONE
        self.fbo.depth_mask = False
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

    def _shield_flare(self, row, eye: np.ndarray, tau: float, seed: float) -> tuple:
        """A flare across the struck ship's shield bubble: hex cells lit
        around the impact and a ripple running out over it (glow kind 3). It
        rides with the ship, lit where the round struck."""
        age = tau - row[0]
        t01 = min(1.0, age / FLARE_TICKS)
        hit = row[3:6]
        tr = self.rec.tracks.get(int(row[2]))
        s = sample_track(tr, tau) if tr is not None else None
        then = sample_track(tr, float(row[0])) if tr is not None else None
        if s is None or then is None:         # the ship is gone: flare where it was struck
            return (hit - eye, 30.0, np.array(SHIELD_RGB) / 255.0,
                    1.0, 3, t01, seed, tuple(_norm(eye - hit)))
        centre = s[0]
        rel = hit - then[0]                   # where on the bubble, as the ship was then
        dist = float(np.linalg.norm(rel))
        radius = _radius(tr) * SHIELD_BUBBLE  # (the struck point only gives the side)
        hdir = rel / dist if dist > 1e-3 else s[1]
        return (centre - eye, radius, np.array(SHIELD_RGB) / 255.0,
                1.3, 3, t01, seed, tuple(hdir))

    def _draw_mesh(self, vao, off, rot, scale, accent, dead, hot) -> None:
        p = self.p_mesh
        p["rot"].write(np.ascontiguousarray(rot.T, "f4").tobytes())
        p["offs"].write(np.asarray(off, "f4").tobytes())
        p["scale"].value = float(scale)
        p["accent"].write(np.asarray(accent, "f4").tobytes())
        p["dead"].value = int(dead)
        p["hot"].value = int(hot)
        vao.render()

    def _glows(self, glows, proj) -> None:
        data = np.array([[*g[0], g[1], *g[2], g[3], g[4], g[5], g[6],
                          *(g[7] if len(g) > 7 else (0.0, 0.0, 1.0))] for g in glows], "f4")
        inst = self.ctx.buffer(data.tobytes())
        p = self.p_glow
        p["proj"].write(_f4(proj))
        p["px"].value = self.px
        vao = self.ctx.vertex_array(p, [(self.quad, "2f", "in_corner"),
                                        (inst, "3f 1f 4f 3f 3f/i", "i_pos", "i_size", "i_col",
                                         "i_kind", "i_hit")])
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
            rgb = np.ascontiguousarray(np.clip(look.rgb, 0, 255).astype(np.uint8))
            a = np.ascontiguousarray((np.clip(look.alpha, 0, 1) * 255).astype(np.uint8))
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
