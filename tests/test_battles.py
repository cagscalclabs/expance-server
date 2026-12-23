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
from expance_server.galaxy import HOME, Galaxy

from tests.test_sim import ahead, clear_vex, pilot


def stage(seed=11, nvex=2, practice=False):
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


def fight(sim, pid, s, vs, rec, ticks=3000, done=None):
    for i in range(ticks):
        if i % 10 == 0:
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
    sim, pid, s, vs = stage()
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
    assert all(len(b) == 12 for f in frames for b in f["b"])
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
def test_camera_moves_and_never_jumps(recording):
    rec = BF.load(str(recording))
    fps = 30
    eye, look, shots = BF.plan(rec, fps)
    assert len(eye) == (rec.n - 1) * 3 + 1 and np.isfinite(eye).all() and np.isfinite(look).all()
    hero = BF.pick_hero(rec)
    assert rec.names[hero.id] == "A"
    step = np.linalg.norm(np.diff(eye, axis=0), axis=1)
    top = max(float(np.linalg.norm(BF._velocity(t, k))) for t in rec.tracks.values()
              for k in range(rec.n))
    # never faster than the ship it rides with plus its own moves (no jump)
    assert step.max() <= (top + 2 * BF.CAM_SPEED) / fps
    # and its speed changes smoothly (no snap from one framing to the next)
    assert np.abs(np.diff(step)).max() < 8.0
    # the hero is always in the frame, and the ship it is fighting nearly
    # always too (kill shots frame the blast instead)
    def seen(p, f, r, u, e):
        d = p - e
        z = float(np.dot(d, f))
        half = math.tan(math.radians(BF.FOV_Y) / 2) * z
        return z > 0 and abs(np.dot(d, u)) < half and abs(np.dot(d, r)) < half * 16 / 9
    n = hero_in = foe_n = foe_in = 0
    foe = None
    for i in range(0, len(eye), 3):
        tau = i / 3
        s = BF.sample_track(hero, tau)
        if s is None or shots[i] == BF.KILL or not hero.part[int(tau)]:
            continue
        f, r, u = BF.camera_basis(eye[i], look[i], None)
        n += 1
        hero_in += seen(s[0], f, r, u, eye[i])
        foe = BF._foe_of(rec, hero, min(rec.n - 1, int(tau)), s[0], foe)
        fs = BF.sample_track(foe, tau) if foe is not None else None
        if fs is not None:
            foe_n += 1
            foe_in += seen(fs[0], f, r, u, eye[i])
    assert hero_in == n and foe_n > 0
    assert foe_in >= 0.7 * foe_n, (foe_in, foe_n)
    assert {BF.CHASE, BF.KILL} <= set(shots)


def test_every_kill_is_filmed_from_the_shot_to_the_explosion(recording):
    """The killing round from the killer's guns to the impact, with both
    ships in the picture, then the explosion; and closer than the ships'
    distance apart (the camera goes in as far as it can)."""
    rec = BF.load(str(recording))
    eye, look, shots = BF.plan(rec, 30)
    kills = BF.find_kills(rec)
    assert kills and all(k.victim is not None and k.killer is not None for k in kills)
    assert all(k.path and k.fire < k.death for k in kills)

    def inside(p, i, share=1.0):
        f, r, u = BF.camera_basis(eye[i], look[i], None)
        d = p - eye[i]
        z = float(np.dot(d, f))
        return z > 0 and abs(np.dot(d, u)) <= z * BF.TAN_HALF_Y * share \
            and abs(np.dot(d, r)) <= z * BF.TAN_HALF_X * share
    for k in kills:
        ticks = range(k.fire, k.death)
        seen = [inside(BF.sample_track(k.killer, t)[0], t * 3)
                and inside(BF.sample_track(k.victim, t)[0], t * 3)
                and (t not in k.path or inside(k.path[t], t * 3)) for t in ticks]
        assert sum(seen) >= 0.9 * len(seen), (k.victim.id, sum(seen), len(seen))
        assert all(shots[t * 3] == BF.KILL for t in range(k.death - 5, k.death + 15))
        blast = [inside(k.pos + k.vel * j * BF.TICK_S, (k.death + j) * 3, 0.9)
                 for j in range(0, 25) if (k.death + j) * 3 < len(eye)]
        assert all(blast), (k.victim.id, blast)
        # ... and it fills a good part of the frame once the camera is in
        j = min(len(eye) - 1, (k.death + 15) * 3)
        dist = float(np.linalg.norm(eye[j] - (k.pos + k.vel * 1.5)))
        assert k.size / (dist * BF.TAN_HALF_Y) > 0.05, dist


def test_fit_frames_everything_as_close_as_it_can():
    pts = [(np.array((0.0, 0.0, 0.0)), 15.0), (np.array((1000.0, 120.0, -40.0)), 15.0)]
    view = np.array((1.0, 0.12, -0.04))
    eye, look = BF._fit(view, pts, [(pts[0][0], 15.0)])
    f, r, u = BF.camera_basis(eye, look, None)
    for p, rad in pts:
        d = p - eye
        z = float(np.dot(d, f))
        assert abs(np.dot(d, r)) + rad <= z * BF.TAN_HALF_X * BF.FIT_SHARE + 1e-6
        assert abs(np.dot(d, u)) + rad <= z * BF.TAN_HALF_Y * BF.FIT_SHARE + 1e-6
    # one of them is right at the edge: no closer would do
    edge = max(max((abs(np.dot(p - eye, r)) + rad) / (np.dot(p - eye, f) * BF.TAN_HALF_X),
                   (abs(np.dot(p - eye, u)) + rad) / (np.dot(p - eye, f) * BF.TAN_HALF_Y))
               for p, rad in pts)
    near = float(np.dot(pts[0][0] - eye, f))
    assert edge == pytest.approx(BF.FIT_SHARE, rel=1e-3) or near == pytest.approx(
        BF.NEAR_GAP + 3.5 * 15.0, rel=1e-3)


def test_a_far_off_kill_is_flown_to_in_time():
    """A kill across the battle: the camera flies there (no cut) and is
    in place before the killing round is fired."""
    rec = _two_fights()
    eye, look, shots = BF.plan(rec, 30)
    k = next(x for x in BF.find_kills(rec) if x.victim.id == 20)
    assert k.killer.id == 2 and k.fire == 56
    step = np.linalg.norm(np.diff(eye, axis=0), axis=1)
    assert np.abs(np.diff(step)).max() < 25.0                  # a glide, however fast
    i = k.fire * 3
    f, r, u = BF.camera_basis(eye[i], look[i], None)
    d = BF.sample_track(k.killer, k.fire)[0] - eye[i]
    assert np.dot(d, f) > 0 and float(np.linalg.norm(d)) < 3000.0


def _two_fights():
    """A synthetic recording (format 2): pilot 1 fights Vex 10 at the
    origin; 15 km off, pilot 2 kills Vex 20 with a bolt at tick 60."""
    n = 120
    rows = []
    for k in range(n):
        s = []
        x = 50.0 * k * 0.1
        s.append([1, 1, 0, x, 0.0, 0.0, 1, 0, 0, 0, 0, 1, 1, 1, 0, 0, 1, 0, 0])
        s.append([10, 3, 1, x + 900, 100.0, 0.0, -1, 0, 0, 0, 0, 1, 1, 1, 0, 0, 1, 0, 0])
        s.append([2, 2, 0, 15000.0, 0.0, 0.0, 0, 1, 0, 0, 0, 1, 1, 1, 0, 0, 1, 0, 0])
        s.append([20, 3, 1, 15000.0, 800.0, 0.0, 0, -1, 0, 0, 0, 1, int(k < 60), 1, 0, 0, 1, 0, 0])
        b = []
        if 56 <= k < 60:                                  # the killing bolt, 200 m a tick
            b.append([500, 2, 15000.0, 0.0 + 200 * (k - 56) + 100, 0.0, 0, 1, 0, 2000, 40, 0, 0])
        e = []
        if k == 60:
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
    assert np.isfinite(eye).all() and BF.KILL in shots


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
        "cccccccccccccccc.jpg", "cccccccccccccccc.json", "cccccccccccccccc.mp4"]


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
    assert meta["seconds"] == pytest.approx(BF.load(str(recording)).n / 10, abs=0.2)
    probe = shutil.which("ffprobe")
    if probe:
        import subprocess
        out = subprocess.run([probe, "-v", "error", "-show_entries", "stream=codec_name,width",
                              "-of", "json", str(video)], capture_output=True, text=True).stdout
        st = json.loads(out)["streams"][0]
        assert st["codec_name"] == "h264" and st["width"] == 320


def test_a_shielded_hit_flares_across_the_ships_bubble(recording):
    rec = BF.load(str(recording))
    row = next(e for e in rec.effects if int(e[2]) in rec.tracks
               and BF.sample_track(rec.tracks[int(e[2])], float(e[0]) + 2) is not None)
    tr = rec.tracks[int(row[2])]
    eye = np.zeros(3)

    class R:                                   # just what the flare reads
        pass
    r = R()
    r.rec = rec
    g = BF.Renderer._shield_flare(r, row, eye, float(row[0]) + 2, 5.0)
    pos = BF.sample_track(tr, float(row[0]) + 2)[0]
    assert g[4] == 3 and 0 < g[5] < 1                     # the flare kind, part-way through
    assert np.allclose(g[0], pos - eye)                   # on the ship, riding with it
    assert g[1] == pytest.approx(BF._radius(tr) * BF.SHIELD_BUBBLE)
    assert np.linalg.norm(g[7]) == pytest.approx(1.0)     # toward where it was struck
