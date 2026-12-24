"""The nightly restart: its clock and warnings, the closed game, backups, and
the day's battle films."""
import asyncio
import calendar
import json
import os
import signal
import subprocess
import sys
import tarfile
import time

import pytest

from expance_server import backup as BK
from expance_server import battles as B
from expance_server import nightly as N
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server.__main__ import parse_args
from expance_server.session import GameServer

from tests.test_battles import FAKE_COMPOSER
from tests.test_session import PATROL, Client


@pytest.fixture
def new_york():
    old = os.environ.get("TZ")
    os.environ["TZ"] = "America/New_York"
    time.tzset()
    yield
    os.environ.pop("TZ") if old is None else os.environ.__setitem__("TZ", old)
    time.tzset()


def utc(*a):
    return float(calendar.timegm((*a, 0, 0, 0)[:6]))


# ---- when
def test_the_time_of_day():
    assert N.parse_at("daily") == N.parse_at("@daily") == N.parse_at("00:00") == (0, 0)
    assert N.parse_at("4:30") == (4, 30) and N.parse_at("off") is None
    for bad in ("", "24:00", "4", "4:7", "noon", "12:60", "-1:00"):
        with pytest.raises(ValueError):
            N.parse_at(bad)


def test_the_next_time_goes_by_the_local_clock(new_york):
    midnight = utc(2026, 12, 25, 5)                         # 00:00 EST
    assert N.next_time((0, 0), midnight - 1) == midnight
    assert N.next_time((0, 0), midnight) == midnight + 86400     # not twice in a night
    assert N.next_time((0, 0), midnight + 5) == midnight + 86400
    # across the change to summer time (2027-03-14) the day is an hour shorter
    assert N.next_time((0, 0), utc(2027, 3, 14, 5)) == utc(2027, 3, 15, 4)
    t = utc(2027, 3, 14, 5)                                 # 02:30 does not exist that night
    assert t < N.next_time((2, 30), t) <= t + 86400


def wait(start, at=(0, 0), jump=None):
    """N.wait on a made-up clock: (what pilots were told, and when; the end)."""
    now, said = [start], []

    class Server:
        def broadcast(self, m):
            said.append((round((due - now[0]) / 60, 1), m.text))

    async def sleep(s):
        assert 0 < s <= N.LOOK_EVERY
        now[0] += s
        if jump and now[0] > jump[0]:
            now[0] += jump[1]
            jump[0] = float("inf")
    due = N.next_time(at, start)
    asyncio.run(N.wait(Server(), at, clock=lambda: now[0], sleep=sleep))
    return said, now[0]


def test_pilots_are_warned_and_it_starts_on_time(new_york):
    midnight = utc(2026, 12, 25, 5)
    said, end = wait(midnight - 3600)
    assert [m for m, _ in said] == [10, 5, 1] and end == pytest.approx(midnight, abs=0.01)
    assert "10 minutes" in said[0][1] and "1 minute." in said[2][1]
    assert all(len(t) <= 60 for _, t in said)
    said, _ = wait(midnight - 200)                          # started shortly before
    assert [m for m, _ in said] == [1]
    _, end = wait(midnight - 7200, jump=[midnight - 3600, 1800])   # the clock is set forward
    assert end == pytest.approx(midnight, abs=0.01)


# ---- backups
def filled(tmp_path):
    data = tmp_path / "data"
    (data / "battles" / "rec").mkdir(parents=True)
    (data / "battles" / "a.mp4").write_bytes(b"v" * 1000)
    (data / "designs.json").write_text('{"kai": {}}')
    (data / "sessions.json").write_text("{}")
    (data / "designs.json.tmp").write_text("half")
    (data / "more").mkdir()
    (data / "more" / "x.txt").write_text("x")
    return data


def test_a_backup_holds_the_data_but_not_the_films(tmp_path):
    data, dest = filled(tmp_path), tmp_path / "backups"
    made = BK.create(data, dest)
    assert BK.NAME.match(made.name) and BK.backups(dest) == [made]
    assert made.stat().st_mode & 0o077 == 0                 # nobody else can read it
    with tarfile.open(made) as tar:
        assert sorted(tar.getnames()) == ["designs.json", "more", "more/x.txt", "sessions.json"]
        assert tar.extractfile("designs.json").read() == b'{"kai": {}}'
    assert [p.name for p in dest.iterdir()] == [made.name]


def test_the_newest_backups_are_kept_and_nothing_else_is_touched(tmp_path):
    data, dest = filled(tmp_path), tmp_path / "backups"
    dest.mkdir()
    (dest / "mine.tar.gz").write_text("not ours")
    t = time.time()
    made = [BK.create(data, dest, keep=3, now=t + 86400 * d) for d in range(5)]
    assert BK.backups(dest) == made[-3:] and (dest / "mine.tar.gz").exists()


def test_a_failed_backup_leaves_the_old_ones(tmp_path):
    data, dest = filled(tmp_path), tmp_path / "backups"
    old = BK.create(data, dest, now=time.time() - 86400)
    with pytest.raises(OSError):
        BK.create(tmp_path / "nowhere", dest, keep=1)
    assert [p for p in dest.iterdir()] == [old]


def test_backup_settings():
    a = parse_args([], environ={})
    assert a.nightly is None and a.backup_dir is None and a.backup_keep == 14
    a = parse_args([], environ={"EXPANCE_NIGHTLY_AT": "daily", "EXPANCE_BACKUP_DIR": "/backups",
                                "EXPANCE_DATA_DIR": "/data", "EXPANCE_BACKUP_KEEP": "7"})
    assert a.nightly == (0, 0) and a.backup_dir == "/backups" and a.backup_keep == 7
    for bad in (["--nightly-at", "25:00"], ["--backup-keep", "0"],
                ["--data-dir", "/data", "--backup-dir", "/data/backups"],
                ["--data-dir", "/data", "--backup-dir", "/data"]):
        with pytest.raises(SystemExit):
            parse_args(bad, environ={})


# ---- films
def maker(tmp_path, body=FAKE_COMPOSER, n=3, **kw):
    script = tmp_path / "fake.py"
    script.write_text(body)
    lib, rec = B.FilmLibrary(tmp_path / "films"), tmp_path / "rec"
    rec.mkdir()
    for k in range(n):
        p = rec / f"{k:016x}.rec.gz"
        p.write_bytes(b"x")
        os.utime(p, (1000 + k, 1000 + k))
    m = B.FilmMaker(lib, rec, command=[sys.executable, str(script)], nightly=True, **kw)
    m.start()
    return m, lib, rec


def test_nightly_films_wait_for_the_restart(tmp_path):
    m, lib, rec = maker(tmp_path)
    time.sleep(0.3)
    assert m.jobs.qsize() == 3 and not lib.films() and not m.full()
    assert m.render_queue(60) == (3, 0)
    assert len(lib.films()) == 3 and not list(rec.iterdir())
    for k in range(B.NIGHTLY_PENDING):
        m.submit(rec / f"{k + 100:016x}.rec.gz")
    assert m.full()
    m.close()


SLOW = "import time; time.sleep(30)"


def test_out_of_time_or_told_to_stop_the_recordings_wait(tmp_path):
    m, lib, rec = maker(tmp_path, SLOW)
    t0 = time.monotonic()
    assert m.render_queue(0.5) == (0, 3) and time.monotonic() - t0 < 10
    assert len(list(rec.glob("*.rec.gz"))) == 3 and not lib.films()
    m.close()


def test_told_to_stop_while_the_nightly_films_are_made(tmp_path):
    import threading
    m, lib, rec = maker(tmp_path, SLOW)
    got = []
    th = threading.Thread(target=lambda: got.append(m.render_queue(60)))
    th.start()
    end = time.monotonic() + 10
    while m.child is None and time.monotonic() < end:
        time.sleep(0.01)
    m.close()
    th.join(10)
    assert got == [(0, 3)] and len(list(rec.glob("*.rec.gz"))) == 3


def test_stopping_the_server_mid_film_keeps_its_recording(tmp_path):
    script = tmp_path / "slow.py"
    script.write_text(SLOW)
    rec = tmp_path / "rec"
    rec.mkdir()
    p = rec / "0123456789abcdef.rec.gz"
    p.write_bytes(b"x")
    m = B.FilmMaker(B.FilmLibrary(tmp_path / "films"), rec, command=[sys.executable, str(script)])
    m.start()
    end = time.monotonic() + 10
    while m.child is None and time.monotonic() < end:
        time.sleep(0.01)
    m.close()
    assert not m.thread.is_alive() and p.exists()


def test_a_pilot_is_told_when_the_film_will_be_there(tmp_path):
    from tests.test_battles import fight, stage
    sim, pid, s, vs = stage()
    done = []
    rec = B.Recorder(tmp_path, done.append)
    rec.answer = B.FILM_NIGHTLY
    fight(sim, pid, s, vs, rec, done=[])
    rec.full = lambda: True
    assert rec.keep(pid, sim.ticks).startswith("Too many") and not done
    rec.full = lambda: False
    assert "tonight" in rec.keep(pid, sim.ticks) and len(done) == 1
    assert max(map(len, (B.FILM_NIGHTLY, B.FILM_NOW))) <= 60


# ---- the game while it is closed
def test_everyone_is_saved_and_told_and_the_data_backed_up(tmp_path):
    data, dest = tmp_path / "data", tmp_path / "backups"
    data.mkdir()

    async def t():
        server = GameServer(seed=7470, data_dir=str(data))
        port = await server.start("127.0.0.1", 0)
        try:
            a = await Client.connect(port)
            await a.play("Kai", PATROL)
            st = next(iter(server.sim.players.values()))
            st.credits, st.credits_dirty = 4321, True
            await N.work(server, str(dest), 14)
            r, _ = await a.until(lambda m: isinstance(m, P.Reject))
            assert r.reason == P.RejectReason.RESTARTING and "restart" in r.text.lower()
            assert await a.closed()
            ticks = server.sim.ticks
            b = await Client.connect(port)                     # the port still answers
            b.send(P.Hello(P.PROTO_MAJOR, P.PROTO_MINOR, "Bee"))
            r, _ = await b.until(lambda m: isinstance(m, P.Reject))
            assert r.reason == P.RejectReason.RESTARTING
            await asyncio.sleep(0.2)
            assert server.sim.ticks == ticks and server.player_count() == 0
        finally:
            await server.stop()
    asyncio.run(t())
    made, = BK.backups(dest)
    with tarfile.open(made) as tar:
        saved = json.load(tar.extractfile("designs.json"))
    assert saved["kai"]["credits"] == 4321 and saved["kai"]["ship"]["design"]


def test_a_failed_backup_does_not_keep_the_server_down(tmp_path, caplog):
    blocked = tmp_path / "file"
    blocked.write_text("in the way")
    (tmp_path / "data").mkdir()

    async def t():
        server = GameServer(seed=7470, data_dir=str(tmp_path / "data"))
        await server.start("127.0.0.1", 0)
        try:
            await N.work(server, str(blocked), 14)
        finally:
            await server.stop()
    asyncio.run(t())
    assert any("backup FAILED" in r.getMessage() for r in caplog.records)


# ---- the whole of it, as a process
def test_the_process_starts_again_in_place(tmp_path):
    (tmp_path / "data").mkdir()
    code = ("import sys, expance_server.nightly as N, os\n"
            "async def soon(server, at): \n"
            "    import asyncio\n"
            "    await asyncio.sleep(0.5 if not N.BK.backups(sys.argv[-1]) else 999)\n"
            "N.wait = soon\n"
            "from expance_server.__main__ import main; main()")
    p = subprocess.Popen([sys.executable, "-c", code, "--host", "127.0.0.1", "--port", "0",
                          "--no-http", "--render-workers", "0", "--raster", "numpy",
                          "--battle-films", "off", "--nightly-at", "daily",
                          "--data-dir", str(tmp_path / "data"),
                          "--backup-dir", str(tmp_path / "backups")],
                         stderr=subprocess.PIPE, text=True)
    lines = []
    try:
        for line in p.stderr:
            lines.append(line)
            if sum("listening on" in x for x in lines) == 2:
                break
        assert p.poll() is None                                # the same process
        time.sleep(1.0)                                        # (its signal handlers are up)
        p.send_signal(signal.SIGTERM)
        assert p.wait(15) == 0                                 # and this time it stops
    finally:
        p.kill()
    text = "".join(lines)
    assert "nightly backup:" in text and "restarting" in text
    assert len(BK.backups(tmp_path / "backups")) == 1


def test_the_film_folder_stays_marked_as_not_backed_up(tmp_path):
    from expance_server.battles import NO_BACKUP, FilmLibrary
    lib = FilmLibrary(tmp_path / "battles", quota=1)
    (lib.root / "old.mp4").write_bytes(b"x" * 100)
    lib.rotate()
    lib.tidy()
    assert [p.name for p in lib.root.iterdir()] == [NO_BACKUP]
