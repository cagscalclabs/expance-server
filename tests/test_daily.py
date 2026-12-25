"""The daily pay: once a calendar day, more with a finished starbase."""
import asyncio
import datetime as dt

from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import stations as SN
from expance_server.clock import TICK_RATE
from expance_server.galaxy import Galaxy

from tests.test_session import PATROL, Client, run
from tests.test_sim import texts
from tests.test_stations import Clock, finish, found, out_in_space, pilot

NOON = dt.datetime(2026, 12, 24, 12, 0).timestamp()
DAY = 86400.0


async def wait_ticks(server, n):
    end = server.sim.ticks + n
    while server.sim.ticks < end:
        await asyncio.sleep(0.005)


async def fly(server, port, name="Kai"):
    c = await Client.connect(port)
    await c.play(name, PATROL)
    await wait_ticks(server, 2 * TICK_RATE + 2)
    return c


async def leave(server, c):
    c.send(P.Bye())
    assert await c.closed()
    while server.player_count():
        await asyncio.sleep(0.01)


def test_once_a_day_across_signing_off_and_restarts(tmp_path):
    at = [NOON]
    start = SH.START_CREDITS - SH.derive(SH.TEMPLATES[0].design).price

    async def first(server, port):
        server.stations.clock = lambda: at[0]
        c = await fly(server, port)
        assert server.store.credits("Kai") == start + 2500
        await wait_ticks(server, 3 * TICK_RATE)                 # not again
        assert server.store.credits("Kai") == start + 2500
        await leave(server, c)
        c = await fly(server, port)                             # nor for coming back
        assert server.store.credits("Kai") == start + 2500
        at[0] += DAY                                            # midnight passes in flight
        await wait_ticks(server, 2 * TICK_RATE)
        assert server.store.credits("Kai") == start + 5000
        await leave(server, c)

    async def second(server, port):
        server.stations.clock = lambda: at[0]
        await fly(server, port)
        assert server.store.credits("Kai") == start + 5000 + again
    again = 0
    run(first, data_dir=str(tmp_path))
    run(second, data_dir=str(tmp_path))                         # a restart: still the same day
    at[0] += 5 * DAY                                            # days away are not made up
    again = 2500
    run(second, data_dir=str(tmp_path))


def test_a_finished_starbase_adds_to_it():
    clock = Clock()
    sim = S.Sim(Galaxy(7470), stations=SN.StationBook(None, clock))
    pid, s = pilot(sim)
    out_in_space(sim, s)
    st = found(sim, pid, s)
    finish(sim, clock, pid, s, st)
    me = sim.players[pid]
    sim.drain(pid)

    def paid():
        clock.t += DAY
        was = me.credits
        sim.daily_pay(pid)
        return me.credits - was
    assert paid() == 3000 and me.record_dirty and me.credits_dirty
    msgs = sim.drain(pid)
    assert "Daily pay: 3000 cr (1 starbase)." in texts(msgs)
    assert any(isinstance(m, P.Event) and m.kind == P.EventKind.CREDITS
               and (m.a, m.b) == (3000, P.CreditReason.DAILY) for m in msgs)
    st.done_at = clock.t + 9 * DAY                              # still being built
    assert paid() == 2500
    assert "Daily pay: 2500 cr." in texts(sim.drain(pid))
    st.done_at, st.owner = 1.0, "Someone"                       # a member's is not theirs
    st.members = [me.name]
    assert paid() == 2500
    clock.t -= 3 * DAY                                          # the clock set back: nothing
    was = me.credits
    sim.daily_pay(pid)
    assert me.credits == was
