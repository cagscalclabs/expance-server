"""A VIEW every tick (16 a second), steering between ticks, the VIEW
header's turn rate and own-ship range (client turn prediction), and the
view rate stepping down under load."""

import asyncio
import math

import pytest

from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import vec as V
from expance_server import actions as A
from expance_server import vec as V
from expance_server import view as VW
from expance_server.galaxy import Galaxy
from expance_server.protocol import Controls

from expance_server.load import ContainerLoad
from expance_server.session import GameServer
from tests.test_session import Client, wire
from tests.test_sim import garrisons

PATROL = SH.TEMPLATES[0].design


def flying():
    sim = S.Sim(Galaxy(7470))
    pid = sim.add_player("Ahead")
    s = sim.launch(pid, PATROL)
    for _ in range(40):                     # clear of the dock, some speed
        sim.step()
    return sim, pid, s


def snapshot(sim):
    return ([(o.id, o.pos, o.frame.fwd, o.frame.up) for o in sim.ships.values()],
            [(b.id, b.pos, b.travelled) for b in sim.bolts.values()],
            [(r.id, r.pos) for r in sim.rockets.values()],
            [(e.id, e.pos) for e in sim.effects])


def test_views_carry_the_view_number():
    sim, pid, s = flying()
    assert sim.view_msg(pid).tick == sim.ticks & 0xFFFF
    assert sim.view_msg(pid, 0x1_0005).tick == 5


def test_a_view_leaves_the_world_as_it_was():
    sim, pid, s = flying()
    s.controls = Controls.YAW_LEFT | Controls.PITCH_UP | Controls.FIRE
    for _ in range(3):
        sim.step()                          # bolts in flight too
    before = snapshot(sim)
    sim.view_msg(pid)
    assert snapshot(sim) == before


def test_turn_rate_in_the_view_only_when_the_pilot_steers():
    sim, pid, s = flying()
    v = sim.view_msg(pid)
    assert v.turn == round(sim._turn_rate(s)) > 0
    s.course = S.Course(s.sx, s.sy, 0xFF, (0.0, 0.0, 0.0), 0.0)
    assert sim.view_msg(pid).turn == 0
    s.course = None
    assert sim.view_msg(pid).turn > 0


def slides(v):
    """Each primitive's slide share, in SLIDE_ONE-ths."""
    out = [s for n, s in v.slide for _ in range(n)]
    return out + [P.SLIDE_ONE] * (len(v.prims) - len(out))


def test_the_own_ship_stays_put_in_a_turn_and_the_stars_do_not():
    sim, pid, s = flying()
    s.third_person = True
    v = sim.view_msg(pid)
    own = [p for p, k in zip(v.prims, slides(v)) if k == 0]
    assert own and all(p.op == P.Op.SPRITE for p in own)
    assert slides(v)[-1] == P.SLIDE_ONE
    s.course = S.Course(s.sx, s.sy, 0xFF, (0.0, 0.0, 0.0), 0.0)
    assert not sim.view_msg(pid).slide                     # not steering: nothing to pan
    s.course, s.third_person = None, False
    assert 0 not in slides(sim.view_msg(pid))


def test_a_camera_slide_is_what_turning_does_to_a_point():
    f = V.Frame((1.0, 0.0, 0.0))
    d = 0.01
    for third in (True, False):
        cam = VW.Camera.for_ship(V.ZERO, f, third)
        g = V.Frame((1.0, 0.0, 0.0))
        g.yaw(d)
        turned = VW.Camera.for_ship(V.ZERO, g, third)
        for ahead in (20.0, 200.0, 2000.0, -40.0):
            p = (ahead, 0.0, 0.0)
            a, b = VW.project(cam.to_cam(p)), VW.project(turned.to_cam(p))
            if a is None:
                continue
            assert (b[0] - a[0]) / (-d * VW.FOCAL) == pytest.approx(cam.slide(p), abs=0.05)


def test_slide_runs_fit_and_keep_the_own_ship():
    assert P.slide_runs([32, 32]) == [] and P.slide_runs([0, 0, 8, 32]) == [(2, 0), (1, 8)]
    many = [2 * (i % 13) + 4 for i in range(60)] + [0, 0] + [30, 28] * 10
    runs = P.slide_runs(many)
    assert len(runs) <= P.MAX_SLIDES and sum(n for n, _ in runs) == len(many)
    flat = [s for n, s in runs for _ in range(n)]
    assert [i for i, s in enumerate(flat) if s == 0] == [60, 61]


@pytest.mark.parametrize("section", [SH.Section.FORE, SH.Section.STARBOARD])
def test_your_shots_come_from_where_your_gun_is_now(section):
    sim, pid, s = flying()
    s.vel = V.mul(s.frame.fwd, 250.0)
    spec = SH.PARTS[SH.PartId.DISRUPTOR].tech
    A.emit_bolt(sim, s, section, spec)
    (b,) = sim.bolts.values()
    aim = V.add(b.pos, V.mul(b.dir, b.reach))              # (world: nothing moves but the ship)
    for _ in range(5):
        tail, head, own = sim._bolt_seen(s, b)
        gun = V.sub(sim._muzzle(s, section), s.pos)
        to = V.sub(V.sub(aim, s.pos), gun)
        for q in (tail, head):                             # both on the line gun -> aim point
            off = V.cross(V.sub(q, gun), V.norm(to))
            assert V.length(off) < 0.01
        assert V.dot(V.sub(head, tail), to) > 0 and own is not None
        s.frame.yaw(0.05)
        s.pos = V.add(s.pos, V.mul(s.vel, sim.dt))
        b.pos = V.add(b.pos, V.mul(b.dir, spec.speed * sim.dt))
        b.travelled += spec.speed * sim.dt
    b.travelled = b.reach                                  # there: drawn where it is
    b.pos = aim
    assert V.dist(sim._bolt_seen(s, b)[1], sim.rel(s, b)) < spec.speed * sim.dt


def test_shots_in_quick_succession_are_drawn_as_one_stream():
    sim, pid, s = flying()
    burst, beam = (SH.PARTS[p].tech for p in (SH.PartId.BURST_LASER, SH.PartId.BEAM_LASER))
    drawn = lambda: sorted(len(r) for r in sim._streams(s))
    for _ in range(4):
        A.emit_bolt(sim, s, SH.Section.FORE, burst)
        for b in sim.bolts.values():
            b.travelled += burst.speed * 0.2
            b.pos = V.add(b.pos, V.mul(b.dir, burst.speed * 0.2))
    before = [(b.pos, b.amount, b.travelled) for b in sim.bolts.values()]
    run, = sim._streams(s)
    assert len(run) == 4 and run[0].travelled == max(b.travelled for b in run)
    tail, head, own = sim._stream_seen(s, run)
    first, last = sim._bolt_seen(s, run[0]), sim._bolt_seen(s, run[-1])
    assert head == first[1] and tail == last[0] and own == (first[2][0], last[2][1], first[2][2])
    assert [(b.pos, b.amount, b.travelled) for b in sim.bolts.values()] == before      # (the picture only)
    A.emit_bolt(sim, s, SH.Section.STARBOARD, burst)                    # another gun, another weapon
    A.emit_bolt(sim, s, SH.Section.FORE, beam)
    assert drawn() == [1, 1, 4]
    late = min(sim.bolts.values(), key=lambda b: b.section != SH.Section.FORE or b.spec is not burst)
    run[-1].travelled -= burst.speed                                    # a pause, and one that turns away
    assert drawn() == [1, 1, 1, 3] and late
    run[1].dir = V.norm(V.add(run[1].dir, V.mul(s.frame.up, 0.2)))
    assert 3 not in drawn()


def test_the_view_header_round_trips():
    v = P.View(7, 1, [P.Prim(P.Op.DOT, (1, 2, 3, 1)), P.Prim(P.Op.SPRITE, (2, 4, 5))], 90, 1, 1, [(1, -4), (1, 0)])
    (t, payload), = P.FrameDecoder().feed(P.encode(v))
    assert P.decode(t, payload) == v


def test_the_server_sends_a_view_every_tick():
    async def main():
        server = GameServer(seed=7470, tick_interval=0.03)     # (faster than real time)
        port = await server.start("127.0.0.1", 0)
        try:
            c = await Client.connect(port)
            await c.play()
            loop = asyncio.get_running_loop()
            t0, n = server.sim.ticks, 0
            end = loop.time() + 1.0
            while loop.time() < end:
                try:
                    m = await c.recv(0.05)
                except asyncio.TimeoutError:
                    continue
                n += isinstance(m, P.View) and m.tick > t0      # (not those already on the way)
            ticks = server.sim.ticks - t0
            assert server.view_rate == P.TICK_RATE == 16
            assert ticks - 3 <= n <= ticks          # one a tick, less one or two at the end
        finally:
            await server.stop()
    asyncio.run(main())


def yaw_deg(a, b):
    return math.degrees(V.angle_between(a, b))


def test_steering_takes_effect_when_the_input_arrives():
    """Held from 0.02 s into one tick interval to 0.05 s into the third:
    the ship turns for exactly 0.155 s, not a whole number of ticks."""
    sim, pid, s = flying()
    rate = sim.manual_turn(s)
    fwd0 = s.frame.fwd
    sim.set_input(pid, 1, Controls.YAW_RIGHT, at=0.02)
    sim.step()
    sim.step()
    sim.set_input(pid, 2, 0, at=0.05)
    sim.step()
    sim.step()
    assert abs(yaw_deg(fwd0, s.frame.fwd) - rate * (S.TICK - 0.02 + S.TICK + 0.05)) < 0.05


def test_a_tap_between_ticks_turns_for_its_length():
    sim, pid, s = flying()
    fwd0 = s.frame.fwd
    sim.set_input(pid, 1, Controls.YAW_LEFT, at=0.01)
    sim.set_input(pid, 2, 0, at=0.05)              # released before the tick
    sim.step()
    assert abs(yaw_deg(fwd0, s.frame.fwd) - sim.manual_turn(s) * 0.04) < 0.05


def test_views_say_which_input_they_reflect():
    sim, pid, s = flying()
    sim.set_input(pid, 9, Controls.PITCH_UP, at=0.0225)
    sim.step()
    v = sim.view_msg(pid)
    assert v.in_seq == 9 and abs(v.in_age - 40) <= 1            # 62.5 - 22.5 ms
    sim.step()
    v = sim.view_msg(pid)
    assert v.in_seq == 9 and abs(v.in_age - 102.5) <= 1
    sim.set_input(pid, 0x10A, 0, at=0.0)           # seq is a u8 on the wire
    assert sim.view_msg(pid).in_seq == 0x0A


def hold(sim, pid, s, press_ms, release_ms, press_at, server_ticks, release_at,
         keys=Controls.YAW_RIGHT):
    """Press at client time press_ms (arrives press_at into a tick
    interval), release at release_ms (arrives release_at into the interval
    server_ticks later)."""
    sim.set_input(pid, 2, keys, press_ms, at=press_at)   # the timeline starts
    for _ in range(server_ticks):
        sim.step()
    sim.set_input(pid, 3, 0, release_ms, at=release_at)
    sim.step()


def test_jitter_does_not_change_how_far_the_ship_turns():
    """Held 300 ms on the calculator: the server turns 300 ms worth whether
    the release reached it early or late."""
    for server_ticks, release_at in ((4, 0.0), (4, 0.05), (5, 0.03)):   # held 237.5, 287.5, 330 ms
        sim, pid, s = flying()
        fwd0, rate = s.frame.fwd, sim.manual_turn(s)
        hold(sim, pid, s, 1000, 1300, 0.0125, server_ticks, release_at)
        assert abs(yaw_deg(fwd0, s.frame.fwd) - rate * 0.3) < 0.05, (server_ticks, release_at)


def test_a_client_cannot_claim_extra_turning():
    sim, pid, s = flying()
    fwd0, rate = s.frame.fwd, sim.manual_turn(s)
    hold(sim, pid, s, 1000, 3000, 0.0, 1, 0.0)          # "held 2 s", really one tick
    assert yaw_deg(fwd0, s.frame.fwd) <= rate * (S.TICK + S.LEAD_AHEAD) + 0.05


def test_views_count_the_time_the_controls_were_applied():
    sim, pid, s = flying()
    sim.set_input(pid, 1, 0, 0, at=0.0)
    sim.set_input(pid, 2, Controls.YAW_RIGHT, 40, at=0.05)   # arrived late in the interval
    assert sim.view_msg(pid).in_age == 0           # (a view of the tick before it)
    sim.step()
    assert abs(sim.view_msg(pid).in_age - 12.5) <= 1     # 62.5 - 50 ms
    sim.step()
    assert abs(sim.view_msg(pid).in_age - 75) <= 1


def test_ships_in_a_fight_are_drawn_big_enough_to_see():
    """An 11 m Vex is a 2 px dot past 1 km: within SHIP_GROW_RANGE it is a
    sprite of at least SHIP_MIN_PX radius (not a dot), and the target
    bracket fits round it."""
    from expance_server.sprites import SpriteCache
    from expance_server.view import Color
    from tests.test_sim import ahead, clear_vex
    sim, pid, s = flying()
    clear_vex(sim)
    sim.players[pid].sprites = SpriteCache()
    for d, near in ((1500, True), (2900, True), (S.SHIP_GROW_RANGE + 500, False)):
        v = sim.spawn_vex(s.sx, s.sy, ahead(s, d))
        s.target = v.id
        m = sim.view_msg(pid)
        sim.players[pid].sprites.take_messages()
        half = [p.args[3] for p in m.prims if p.op == P.Op.BRACKET][0]
        dot = any(p.op == P.Op.DOT and p.args[0] == Color.RED for p in m.prims)
        assert dot != near and (half >= S.SHIP_MIN_PX + 4) == near, d
        del sim.ships[v.id]



def test_the_view_rate_steps_down_with_memory_or_cpu():
    server = GameServer()
    for mem, cpu in ((0.5, 0.79), (None, None), (0.79, None)):
        assert not server.track_load(mem, cpu) and server.view_rate == 16
    assert server.track_load(0.82, 0.3) and server.view_rate == 8     # memory alone
    assert server.track_load(0.3, 0.91) and server.view_rate == 4     # CPU alone
    assert server.track_load(None, 0.97) and server.view_rate == 1


def test_a_heavy_load_drops_straight_to_its_step():
    server = GameServer()
    assert server.track_load(0.99, 0.2) and server.view_rate == 1


@pytest.mark.parametrize("held, under, rate", [
    (0.96, 0.89, 4),        # 1/s: back to 4 below 90 %
    (0.92, 0.84, 8),        # 4/s: back to 8 below 85 %
    (0.85, 0.74, 16),       # 8/s: back to 16 below 75 %
])
def test_the_view_rate_climbs_back_5_percent_below_each_step(held, under, rate):
    server = GameServer()
    server.track_load(held, 0.0)
    before = server.view_rate
    server.track_load(under + 0.02, 0.0)        # under the step, inside the margin
    assert server.view_rate == before
    server.track_load(under, 0.0)
    assert server.view_rate == rate


def test_the_view_rate_climbs_one_step_at_a_time():
    server = GameServer()
    server.track_load(0.97, 0.0)
    rates = []
    for _ in range(4):
        server.track_load(0.1, 0.1)
        rates.append(server.view_rate)
    assert rates == [4, 8, 16, 16]


@pytest.mark.parametrize("rate", [8, 4, 1])
def test_the_server_sends_the_stepped_down_rate(rate):
    async def main():
        # faster than real time: a view every TICK_RATE / rate ticks
        server = GameServer(seed=7470, tick_interval=0.03)
        server.track_load = lambda memory, cpu: False  # keep the forced rate
        server.view_rate = rate
        port = await server.start("127.0.0.1", 0)
        try:
            c = await Client.connect(port)
            await c.play()
            loop = asyncio.get_running_loop()
            t0, n = server.sim.ticks, 0
            end = loop.time() + 2.0
            while loop.time() < end:
                try:
                    m = await c.recv(0.05)
                except asyncio.TimeoutError:
                    continue
                n += isinstance(m, P.View) and m.tick > t0      # (not those already on the way)
            ticks = server.sim.ticks - t0
            want = rate * ticks / P.TICK_RATE
            assert want - 2 <= n <= want + 2
        finally:
            await server.stop()
    asyncio.run(main())


def write(root, **files):
    for name, text in files.items():
        (root / name.replace("_", ".", 1)).write_text(text)


def test_container_load_reads_the_cgroup(tmp_path):
    clock = [100.0]
    load = ContainerLoad(tmp_path, clock=lambda: clock[0])
    write(tmp_path, memory_current="900", memory_max="1000", cpu_max="200000 100000\n",
          memory_stat="anon 600\ninactive_file 100\n", cpu_stat="usage_usec 1000000\n")
    load.sample()
    assert load.memory == pytest.approx(0.8) and load.cpu is None   # one CPU sample so far
    clock[0] += 2.0
    write(tmp_path, cpu_stat="usage_usec 4000000\n")                # 3 CPU-s in 2 s of 2 CPUs
    load.sample()
    assert load.cpu == pytest.approx(0.75)


def test_container_load_outside_a_container(tmp_path):
    load = ContainerLoad(tmp_path)          # no cgroup files
    load.sample()
    assert load.memory is None and load.cpu is None
    write(tmp_path, memory_current="5", memory_max="max")           # no memory limit
    load.sample()
    assert load.memory is None


def test_view_delays_are_measured_for_the_log():
    from expance_server.session import ViewDelays
    now = [0.0]
    d = ViewDelays(lambda: now[0])
    for n in range(20):                       # sent every 0.25 s, drawn 0.2 s later
        now[0] = n * 0.25
        d.sent(n)
        now[0] += 0.2 if n < 18 else 0.24
        d.acked(n)
    assert d.count == 20 and d.share(0.5) == pytest.approx(200, abs=11)
    assert d.share(0.99) == pytest.approx(240, abs=11)
    assert "20 drawn, 4.0/s" in str(d)
    now[0] += 60.0                            # on another screen: not a delay, not a rate
    d.acked(999)
    d.sent(20)
    now[0] += 30.0
    d.acked(20)
    assert d.count == 20 and d.flying < 5.0
    for n in range(100, 200):                 # never acknowledged: not kept
        d.sent(n)
    assert len(d.waiting) < 10


def test_the_view_delay_is_logged_when_a_pilot_leaves(caplog):
    async def main():
        server = GameServer(seed=7470)
        port = await server.start("127.0.0.1", 0)
        try:
            c = await Client.connect(port)
            await c.play("Lag", wire(PATROL))
            for _ in range(5):
                await c.until(lambda m: isinstance(m, P.View))
            c.send(P.Bye())
            assert await c.closed()
        finally:
            await server.stop()
    with caplog.at_level("INFO"):
        asyncio.run(main())
    assert any("'Lag' views: " in r.getMessage() and "drawn" in r.getMessage()
               for r in caplog.records)


def test_a_calculator_behind_with_its_views_gets_its_instruments_with_them():
    """Each packet costs it 10-15 ms: STATUS, CONTACTS and POWER wait for the
    next VIEW, or half a second."""
    async def main():
        server = GameServer(seed=7470, tick_interval=0.03)
        port = await server.start("127.0.0.1", 0)
        try:
            c = await Client.connect(port)
            await c.play()
            s, = server.sessions
            c.auto_ack = False
            sent = []
            real, view = s.send, s.send_view
            s.send = lambda m: (sent.append((server.sim.ticks, m)), real(m))[1]
            await asyncio.sleep(0.8)                       # it answers nothing: 3 VIEWs, then one a second
            assert len(s.views_unacked) == 3
            views = {t for t, m in sent if isinstance(m, P.View)}
            alone = sorted({t for t, m in sent if isinstance(m, (P.Status, P.Contacts, P.Power))} - views)
            late = [b - a for a, b in zip(alone, alone[1:])]
            assert alone and all(d >= 7 for d in late[1:])  # together, half a second apart
        finally:
            await server.stop()
    asyncio.run(main())


def test_what_is_queued_goes_out_with_a_view_being_drawn():
    async def main():
        server = GameServer(seed=7470, tick_interval=0.03)
        port = await server.start("127.0.0.1", 0)
        try:
            c = await Client.connect(port)
            await c.play()
            s, = server.sessions
            wrote = []
            s.writer = type("W", (), {"transport": s.writer.transport, "write": lambda _, b: wrote.append(b),
                                      "close": s.writer.close, "drain": s.writer.drain,
                                      "wait_closed": s.writer.wait_closed})()
            s.launched = False                             # (no ticks' output meanwhile)
            await asyncio.sleep(0.1)
            wrote.clear()
            loop = asyncio.get_running_loop()
            s.view_due = loop.call_later(5.0, s._view_late)
            s.send(P.Msg(P.Channel.SYSTEM, "a"))
            await asyncio.sleep(0.02)
            assert not wrote
            s.send_frames(P.encode(P.View(1, 0, [])))      # the VIEW: one write
            await asyncio.sleep(0.02)
            assert len(wrote) == 1 and s.view_due is None
            s.view_due = loop.call_later(0.02, s._view_late)
            s.send(P.Msg(P.Channel.SYSTEM, "b"))           # none comes: not for long
            await asyncio.sleep(0.1)
            assert len(wrote) == 2
        finally:
            await server.stop()
    asyncio.run(main())
