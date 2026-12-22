"""16 VIEWs a second: view slots on a 1/16 s grid, the ones between ticks
looking ahead; the VIEW header's turn rate and own-ship range (client turn
prediction)."""

import asyncio
import math

from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import vec as V
from expance_server.galaxy import Galaxy
from expance_server.protocol import Controls

from expance_server.session import GameServer
from tests.test_session import Client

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


def test_a_look_ahead_view_leaves_the_world_as_it_was():
    sim, pid, s = flying()
    s.controls = Controls.YAW_LEFT | Controls.PITCH_UP | Controls.FIRE
    for _ in range(3):
        sim.step()                          # bolts in flight too
    before = snapshot(sim)
    sim.view_msg(pid, 0.05)
    assert snapshot(sim) == before


def test_views_carry_the_slot_number():
    sim, pid, s = flying()
    assert sim.view_msg(pid).tick == sim.ticks & 0xFFFF
    assert sim.view_msg(pid, 0.05, 0x1_0005).tick == 5


def test_the_look_ahead_view_turns_with_the_controls_held():
    sim, pid, s = flying()
    still, tick_view = sim.view_msg(pid, 0.05).prims, sim.view_msg(pid).prims
    s.controls = Controls.YAW_RIGHT
    turned = sim.view_msg(pid, 0.05).prims
    assert sim.view_msg(pid).prims == tick_view      # the tick view: not turned yet
    assert turned != still


def test_moving_things_move_on_in_the_look_ahead_view():
    sim, pid, s = flying()
    seen = []
    real_rel = sim.rel

    def rel(a, b):
        if b is not s and getattr(b, "id", None) in sim.ships:
            seen.append((b.id, b.pos))
        return real_rel(a, b)
    others = [o for o in sim.ships.values() if o is not s and o.in_space]
    assert others                                    # the alpha world has Vex out
    for o in others:
        o.vel = (1000.0, 0.0, 0.0)
    start = {o.id: o.pos for o in others}
    sim.rel = rel
    sim.view_msg(pid, 0.05)
    sim.rel = real_rel
    moved = [V.length(V.sub(p, start[i])) for i, p in seen if i in start]
    assert moved and all(abs(d - 50.0) < 1e-6 for d in moved)


def test_turn_rate_in_the_view_only_when_the_pilot_steers():
    sim, pid, s = flying()
    v = sim.view_msg(pid)
    assert v.turn == round(sim._turn_rate(s)) > 0
    s.course = S.Course(s.sx, s.sy, 0xFF, (0.0, 0.0, 0.0), 0.0)
    assert sim.view_msg(pid).turn == 0
    s.course = None
    assert sim.view_msg(pid).turn > 0


def test_own_ship_range_is_the_own_ship_in_third_person_only():
    sim, pid, s = flying()
    s.third_person = True
    v = sim.view_msg(pid)
    assert v.own_n > 0 and v.own_at + v.own_n <= len(v.prims)
    assert all(p.op == P.Op.SPRITE for p in v.prims[v.own_at:v.own_at + v.own_n])
    # firing puts bolts in front of it: the range still covers the ship
    s.controls = Controls.FIRE
    for _ in range(3):
        sim.step()
    v2 = sim.view_msg(pid)
    assert v2.own_n == v.own_n
    assert v2.prims[v2.own_at].args[1:] == v.prims[v.own_at].args[1:]  # same place
    s.third_person = False
    assert sim.view_msg(pid).own_n == 0


def test_the_view_header_round_trips():
    v = P.View(7, 1, [P.Prim(P.Op.DOT, (1, 2, 3, 1)), P.Prim(P.Op.SPRITE, (2, 4, 5))], 90, 1, 1)
    (t, payload), = P.FrameDecoder().feed(P.encode(v))
    assert P.decode(t, payload) == v


def test_the_server_sends_16_views_per_second():
    async def main():
        # 20 ticks/s (twice real time): 32 view slots a second
        server = GameServer(seed=7470, tick_interval=0.05)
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
                n += isinstance(m, P.View)
            ticks = server.sim.ticks - t0
            assert not server.views_shed
            assert n >= 1.6 * ticks * 0.9      # 1.6 views per tick, less a slot or two
            assert n <= 1.6 * ticks + 2
        finally:
            await server.stop()
    asyncio.run(main())


def yaw_deg(a, b):
    return math.degrees(V.angle_between(a, b))


def test_steering_takes_effect_when_the_input_arrives():
    """Held from 0.03 s into one tick interval to 0.07 s into the third:
    the ship turns for exactly 0.24 s, not a whole number of ticks."""
    sim, pid, s = flying()
    rate = sim.manual_turn(s)
    fwd0 = s.frame.fwd
    sim.set_input(pid, 1, Controls.YAW_RIGHT, at=0.03)
    sim.step()
    sim.step()
    sim.set_input(pid, 2, 0, at=0.07)
    sim.step()
    sim.step()
    assert abs(yaw_deg(fwd0, s.frame.fwd) - rate * 0.24) < 0.05


def test_a_tap_between_ticks_turns_for_its_length():
    sim, pid, s = flying()
    fwd0 = s.frame.fwd
    sim.set_input(pid, 1, Controls.YAW_LEFT, at=0.02)
    sim.set_input(pid, 2, 0, at=0.08)              # released before the tick
    sim.step()
    assert abs(yaw_deg(fwd0, s.frame.fwd) - sim.manual_turn(s) * 0.06) < 0.05


def test_look_ahead_views_never_turn_past_the_ship():
    """A view between ticks shows the turn up to its own time; letting go
    later still leaves the ship turned at least that far, so the next view
    does not jump back."""
    sim, pid, s = flying()
    fwd0 = s.frame.fwd
    sim.set_input(pid, 1, Controls.YAW_RIGHT, at=0.0)
    with sim._looking_ahead(pid, 0.0625):
        shown = yaw_deg(fwd0, s.frame.fwd)
    sim.set_input(pid, 2, 0, at=0.08)              # let go after that view
    with sim._looking_ahead(pid, 0.09):
        later = yaw_deg(fwd0, s.frame.fwd)
    sim.step()
    after = yaw_deg(fwd0, s.frame.fwd)
    rate = sim.manual_turn(s)
    assert abs(shown - rate * 0.0625) < 0.05
    assert abs(later - rate * 0.08) < 0.05      # stopped when the release arrived
    assert abs(after - rate * 0.08) < 0.05
    assert shown <= later <= after + 1e-9


def test_views_say_which_input_they_reflect():
    sim, pid, s = flying()
    sim.set_input(pid, 9, Controls.PITCH_UP, at=0.0225)
    v = sim.view_msg(pid, 0.0625)
    assert v.in_seq == 9 and abs(v.in_age - 40) <= 1
    sim.step()
    v = sim.view_msg(pid)
    assert v.in_seq == 9 and abs(v.in_age - 78) <= 1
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
    the release reached it 50 ms late or 50 ms early."""
    for release_at in (0.0, 0.05, 0.08):                # server held 250, 300, 330 ms
        sim, pid, s = flying()
        fwd0, rate = s.frame.fwd, sim.manual_turn(s)
        hold(sim, pid, s, 1000, 1300, 0.05, 3, release_at)
        assert abs(yaw_deg(fwd0, s.frame.fwd) - rate * 0.3) < 0.05, release_at


def test_a_client_cannot_claim_extra_turning():
    sim, pid, s = flying()
    fwd0, rate = s.frame.fwd, sim.manual_turn(s)
    hold(sim, pid, s, 1000, 3000, 0.0, 1, 0.0)          # "held 2 s", really 0.1 s
    assert yaw_deg(fwd0, s.frame.fwd) <= rate * (0.1 + S.LEAD_AHEAD) + 0.05


def test_views_count_the_time_the_controls_were_applied():
    sim, pid, s = flying()
    sim.set_input(pid, 1, 0, 0, at=0.0)
    sim.set_input(pid, 2, Controls.YAW_RIGHT, 40, at=0.09)   # arrived late in the interval
    assert sim.view_msg(pid, 0.0).in_age == 0           # (a view due earlier, drawn late)
    sim.step()
    assert abs(sim.view_msg(pid, 0.0625).in_age - 72) <= 1   # 10 ms + 62.5 ms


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
