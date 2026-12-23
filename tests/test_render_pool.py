"""Views rendered by worker processes (render_pool.py): the same bytes as
rendering inline, sent in order, and a fallback when a worker dies."""

import asyncio

from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import vec as V
from expance_server.galaxy import Galaxy
from expance_server.protocol import Controls
from expance_server.render_pool import RenderPool, WorldConfig
from expance_server.session import GameServer
from expance_server.sim import Sim
from expance_server.sprites import SpriteCache

from tests.test_session import Client

PATROL = SH.TEMPLATES[0].design


def busy_sim():
    sim = Sim(Galaxy(7470, "alpha"))
    pid = sim.add_player("Pool")
    s = sim.launch(pid, PATROL)
    for _ in range(40):
        sim.step()
    s.third_person = True
    others = [o for o in sim.ships.values() if o is not s and o.in_space]
    for i, o in enumerate(others[:4]):
        o.pos = V.add(s.pos, V.add(V.mul(s.frame.fwd, 300 + 150 * i),
                                   V.mul(s.frame.right, 60 * i - 90)))
    return sim, pid, s


def test_a_worker_renders_the_same_views_as_the_main_process():
    async def main():
        sim, pid, s = busy_sim()
        got = []
        pool = RenderPool(1, WorldConfig(7470, "alpha", False, False, sim.pvp),
                          lambda *a: got.append(a), lambda: None)
        try:
            expected = []
            sim.players[pid].sprites = SpriteCache()
            for k in range(12):
                if k % 3 == 0:
                    sim.step()
                    pool.begin_slot(sim)
                    assert pool._needs_world
                    if k == 0:
                        # A slot without an accepted request must not publish.
                        assert not pool._sent
                        sim.step()
                        pool.begin_slot(sim)
                # steering between ticks: the worker gets the turned frame too
                sim.set_input(pid, k, Controls.YAW_RIGHT if k % 2 else Controls.FIRE, at=0.02 * (k % 3))
                assert pool.request(sim, pid, 100 + k)
                assert not pool._needs_world
                expected.append(b"".join(P.encode(m)
                                         for m in sim.view_msgs(pid, 100 + k)))
                while len(got) <= k:          # one at a time (MAX_PENDING)
                    await asyncio.sleep(0.01)
            assert [g[2] for g in got] == [100 + k for k in range(12)]
            assert [g[3] for g in got] == expected
            assert any(b[2] == P.MsgType.SPRITE for b in expected)   # sprites came too
        finally:
            pool.close()
    asyncio.run(main())


def test_the_server_plays_with_render_workers():
    async def main():
        server = GameServer(seed=7470, tick_interval=0.05, render_workers=2)
        port = await server.start("127.0.0.1", 0)
        try:
            c = await Client.connect(port)
            await c.play()
            await c.until(lambda m: isinstance(m, P.View))    # the workers are up
            loop = asyncio.get_running_loop()
            t0, views, sprites = server.sim.ticks, [], 0
            end = loop.time() + 1.5
            while loop.time() < end:
                try:
                    m = await c.recv(0.05)
                except asyncio.TimeoutError:
                    continue
                if isinstance(m, P.View):
                    views.append(m.tick)
                sprites += isinstance(m, P.Sprite)
            ticks = server.sim.ticks - t0
            assert server.pool is not None and server.pool.rendered > 0
            assert sprites > 0
            assert len(views) >= ticks * 0.9                    # a view every tick
            assert all((b - a) & 0xFFFF < 0x8000 for a, b in zip(views, views[1:]))  # in order
        finally:
            await server.stop()
    asyncio.run(main())


def test_views_carry_on_inline_when_a_worker_dies():
    async def main():
        server = GameServer(seed=7470, tick_interval=0.05, render_workers=1)
        port = await server.start("127.0.0.1", 0)
        try:
            c = await Client.connect(port)
            await c.play()
            await c.until(lambda m: isinstance(m, P.View))
            server.pool.workers[0].proc.kill()
            loop = asyncio.get_running_loop()
            end = loop.time() + 3.0
            while not server.pool.broken and loop.time() < end:
                await asyncio.sleep(0.05)
            assert server.pool.broken
            n = 0
            end = loop.time() + 1.0
            while loop.time() < end:
                try:
                    m = await c.recv(0.05)
                except asyncio.TimeoutError:
                    continue
                if isinstance(m, P.View):
                    n += 1
            assert n >= 10 and server.player_count() == 1
        finally:
            await server.stop()
    asyncio.run(main())


def test_the_default_worker_count_fits_the_memory_limit():
    from expance_server.render_pool import MiB, default_workers
    assert default_workers(memory=256 * MiB, cores=4) == 0     # small container: inline
    assert default_workers(memory=200 * MiB, cores=4) == 0     # never negative
    assert default_workers(memory=512 * MiB, cores=4) == 2
    assert default_workers(memory=768 * MiB, cores=4) == 3     # cores are the limit
    assert default_workers(memory=64 << 30, cores=64) == 8     # MAX_WORKERS
    assert default_workers(memory=1 << 30, cores=1) == 0


def test_memory_limit_reads_the_cgroup(tmp_path, monkeypatch):
    from expance_server import render_pool as RP
    v2, v1 = tmp_path / "memory.max", tmp_path / "limit_in_bytes"
    monkeypatch.setattr(RP, "_CGROUP_LIMITS", (str(v2), str(v1)))
    v2.write_text("268435456\n")
    assert RP.memory_limit() == 256 * RP.MiB
    v2.write_text("max\n")                                     # no limit: the machine's RAM
    assert RP.memory_limit() != 256 * RP.MiB
    v2.unlink()
    v1.write_text("9223372036854771712\n")                     # v1 "unlimited"
    assert RP.memory_limit() != 9223372036854771712
    v1.write_text("536870912\n")
    assert RP.memory_limit() == 512 * RP.MiB


def test_cpu_limit_reads_the_container_quota(tmp_path, monkeypatch):
    from expance_server import render_pool as RP
    f = tmp_path / "cpu.max"
    monkeypatch.setattr(RP, "_CGROUP_CPU", str(f))
    monkeypatch.setattr(RP.os, "sched_getaffinity", lambda _: set(range(4)), raising=False)
    f.write_text("100000 100000\n")                    # --cpus 1
    assert RP.cpu_limit() == 1 and RP.default_workers(memory=512 * RP.MiB) == 0
    f.write_text("200000 100000\n")                    # --cpus 2
    assert RP.cpu_limit() == 2 and RP.default_workers(memory=2 << 30) == 1
    f.write_text("25000 100000\n")                     # --cpus 0.25: still one
    assert RP.cpu_limit() == 1
    f.write_text("max 100000\n")
    assert RP.cpu_limit() == 4
