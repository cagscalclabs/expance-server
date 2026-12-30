"""Battle films: the recorder, the camera director, the film library and its
quota, the website's film routes, and (with OpenGL and ffmpeg here) a
whole film composed end to end."""
import asyncio
import gzip
import json
import math
import os
import shutil
import sys
import time

import numpy as np
import pytest

from expance_server import battlefilm as BF
from expance_server import battles as B
from expance_server import fx as FX
from expance_server import protocol as P
from expance_server import sim as S
from expance_server import vec as V
from expance_server import web as W
from expance_server.clock import ticks
from expance_server.galaxy import HOME, Galaxy

from tests.test_sim import ahead, clear_vex, pilot


def stage(seed=12, nvex=2, practice=False):    # seed: a fight the pilot wins, not one that loses both guns
    """A pilot near Waypoint (Earth behind) fighting `nvex` Vex with fire at will."""
    sim = S.Sim(Galaxy(11, "alpha"), seed=seed)
    clear_vex(sim)
    pid, s = pilot(sim)
    s.docked = None
    info = sim.galaxy.sector(*HOME)
    s.pos = V.add(info.bodies[4].pos, (40000.0, 25000.0, 3000.0))
    s.frame = V.Frame(V.norm(V.sub(info.bodies[3].pos, s.pos)))
    vs = []
    for k in range(nvex):
        v = sim.spawn_vex(s.sx, s.sy, ahead(s, 2500 + 800 * k, right=600 - 1500 * k, up=300 * k))
        v.hostile.add(pid)
        v.practice = practice
        vs.append(v)
    return sim, pid, s, vs


def fight(sim, pid, s, vs, rec, ticks=S.ticks(300), done=None):
    for i in range(ticks):
        if i % S.ticks(1) == 0:
            foes = [x for x in vs if x.id in sim.ships and not x.destroyed]
            if foes and s.target not in [f.id for f in foes]:
                sim.set_target(pid, foes[0].id, follow=True)
            if foes:
                sim.action(pid, P.Action.FIRE_AT_WILL)
        sim.step()
        sim.drain(pid)
        rec.observe(sim)
        if done is not None and (done or rec.offers):
            return i
    return ticks


@pytest.fixture(scope="module")
def recording(tmp_path_factory):
    d = tmp_path_factory.mktemp("rec")
    done = []
    sim, pid, s, vs = stage(seed=8)              # both Vex shot down, then quiet
    rec = B.Recorder(d, done.append, "alpha", clock=lambda: 1_800_000_000)
    fight(sim, pid, s, vs, rec, done=done)
    assert rec.offers and not done                 # offered, not filmed until asked for
    assert rec.keep(pid, sim.ticks).startswith("Filming")
    assert len(done) == 1
    return done[0]


def read(path):
    with gzip.open(path, "rt") as f:
        lines = [json.loads(x) for x in f]
    return lines[0], lines[1:-1], lines[-1]


# ------------------------------------------------------------------ recorder
def test_a_fight_is_recorded_and_closed_when_quiet(recording):
    head, frames, tail = read(recording)
    assert recording.name.endswith(".rec.gz") and B.FILM_ID.match(head["id"])
    assert head["format"] == B.FORMAT and head["world"] == "alpha" and head["near"] == "Waypoint"
    kinds = {b["kind"] for b in head["bodies"]}
    assert {P.BodyKind.STAR, P.BodyKind.PLANET, P.BodyKind.STATION} <= kinds   # sun, Earth, Waypoint
    assert tail["pilots"] == ["A"] and tail["vex"] == 2 and tail["hits"] > 0
    assert tail["kills"] >= 1 and list(tail["players"].values()) == ["A"]
    # every tick from the first shot to BATTLE_QUIET past the last
    ticks = [f["t"] for f in frames]
    assert ticks == list(range(ticks[0], ticks[0] + len(ticks)))
    assert ticks[-1] - tail["last"] == B.BATTLE_QUIET - 1
    assert tail["end"] == tail["last"] + B.BATTLE_TAIL
    row = frames[0]["s"][0]
    assert len(row) == 19 and row[1] in (1, 2, 3)      # stock model numbers only
    assert any(f["b"] for f in frames) and any(f["e"] for f in frames)
    assert all(len(b) == 13 for f in frames for b in f["b"])
    assert all(len(r) == 11 for f in frames for r in f["r"])
    assert any(b[12] for f in frames for b in f["b"])          # what each bolt was fired at
    assert all(len(e) == 13 for f in frames for e in f["e"])
    deaths = [e for f in frames for e in f["e"] if e[8] == FX.DEATH]
    assert deaths and all(e[11] and e[12] == 1 for e in deaths)   # who died; pilot 1 killed them


def test_a_battle_is_filmed_only_if_a_pilot_asks_in_time(tmp_path):
    done = []
    sim, pid, s, vs = stage()
    rec = B.Recorder(tmp_path, done.append)
    assert rec.keep(pid, sim.ticks).startswith("No battle")
    fight(sim, pid, s, vs, rec, done=done)
    assert rec.take_notices() == [(pid, B.OFFER_TEXT)] and rec.take_notices() == []
    o = rec.offers[0]
    assert o.path.name == f"{o.id}.held.gz" and o.path.exists() and not done
    assert rec.keep(pid + 999, sim.ticks).startswith("No battle")   # not in it
    # nobody asks: once the offer runs out the recording is gone
    for _ in range(B.OFFER_TICKS + 1):
        sim.step()
        rec.observe(sim)
    assert not rec.offers and not o.path.exists() and not done
    assert rec.keep(pid, sim.ticks).startswith("No battle")
    assert not list(tmp_path.glob("*.gz"))
    # asked for in time: queued once, a second ask is told so
    sim, pid, s, vs = stage()
    rec = B.Recorder(tmp_path, done.append)
    fight(sim, pid, s, vs, rec, done=[])
    for _ in range(B.OFFER_TICKS - 10):
        sim.step()
        rec.observe(sim)
    assert rec.keep(pid, sim.ticks).startswith("Filming")
    assert done == [tmp_path / f"{rec.offers[0].id}.rec.gz"] and done[0].exists()
    assert "already" in rec.keep(pid, sim.ticks)
    for _ in range(20):
        sim.step()
        rec.observe(sim)
    assert not rec.offers and done[0].exists()              # kept: the FilmMaker has it
    # a server stopping drops the offers nobody took up
    sim, pid, s, vs = stage()
    rec = B.Recorder(tmp_path / "x", done.append)
    fight(sim, pid, s, vs, rec, done=[])
    held = rec.offers[0].path
    rec.close()
    assert not held.exists()


def test_one_battle_however_far_the_shooters_are(tmp_path):
    """Action involving a ship already in a battle is part of it, however
    far off (a reinforcement opening fire from 30 km); two battles that
    come to share a ship become one."""
    done = []
    sim, pid, s, vs = stage(nvex=1)
    far = sim.spawn_vex(s.sx, s.sy, ahead(s, -30000, right=8000))
    far.hostile.add(pid)
    rec = B.Recorder(tmp_path, done.append)
    sim._fire_laser(s)                                 # the fight here begins
    rec.observe(sim)
    sim.step()
    rec.observe(sim)
    assert len(rec.battles) == 1
    b = rec.battles[0]
    # the far Vex shoots at the pilot: the same battle, not a new one
    rec._action(sim, far.sx, far.sy, far.pos, (far.id, pid), shot=True)
    assert len(rec.battles) == 1 and far.id in b.participants
    # a separate fight 30 km off that then draws in a ship of this one
    pid2, s2 = pilot(sim, name="B")
    s2.docked, s2.sx, s2.sy, s2.pos = None, s.sx, s.sy, ahead(s, 30000)
    other = sim.spawn_vex(s.sx, s.sy, ahead(s, 31000))
    rec._action(sim, other.sx, other.sy, other.pos, (other.id, pid2), shot=True)
    assert len(rec.battles) == 2
    second = rec.battles[1]
    second.participants.add(pid)                       # the pilot of the first joins in
    rec._merge()
    assert rec.battles == [b] and other.id in b.participants
    assert not second.path.exists()                    # its file is dropped, the battle goes on
    rec.close()


def test_a_standoff_keeps_the_battle_on(tmp_path):
    """Nobody firing for a while (circling, lining up, missing) while a Vex
    is still hostile and in sensor range: the battle goes on, until its film
    is full; once the Vex is gone, BATTLE_QUIET ends it as usual."""
    sim, pid, s, vs = stage(nvex=1)
    v = vs[0]
    rec = B.Recorder(tmp_path, lambda p: None)
    sim._fire_laser(s)
    sim._step_vex = lambda _v: None                    # it holds its fire (and its place)
    v.pos = V.add(s.pos, (60_000.0, 0.0, 0.0))         # (well past any gun's reach)
    for _ in range(ticks(70)):
        sim.step()
        rec.observe(sim)
    (b,) = rec.battles                                 # still on: a standoff
    b.start -= B.BATTLE_MAX_TICKS
    b.last, b.hits = b.start + ticks(20), 1
    sim.step()
    rec.observe(sim)
    assert not rec.battles                             # the film full: it closes, and says so
    assert rec.take_notices() == [(pid, B.OFFER_ON_TEXT)]
    # a Vex gone: the usual 10 s
    sim, pid, s, vs = stage(nvex=1)
    rec = B.Recorder(tmp_path, lambda p: None)
    sim._fire_laser(s)
    sim._step_vex = lambda _v: None
    sim.step()
    rec.observe(sim)
    del sim.ships[vs[0].id]
    for _ in range(B.BATTLE_QUIET + 2):
        sim.step()
        rec.observe(sim)
    assert not rec.battles


def test_practice_and_slight_scraps_are_not_filmed(tmp_path):
    done = []
    sim, pid, s, vs = stage(practice=True)
    rec = B.Recorder(tmp_path, done.append)
    fight(sim, pid, s, vs, rec, ticks=400)
    assert not rec.battles and not done
    # one shot into empty space: no hit, nothing kept
    sim, pid, s, vs = stage(nvex=0)
    rec = B.Recorder(tmp_path, done.append)
    sim._fire_laser(s)
    for _ in range(B.BATTLE_QUIET + 5):
        sim.step()
        rec.observe(sim)
    assert not done and not list(tmp_path.iterdir())


def test_recording_failure_does_not_stop_the_game(tmp_path, monkeypatch):
    sim, pid, s, vs = stage()
    rec = B.Recorder(tmp_path, lambda p: None)

    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(B.gzip, "open", full)
    fight(sim, pid, s, vs, rec, ticks=50)
    assert rec.failed and not rec.battles


# ------------------------------------------------------------------ director
def _seen(eye, look, p, share=1.0):
    f, r, u = BF.camera_basis(eye, look, None)
    d = p - eye
    z = float(np.dot(d, f))
    return z > 0 and abs(np.dot(d, u)) <= z * BF.TAN_HALF_Y * share \
        and abs(np.dot(d, r)) <= z * BF.TAN_HALF_X * share


def test_camera_moves_and_never_jumps(recording):
    rec = BF.load(str(recording))
    fps = 30
    eye, look, shots = BF.plan(rec, fps)
    assert len(eye) == int((rec.n - 1) * BF.TICK_S * fps) + 1 and np.isfinite(eye).all() and np.isfinite(look).all()
    assert rec.names[BF.pick_hero(rec).id] == "A"
    step = np.linalg.norm(np.diff(eye, axis=0), axis=1)
    top = max(float(np.linalg.norm(BF._velocity(t, k))) for t in rec.tracks.values()
              for k in range(rec.n))
    # never faster than the ship it rides with plus its own moves (no jump)
    assert step.max() <= (top + 2 * BF.CAM_SPEED) / fps
    # and its speed changes smoothly (no snap from one framing to the next)
    assert np.abs(np.diff(step)).max() < 8.0


def test_the_pilot_is_close_and_the_engaged_hostile_beyond(recording):
    """Through the fight: the pilot in the action always in the picture and
    near the camera; the hostile it is engaged with in the picture too,
    out beyond it."""
    rec = BF.load(str(recording))
    eye, look, shots = BF.plan(rec, 30)
    per_frame = 1.0 / (BF.TICK_S * 30)              # ticks a frame
    n = close = foe_n = foe_in = beyond = 0
    for i in range(0, len(eye), 3):
        tau = i * per_frame
        pair = shots[i]
        assert pair is not None
        ps = BF.sample_track(rec.tracks[pair[0]], tau)
        if ps is None:
            continue
        n += 1
        assert _seen(eye[i], look[i], ps[0]), i
        dp = float(np.linalg.norm(ps[0] - eye[i]))
        close += dp < 250.0
        fs = BF.sample_track(rec.tracks[pair[1]], tau) if pair[1] else None
        if fs is not None:
            foe_n += 1
            foe_in += _seen(eye[i], look[i], fs[0])
            beyond += float(np.linalg.norm(fs[0] - eye[i])) > dp
    assert n and close >= 0.9 * n, (close, n)
    assert foe_n and foe_in >= 0.85 * foe_n, (foe_in, foe_n)
    assert beyond >= 0.9 * foe_n, (beyond, foe_n)


def test_every_kill_by_the_pilot_is_in_the_picture(recording):
    """The pilot's kills happen in view: the victim (the engaged hostile)
    as the round lands, and the explosion."""
    rec = BF.load(str(recording))
    eye, look, shots = BF.plan(rec, 30)
    kills = [k for k in BF.find_kills(rec) if k.killer is not None and k.killer.team == 0]
    assert kills
    per_tick = BF.TICK_S * 30                       # frames a tick
    for k in kills:
        i = min(len(eye) - 1, round(k.death * per_tick))
        assert shots[i] == (k.killer.id, k.victim.id)
        b = i - round(per_tick)                     # a tick before
        before = BF.sample_track(k.victim, b / per_tick)[0]
        assert _seen(eye[b], look[b], before)
        assert all(_seen(eye[j], look[j], k.pos + k.vel * (j / per_tick - k.death) * BF.TICK_S)
                   for j in range(i, min(len(eye), i + 30)))


def _bolt(bid, owner, frm, to, target=None):
    d = np.subtract(to, frm)
    d = (d / np.linalg.norm(d)).tolist()
    row = [bid, owner, *frm, *d, 2000, 40, 0, 0]
    return row if target is None else row + [target]


def _three_ships(n=150, fire=(), fmt=3):
    """Pilot 1 at the origin, Vex 10 ahead of it and Vex 11 off to the side;
    `fire`: (tick, owner, target, recorded) bolts."""
    pos = {1: (0.0, 0.0, 0.0), 10: (1500.0, 0.0, 0.0), 11: (0.0, 1500.0, 0.0)}
    rows = []
    for k in range(n):
        s = [[1, 1, 0, *pos[1], 1, 0, 0, 0, 0, 1, 1, 1, 0, 0, 1, 0, 0],
             [10, 3, 1, *pos[10], -1, 0, 0, 0, 0, 1, 1, 1, 0, 0, 1, 0, 0],
             [11, 3, 1, *pos[11], 0, -1, 0, 0, 0, 1, 1, 1, 0, 0, 1, 0, 0]]
        b = [_bolt(1000 + k * 10 + j, o, pos[o], pos[t], t if rec_t else None)
             for j, (tk, o, t, rec_t) in enumerate(fire) if tk == k]
        rows.append({"t": 1000 + k, "s": s, "b": b, "r": [], "e": [], "c": [0, 0, 0]})
    return BF.load(_write_rec(rows, fmt=fmt))


def test_the_engaged_hostile_is_the_one_fired_at():
    rec = _three_ships(fire=[(t, 1, 11, True) for t in range(40, 100, 5)])
    sched = BF.schedule(rec)
    assert sched[60] == (1, 11)
    assert sched[40 - BF.ENGAGE_LEAD + 1] == (1, 11)        # taken up before the first shot
    eye, look, shots = BF.plan(rec, 30)
    i = 70 * 3
    p, q = rec.tracks[1].pos[70], rec.tracks[11].pos[70]
    assert _seen(eye[i], look[i], p) and _seen(eye[i], look[i], q, 0.5)
    assert float(np.linalg.norm(eye[i] - p)) < 250.0
    # looking past the pilot at Vex 11 (not at Vex 10, ahead of its nose)
    f, _, _ = BF.camera_basis(eye[i], look[i], None)
    assert np.dot(f, BF._norm(q - p)) > 0.8


def test_a_hostile_opening_fire_is_engaged_and_rounds_need_no_target():
    rec = _three_ships(fire=[(t, 10, 1, False) for t in range(30, 70, 5)], fmt=2)
    assert BF.schedule(rec)[50] == (1, 10)


def test_switching_hostile_swings_round_the_pilot():
    fire = [(t, 1, 10, True) for t in range(10, 50, 5)] + \
           [(t, 1, 11, True) for t in range(100, 140, 5)]
    rec = _three_ships(n=150, fire=fire)
    sched = BF.schedule(rec)
    assert sched[30] == (1, 10) and sched[120] == (1, 11)
    eye, look, shots = BF.plan(rec, 30)
    p = rec.tracks[1].pos[0]
    dist = np.linalg.norm(eye - p, axis=1)
    step = np.linalg.norm(np.diff(eye, axis=0), axis=1)
    assert dist.max() < 300.0                       # round the pilot, not through the battle
    assert step.max() < BF.CAM_SPEED / 30 + 1e-6 and np.abs(np.diff(step)).max() < 3.0


def test_the_camera_flies_to_another_pilot_in_time():
    """The action moves to a pilot 15 km off: the camera flies there (no
    cut) and is behind it before its killing shot."""
    rec = _two_fights()
    sched = BF.schedule(rec)
    assert sched[15] == (1, 10) and sched[60] == (2, 20)
    eye, look, shots = BF.plan(rec, 30)
    step = np.linalg.norm(np.diff(eye, axis=0), axis=1)
    assert np.abs(np.diff(step)).max() < 25.0                  # a glide, however fast
    k = next(x for x in BF.find_kills(rec) if x.victim.id == 20)
    assert k.killer.id == 2 and k.fire == 86
    i = k.fire * 3
    p = BF.sample_track(k.killer, k.fire)[0]
    assert _seen(eye[i], look[i], p) and float(np.linalg.norm(p - eye[i])) < 300.0
    assert _seen(eye[i], look[i], BF.sample_track(k.victim, k.fire)[0])


def _two_fights():
    """A synthetic recording (format 2): pilot 1 fights Vex 10 at the
    origin until tick 20; 15 km off, pilot 2 opens fire on Vex 20 at tick
    60 and kills it with a bolt at tick 90."""
    n = 150
    rows = []
    for k in range(n):
        s = []
        x = 50.0 * k * 0.1
        s.append([1, 1, 0, x, 0.0, 0.0, 1, 0, 0, 0, 0, 1, 1, 1, 0, 0, 1, 0, 0])
        s.append([10, 3, 1, x + 900, 100.0, 0.0, -1, 0, 0, 0, 0, 1, 1, 1, 0, 0, 1, 0, 0])
        s.append([2, 2, 0, 15000.0, 0.0, 0.0, 0, 1, 0, 0, 0, 1, 1, 1, 0, 0, 1, 0, 0])
        s.append([20, 3, 1, 15000.0, 800.0, 0.0, 0, -1, 0, 0, 0, 1, int(k < 90), 1, 0, 0, 1, 0, 0])
        b = []
        if k < 20 and k % 5 == 0:
            b.append(_bolt(100 + k, 1, (x, 0.0, 0.0), (x + 900, 100.0, 0.0)))
        if 60 <= k < 86 and k % 4 == 0:
            b.append(_bolt(300 + k, 2, (15000.0, 0.0, 0.0), (15000.0, 800.0, 0.0)))
        if 86 <= k < 90:                                  # the killing bolt, 200 m a tick
            b.append([500, 2, 15000.0, 0.0 + 200 * (k - 86) + 100, 0.0, 0, 1, 0, 2000, 40, 0, 0])
        e = []
        if k == 90:
            e.append([600, 0, 15000.0, 800.0, 0.0, 0, 0, 0, 3, 30.0, 0, 20, 2])
        rows.append({"t": 1000 + k, "s": s, "b": b, "r": [], "e": e, "c": [0, 0, 0]})
    path = _write_rec(rows)
    return BF.load(path)


def _write_rec(rows, fmt=2):
    import tempfile
    path = os.path.join(tempfile.mkdtemp(), "x.rec.gz")
    with gzip.open(path, "wt") as f:
        f.write(json.dumps({"format": fmt, "id": "0" * 16, "bodies": [], "sector": [1, 1],
                            "near": ""}) + "\n")
        for r in rows:
            f.write(json.dumps(r) + "\n")
        f.write(json.dumps({"end": rows[-1]["t"], "last": rows[-1]["t"], "pilots": ["A", "B"],
                            "players": {"1": "A", "2": "B"}}) + "\n")
    return path


def test_format_1_recordings_still_load():
    rows = [{"t": 5 + k, "s": [[1, 1, 0, k, 0, 0, 1, 0, 0, 0, 0, 1, 1, 1, 0, 0, 1, 0, 0],
                               [9, 3, 1, 300.0, 0, 0, -1, 0, 0, 0, 0, 1, int(k < 8), 1, 0, 0, 1, 0, 0]],
             "b": [], "r": [], "c": [0, 0, 0],
             "e": [[7, 0, 300.0, 0, 0, 0, 0, 0, 3, 20.0, 0]] if k == 8 else []}
            for k in range(20)]
    rec = BF.load(_write_rec(rows, fmt=1))
    assert rec.effects.shape == (1, BF.EFF_COLS)
    (k,) = BF.find_kills(rec)
    assert k.victim.id == 9 and k.killer is None          # (format 1: the ship at the blast)
    eye, look, shots = BF.plan(rec, 30)
    assert np.isfinite(eye).all() and shots[0] == (1, 9)


def test_titles():
    rec = BF.Recording({"sector": [3, 4], "near": "Planet 2"},
                       {"pilots": ["Ace", "Bee"], "vex": 3, "kills": 2}, np.zeros(2), {}, [], [],
                       np.zeros((0, 12)), {}, np.zeros((2, 3)))
    assert BF.film_titles(rec) == ("Sector 3,4, near Planet 2", "Ace, Bee vs 3 Vex  //  2 destroyed")


# ------------------------------------------------------------------- library
def fake_film(lib, fid, size, t):
    (lib.root / f"{fid}.mp4").write_bytes(b"\0" * size)
    (lib.root / f"{fid}.jpg").write_bytes(b"\xff\xd8")
    (lib.root / f"{fid}.json").write_text(json.dumps({"id": fid, "time": t, "title": "x"}))
    for ext in ("mp4", "jpg", "json"):
        os.utime(lib.root / f"{fid}.{ext}", (t, t))


def test_library_rotates_the_oldest_films_out(tmp_path):
    lib = B.FilmLibrary(tmp_path, quota=3000)
    ids = [f"{i:016x}" for i in range(5)]
    for i, fid in enumerate(ids):
        fake_film(lib, fid, 1000, 1_800_000_000 + i)
    gone = lib.rotate()
    assert gone == ids[:3] and lib.size() <= 3000
    assert [f["id"] for f in lib.films()] == [ids[4], ids[3]]       # newest first
    assert lib.path(ids[4], "mp4") is not None and lib.path(ids[0], "mp4") is None
    (lib.root / "ABCDEF0123456789.mp4").write_bytes(b"x")
    for bad in ("../../etc/passwd", "ABCDEF0123456789", ids[4] + "0", "", "x" * 16, "rec"):
        assert lib.path(bad, "mp4") is None
    assert lib.path(ids[4], "json") is None


def test_library_tidies_half_written_films(tmp_path):
    lib = B.FilmLibrary(tmp_path)
    (tmp_path / "aaaaaaaaaaaaaaaa.mp4.part").write_bytes(b"x")
    (tmp_path / "bbbbbbbbbbbbbbbb.mp4").write_bytes(b"x")         # no record: never finished
    fake_film(lib, "cccccccccccccccc", 10, 1_800_000_000)
    lib.tidy()
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        ".nobackup", "cccccccccccccccc.jpg", "cccccccccccccccc.json", "cccccccccccccccc.mp4"]


# --------------------------------------------------------------------- maker
FAKE_COMPOSER = """
import json, sys
a = sys.argv[1:]
rec, video, poster = a[-3:]
if "fail" in rec:
    sys.exit(2)
open(video, "wb").write(b"video")
open(poster, "wb").write(b"poster")
print(json.dumps({"id": rec.split("/")[-1][:16], "time": 1800000000, "title": "t",
                  "seconds": 1.0, "bytes": 5}))
"""


def test_film_maker_runs_the_compositor_and_files_the_film(tmp_path):
    script = tmp_path / "fake.py"
    script.write_text(FAKE_COMPOSER)
    lib = B.FilmLibrary(tmp_path / "films")
    rec_dir = tmp_path / "rec"
    rec_dir.mkdir()
    good = rec_dir / "0123456789abcdef.rec.gz"
    bad = rec_dir / "fail456789abcdef.rec.gz"
    good.write_bytes(b"x")
    bad.write_bytes(b"x")
    (rec_dir / "ffffffffffffffff.rec.gz.part").write_bytes(b"x")    # cut off by a restart
    (rec_dir / "eeeeeeeeeeeeeeee.held.gz").write_bytes(b"x")       # offered, never asked for
    m = B.FilmMaker(lib, rec_dir, command=[sys.executable, str(script)])
    m.start()
    deadline = time.monotonic() + 20
    while (m.jobs.qsize() or good.exists() or bad.exists()) and time.monotonic() < deadline:
        time.sleep(0.05)
    m.close()
    assert [f["id"] for f in lib.films()] == ["0123456789abcdef"]
    assert (lib.root / "0123456789abcdef.mp4").read_bytes() == b"video"
    assert not list(rec_dir.iterdir())                       # recordings are consumed
    assert not [p for p in lib.root.iterdir() if p.name.endswith(".part")]


def test_films_wait_while_the_server_is_busy(tmp_path):
    busy = [True]
    lib = B.FilmLibrary(tmp_path / "films")
    m = B.FilmMaker(lib, tmp_path, busy=lambda: busy[0], command=["false"])
    m.thread.start()
    (tmp_path / "0123456789abcdef.rec.gz").write_bytes(b"x")
    m.submit(tmp_path / "0123456789abcdef.rec.gz")
    time.sleep(0.3)
    assert m.child is None and (tmp_path / "0123456789abcdef.rec.gz").exists()
    m.close()


# ----------------------------------------------------------------------- web
def film_site(tmp_path):
    lib = B.FilmLibrary(tmp_path)
    fid = "0123456789abcdef"
    fake_film(lib, fid, 1000, 1_800_000_000)
    rec = json.loads((tmp_path / f"{fid}.json").read_text())
    rec.update(pilots=["Ace"], subtitle="Ace vs 1 Vex", seconds=12.5, renderer="secret gpu")
    (tmp_path / f"{fid}.json").write_text(json.dumps(rec))
    return W.Site(W.SiteInfo(), films=lib), fid


def req(s, path, headers=None, method="GET"):
    return s.handle(W.Request(method, path, "", headers or {}, b"", "1.2.3.4"))


def test_film_list_and_files(tmp_path):
    s, fid = film_site(tmp_path)
    films = json.loads(req(s, "/battles.json").body)["films"]
    assert [f["id"] for f in films] == [fid] and films[0]["subtitle"] == "Ace vs 1 Vex"
    assert "renderer" not in films[0]                    # only the listed fields go out
    r = req(s, f"/battles/{fid}.mp4")
    assert r.status == 200 and r.ctype == "video/mp4" and r.length == 1000 and r.file
    assert ("Accept-Ranges", "bytes") in r.extra and "immutable" in r.cache
    r = req(s, f"/battles/{fid}.mp4", {"range": "bytes=100-199"})
    assert r.status == 206 and (r.start, r.length) == (100, 100)
    assert ("Content-Range", f"bytes 100-199/1000") in r.extra
    assert req(s, f"/battles/{fid}.mp4", {"range": "bytes=-10"}).start == 990
    assert req(s, f"/battles/{fid}.mp4", {"range": "bytes=5000-"}).status == 416
    assert req(s, f"/battles/{fid}.jpg").ctype == "image/jpeg"
    for bad in (f"/battles/{fid}.json", "/battles/../designs.json", f"/battles/{fid}",
                "/battles/0123456789abcdee.mp4", f"/battles/{fid}.mp4.jpg"):
        with pytest.raises(W.HttpError) as e:
            req(s, bad)
        assert e.value.status == 404, bad
    # a server without films lists none
    assert json.loads(req(W.Site(W.SiteInfo()), "/battles.json").body) == {"films": []}
    page = req(s, "/map").body.decode()
    assert 'id="reel"' in page and '<script src="/films.js"' in page
    assert "media-src 'self'" in req(s, "/map").encode().decode()


@pytest.mark.parametrize("value,expect", [
    ("bytes=0-0", (0, 0)), ("bytes=10-", (10, 999)), ("bytes=990-5000", (990, 999)),
    ("bytes=-2000", (0, 999)), ("bytes=-0", ()), ("bytes=1000-", ()), ("bytes=5-4", ()),
    ("bytes=0-1,5-6", None), ("items=0-1", None), ("bytes=a-b", None), ("", None),
    ("bytes=" + "9" * 20 + "-", None)])
def test_parse_range(value, expect):
    assert W.parse_range(value, 1000) == expect


def test_films_stream_over_http_with_ranges(tmp_path):
    s, fid = film_site(tmp_path)
    data = bytes(range(256)) * 400                       # 100 KiB, more than one chunk
    (tmp_path / f"{fid}.mp4").write_bytes(data)

    async def fetch(port, extra=b""):
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(f"GET /battles/{fid}.mp4 HTTP/1.1\r\nHost: x\r\n".encode() + extra + b"\r\n")
        await w.drain()
        out = await asyncio.wait_for(r.read(), 5)
        w.close()
        return out.split(b"\r\n\r\n", 1)

    async def main():
        srv = W.WebServer(s)
        port = await srv.start("127.0.0.1", 0)
        try:
            head, body = await fetch(port)
            assert head.startswith(b"HTTP/1.1 200") and body == data
            head, body = await fetch(port, b"Range: bytes=70000-70009\r\n")
            assert head.startswith(b"HTTP/1.1 206") and body == data[70000:70010]
            assert f"Content-Range: bytes 70000-70009/{len(data)}".encode() in head
        finally:
            await srv.stop()
    asyncio.run(main())


# --------------------------------------------------------------- end to end
def _gl_ok():
    if shutil.which("ffmpeg") is None:
        return False
    try:
        ctx, _, _ = BF.open_context("auto")
        ctx.release()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _gl_ok(), reason="needs OpenGL 3.3 (moderngl) and ffmpeg")
def test_a_whole_film(recording, tmp_path):
    video, poster = tmp_path / "f.mp4", tmp_path / "f.jpg"
    meta = BF.compose(str(recording), str(video), str(poster), size=(320, 180), fps=10)
    assert video.stat().st_size > 1000 and poster.read_bytes()[:2] == b"\xff\xd8"
    assert meta["id"] == recording.name[:16] and meta["pilots"] == ["A"]
    assert meta["title"] == "Sector 128,128, near Waypoint" and meta["kills"] >= 1
    rec = BF.load(str(recording))
    assert meta["seconds"] == pytest.approx(rec.n * BF.TICK_S, abs=0.2)
    probe = shutil.which("ffprobe")
    if probe:
        import subprocess
        out = subprocess.run([probe, "-v", "error", "-show_entries", "stream=codec_name,width",
                              "-of", "json", str(video)], capture_output=True, text=True).stdout
        st = json.loads(out)["streams"][0]
        assert st["codec_name"] == "h264" and st["width"] == 320


def test_a_shields_flare_lies_on_the_hull_where_it_was_struck():
    from expance_server import defaults as D
    from expance_server.view import MODELS
    seen = 0
    for number in MODELS:
        model = D.ship_model(number)
        if model is None:
            continue
        seen += 1
        tris, out = BF.skin(model)
        assert np.isfinite(out).all() and np.linalg.norm(out, axis=2).max() == pytest.approx(1.0)
        ways = {}                                          # one way out at each corner: no gaps
        for v, n in zip(tris.reshape(-1, 3), out.reshape(-1, 3)):
            assert np.allclose(ways.setdefault(tuple(np.round(v, 4)), n), n)
        lo, hi = tris.min(axis=(0, 1)) - 1e-6, tris.max(axis=(0, 1)) + 1e-6
        for way in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0.5, 0.5, -0.7), (0, 0, 0)):
            p = BF.struck(tris, np.array(way, float))
            assert (p >= lo).all() and (p <= hi).all()
    assert seen


def test_a_shot_meets_the_near_side_of_the_hull():
    box = np.array([[(1.0, -1, -1), (1.0, 3, -1), (1.0, -1, 3)], [(-1.0, -1, -1), (-1.0, 3, -1), (-1.0, -1, 3)]])
    assert np.allclose(BF.struck(box, np.array((2.0, 0, 0))), (1, 0, 0))
    assert np.allclose(BF.struck(box, np.array((-2.0, 0, 0))), (-1, 0, 0))


def test_a_bigger_blast_lights_more_of_the_hull():
    laser, torpedo = (BF.flare_reach(b, 12.0) for b in (9.0, 70.0))
    assert BF.FLARE_REACH[0] <= laser < torpedo <= BF.FLARE_REACH[1]
    assert BF.flare_reach(9.0, 500.0) == BF.FLARE_REACH[0]


def test_the_flare_is_drawn_and_stays_with_the_ship(recording):
    pytest.importorskip("moderngl")
    rec = BF.load(str(recording))
    tr = next(t for t in rec.tracks.values() if BF.sample_track(t, 12.0) is not None)
    at = BF.sample_track(tr, 10.0)[0]
    radius = BF._radius(tr)
    row = [10.0, 1.0, tr.id, *(at + (0.0, 0.0, radius)), 0, 0, 0, FX.SPARK, 9.0, 1, 0, 0]
    try:
        ctx, _, _ = BF.open_context("auto")
    except Exception as e:
        pytest.skip(f"no OpenGL: {e}")
    pos = BF.sample_track(tr, 12.0)[0]
    eye = pos + np.array((0.4, 0.3, 1.0)) * radius * 4
    pictures = []
    for effects in (np.zeros((0, BF.EFF_COLS)), np.array([row])):
        rec.effects = effects
        ren = BF.Renderer(ctx, (320, 180), rec)
        pictures.append(ren.render(12.0, eye, BF.camera_basis(eye, pos, None), 0).astype(int))
    more = pictures[1] - pictures[0]
    assert more[60:120, 110:210].max() > 60                # on the ship, in the middle
    assert more[..., 2].sum() > more[..., 0].sum()         # blue


def test_what_shines_is_recorded_with_its_light(recording):
    head, _, _ = read(recording)
    sun = next(b for b in head["bodies"] if b["kind"] == P.BodyKind.STAR)
    assert sun["lum"] == pytest.approx(3.828e26, rel=0.01)
    old = {k: v for k, v in sun.items() if k != "lum"}               # recorded before it was
    assert BF._body(old).lum == pytest.approx(sun["lum"], rel=0.5)


LS = 299_792_458.0
SHINING = [(P.BodyKind.STAR, "yellow", 499, 6.957e8, 3.828e26), (P.BodyKind.STAR, "yellow", 30, 6.957e8, 3.828e26),
           (P.BodyKind.STAR, "blue giant", 300, 2.2e9, 7e30), (P.BodyKind.BLACK_HOLE, "", 100, 18_000.0, 0.0)]


@pytest.mark.skipif(not _gl_ok(), reason="needs OpenGL 3.3 (moderngl) and ffmpeg")
@pytest.mark.parametrize("kind,look,ls,radius,lum", SHINING)
def test_a_film_shows_suns_and_their_light_however_far(recording, kind, look, ls, radius, lum):
    rec = BF.load(str(recording))
    rec.header["bodies"] = [{"kind": int(kind), "look": look, "pos": [ls * LS, 0.0, 0.0], "radius": radius,
                             "seed": 1, "lum": lum}]
    rec.tracks, rec.bolts, rec.rockets = {}, [[]] * rec.n, [[]] * rec.n
    rec.effects = rec.effects[:0]
    ctx, _, _ = BF.open_context("auto")
    ren = BF.Renderer(ctx, (320, 180), rec)
    ren._stars = type("None_", (), {"render": lambda *a: None})()       # (nothing else in the sky)
    eye = np.zeros(3)

    def look_at(x):
        return ren.render(1.0, eye, BF.camera_basis(eye, np.array((x, 0.0, 0.0)), None), 0).astype(int)
    to, away = look_at(1.0), look_at(-1.0)
    mid = to[70:110, 140:180].sum(-1)
    assert mid.max() > 3 * to[2, 2].sum() / 2 and mid.max() > 100         # the sun itself
    ring = to[90, 160 + 6:].sum(-1)
    if kind == P.BodyKind.BLACK_HOLE:
        assert to[90, 160].sum() < 10                                    # its shadow, before the light round it
        ring = ring[ring.argmax():]
    assert ring[0] >= ring[20] >= ring[-1]                               # its halo, fading outward
    assert to[2, 2].sum() >= away[2, 2].sum() >= sum(BF.GL.DARK)         # space is lit too
    assert np.ptp(away.reshape(-1, 3), axis=0).max() == 0
    ctx.release()


@pytest.mark.parametrize("speed", [0.0, 200.0, 300.0])
def test_a_shot_is_recorded_on_the_side_it_came_from(speed):
    from expance_server import actions as A
    from expance_server import ships as SH
    from tests.test_shields import all_round, foe, ship
    for laser in (True, False):
        sim, pid, s, _ = ship(all_round())
        sim.pvp = True
        t = foe(sim, s, 0, 1, 0, lock=False)
        found = []
        for i in range(int(8 / sim.dt)):
            s.vel, s.set_speed = V.mul(s.frame.fwd, speed), speed
            t.pos, t.vel, t.set_speed = V.add(s.pos, V.mul(s.frame.right, 1200.0)), s.vel, speed
            t.frame, t.target = V.Frame(V.sub(s.pos, t.pos)), pid
            if i == 0 and laser:
                A.emit_bolt(sim, t, 0, SH.PARTS[SH.PartId.LASER].tech)
            elif i == 0:
                A.launch_round(sim, t, 0, 45, SH.MUNITIONS[SH.ItemId.ROCKET])
            sim.step()
            found += [e for e in sim.effects if e.age == 0 and e.on == pid]
            if found:
                break
        e, = found
        assert V.dot(e.way, s.frame.right) > 0.7, (laser, speed)
