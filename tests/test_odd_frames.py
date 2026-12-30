"""Frames no calculator of ours sends: they are refused, and nothing breaks."""

import asyncio
import random

from expance_server import protocol as P
from expance_server.session import GameServer
from tests.test_session import Client


def _session(work):
    async def main():
        server = GameServer(seed=7470, tick_interval=0.03)
        port = await server.start("127.0.0.1", 0)
        try:
            c = await Client.connect(port)
            await c.play()
            s, = server.sessions
            await work(server, c, s)
        finally:
            await server.stop()
    asyncio.run(main())


def test_random_payloads_raise_nothing():
    async def work(server, c, s):
        rng = random.Random(1)
        types = [t for t in P.MsgType if t < 0x80 and t not in (P.MsgType.BYE, P.MsgType.HELLO, P.MsgType.PROOF)]
        for _ in range(60):
            for _ in range(50):
                t = rng.choice(types)
                n = rng.choice((0, 2, 4, 5, 6, 7, 12, 40))
                data = bytes(rng.choice((0, 1, 2, 3, 5, 7, 9, 11, 255, rng.randrange(256))) for _ in range(n))
                if t in (P.MsgType.UI_ACK, P.MsgType.PANEL_OP):
                    data = bytes(rng.randrange(k) for k in (8, 5, 8, 20, 13)) + b"\0"
                s.handle_frame(int(t), data)
            await asyncio.sleep(0)
    _session(work)


def test_a_key_that_fails_is_logged_and_the_pilot_stays(caplog):
    async def work(server, c, s):
        def broken(*_):
            raise RuntimeError("a bug")
        server.sim.systems = broken
        c.send(P.SystemsOp(0, 0, 0, 0))
        await asyncio.sleep(0.1)
        assert s.state == s.PLAYING
        assert any("0x%02x failed" % P.MsgType.SYSTEMS_OP in r.getMessage() for r in caplog.records)
    _session(work)
