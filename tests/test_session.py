"""End-to-end tests: real TCP server, fake client (protocol 1.3)."""
import asyncio
import struct

import pytest

from expance_server import protocol as P
from expance_server import session as SS
from expance_server import ships as SH
from expance_server import vec as V
from expance_server.galaxy import HOME
from expance_server.protocol import Action, ContactKind, Controls, EventKind, StatusFlags
from expance_server.session import GameServer

FAST = 0.01   # tick interval for tests (6.25x real time)
HOSTILE = ContactKind.HOSTILE


def wire(d):
    return P.WireDesign(int(d.frame), tuple(tuple(int(p) for p in r) for r in d.slots))


PATROL = wire(SH.TEMPLATES[0].design)
COURIER = wire(SH.TEMPLATES[2].design)
WARDEN = wire(SH.TEMPLATES[3].design)


class Client:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.dec = P.FrameDecoder()
        self.queue: list[P.Message] = []
        self.auto_ack = True

    @classmethod
    async def connect(cls, port):
        r, w = await asyncio.open_connection("127.0.0.1", port)
        return cls(r, w)

    def send(self, msg):
        self.writer.write(P.encode(msg))

    def send_raw(self, data):
        self.writer.write(data)

    async def recv(self, timeout=2.0):
        while not self.queue:
            data = await asyncio.wait_for(self.reader.read(4096), timeout)
            if not data:
                raise EOFError
            for t, p in self.dec.feed(data):
                m = P.decode(t, p)
                if isinstance(m, P.View) and self.auto_ack:
                    self.send(P.ViewAck(m.tick))
                self.queue.append(m)
        return self.queue.pop(0)

    async def until(self, pred, timeout=5.0):
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        seen = []
        while True:
            m = await self.recv(max(0.01, end - loop.time()))
            seen.append(m)
            if pred(m):
                return m, seen

    async def closed(self, timeout=5.0):
        """True if the server closes the connection (EOF) within timeout.
        Longer than the server's CLOSE_TIMEOUT (2 s): a close that has to
        wait out a flush and then abort still counts as closed."""
        try:
            while True:
                await self.recv(timeout)
        except (EOFError, ConnectionResetError, BrokenPipeError):
            # a reset is a close too: acks still in flight when the server
            # hangs up make its kernel answer with RST instead of FIN (and
            # an auto-ack written after that surfaces as a broken pipe)
            return True
        except (ConnectionError, asyncio.TimeoutError):
            return False

    async def join(self, name="Tester"):
        """HELLO -> WELCOME, PALETTE, PARTS..., FRAMES, TEMPLATES (the
        PALETTE is checked and dropped; the PARTS frames are checked for
        order and merged into one)."""
        self.send(P.Hello(P.PROTO_MAJOR, P.PROTO_MINOR, name))
        w = await self.recv()
        if not isinstance(w, P.Welcome):
            return [w] + [await self.recv() for _ in range(4)]
        pal = await self.recv()
        assert isinstance(pal, P.Palette) and len(pal.rgb) == 3 * P.ART_COLORS
        rows = []
        while True:
            m = await self.recv()
            assert isinstance(m, P.Parts) and m.first == len(rows) and m.parts
            rows += m.parts
            if len(rows) >= m.total:
                assert len(rows) == m.total
                break
        return [w, P.Parts(rows, 0, len(rows)), await self.recv(), await self.recv()]

    async def launch(self, design=PATROL):
        self.send(P.DesignMsg(1, design))
        res, seen = await self.until(lambda m: isinstance(m, P.DesignResult))
        assert res.ok == 1, res.text
        ev, more = await self.until(lambda m: isinstance(m, P.Event)
                                    and m.kind == EventKind.LAUNCHED)
        return seen + more

    async def play(self, name="Tester", design=PATROL):
        w = (await self.join(name))[0]
        await self.launch(design)
        return w

    def close(self):
        self.writer.close()


def run(coro_fn, **kw):
    async def main():
        server = GameServer(seed=7470, tick_interval=FAST, **kw)
        port = await server.start("127.0.0.1", 0)
        try:
            await coro_fn(server, port)
        finally:
            await server.stop()
    asyncio.run(main())


def clear_vex(sim):
    for sid in [i for i, s in sim.ships.items() if s.kind == HOSTILE]:
        del sim.ships[sid]


# ---------------------------------------------------------------------------

def test_join_shipyard_launch_sequence():
    async def t(server, port):
        c = await Client.connect(port)
        w, parts, frames, temps = await c.join("Kai")
        assert isinstance(w, P.Welcome) and (w.major, w.minor) == P.PROTO_VERSION
        assert w.tick_rate == P.TICK_RATE == 16 and not w.flags & P.WelcomeFlags.HAS_DESIGN
        assert isinstance(parts, P.Parts) and \
            len(parts.parts) == len(SH.PARTS) - len(SH.BLUEPRINTS & set(SH.PARTS))
        assert isinstance(frames, P.Frames) and frames.credits == SH.START_CREDITS
        assert all(f.id != SH.FrameId.VEX_RAIDER for f in frames.frames)
        assert isinstance(temps, P.Templates) and temps.current is None
        assert [t.name for t in temps.templates] == [t.name for t in SH.TEMPLATES]
        # in the shipyard: no flight traffic at all
        with pytest.raises(asyncio.TimeoutError):
            await c.recv(0.2)
        seen = await c.launch()
        seen += (await c.until(lambda m: isinstance(m, P.View)))[1]
        kinds = [type(m) for m in seen]
        assert P.Sector in kinds and P.Status in kinds
        assert any(isinstance(m, P.Msg) and m.channel == P.Channel.MISSION for m in seen)
        st = next(m for m in seen if isinstance(m, P.Status))
        assert st.id == w.player_id and st.hull == 100 and len(st.weapons) == 2
        price = SH.derive(SH.TEMPLATES[0].design).price
        assert st.credits == SH.START_CREDITS - price
        await c.until(lambda m: isinstance(m, P.Contacts))
        c.send(P.Bye())
        assert await c.closed()
        await asyncio.sleep(0.05)
        assert server.player_count() == 0 and w.player_id not in server.sim.ships
    run(t)


def test_design_check_and_refit_refused_after_launch():
    async def t(server, port):
        c = await Client.connect(port)
        await c.join()
        bad = P.WireDesign(SH.FrameId.SKIFF, ((0, 0), (0, 0), (0, 0), (0, 0), (0,), (0,)))
        c.send(P.DesignMsg(0, bad))
        r, _ = await c.until(lambda m: isinstance(m, P.DesignResult))
        assert r.ok == 0 and "bridge" in r.text and r.mass > 0      # stats still filled
        c.send(P.DesignMsg(0, P.WireDesign(99, ((),) * 6)))
        r, _ = await c.until(lambda m: isinstance(m, P.DesignResult))
        assert r.ok == 0 and r.mass == 0
        c.send(P.DesignMsg(0, WARDEN))
        r, _ = await c.until(lambda m: isinstance(m, P.DesignResult))
        assert r.ok == 1 and r.text.startswith("Design OK") and r.rockets == 8
        assert r.hold_kg == SH.HOLD_KG
        assert r.price == r.charge == SH.derive(SH.TEMPLATES[3].design).price
        assert r.credits == SH.START_CREDITS and r.shields > 0 and r.gen > 0
        await c.launch()
        c.send(P.DesignMsg(1, WARDEN))
        r, _ = await c.until(lambda m: isinstance(m, P.DesignResult))
        assert r.ok == 0 and "Dock" in r.text                     # in flight: no refit
    run(t)


def test_refit_while_docked():
    async def t(server, port):
        c = await Client.connect(port)
        await c.play("Refit", PATROL)
        sim = server.sim
        clear_vex(sim)
        s = next(x for x in sim.ships.values() if x.name == "Refit")
        info, idx, station = sim.galaxy.nearest_station(s.sx, s.sy)
        s.pos = V.add(sim.body_pos(info, idx), (station.radius + 100, 0, 0))
        s.vel, s.set_speed = V.ZERO, 0.0
        c.send(P.ActionMsg(Action.DOCK_ORBIT))
        await c.until(lambda m: isinstance(m, P.Event) and m.kind == EventKind.DOCKED)
        c.send(P.DesignMsg(0, WARDEN))
        r, _ = await c.until(lambda m: isinstance(m, P.DesignResult))
        assert r.ok == 1 and r.charge > 0
        c.send(P.DesignMsg(1, WARDEN))
        r, _ = await c.until(lambda m: isinstance(m, P.DesignResult))
        assert r.ok == 1 and "Refitted" in r.text
        new = sim.ships[s.id]
        assert new is not s and new.docked == idx
        assert V.dist(new.pos, s.pos) < 1e5      # (a tick may have passed: the station moves)
        assert new.design == SH.TEMPLATES[3].design
        assert server.store.get("Refit") == SH.TEMPLATES[3].design
        st, _ = await c.until(lambda m: isinstance(m, P.Status) and m.credits == r.credits)
        assert st.flags & StatusFlags.DOCKED
    run(t)


def test_hardpoint_resends_the_saved_design():
    """A hardpoint fitted mid-game changes the design: the client gets the
    new one (TEMPLATES) so its shipyard shows the new slot."""
    from expance_server import workshop as WS
    from expance_server.ships import ItemId

    async def t(server, port):
        c = await Client.connect(port)
        await c.play("Bay", PATROL)
        sim = server.sim
        clear_vex(sim)
        s = next(x for x in sim.ships.values() if x.name == "Bay")
        info, idx, station = sim.galaxy.nearest_station(s.sx, s.sy)
        s.pos = V.add(sim.body_pos(info, idx), (station.radius + 100, 0, 0))
        s.vel, s.set_speed = V.ZERO, 0.0
        c.send(P.ActionMsg(Action.DOCK_ORBIT))
        await c.until(lambda m: isinstance(m, P.Event) and m.kind == EventKind.DOCKED)
        top = 4                                       # dorsal
        rows = len(s.design.slots[top])
        s.cargo[ItemId.HARDPOINT_KIT] = 1
        s.cargo[SH.ALLOYS[s.design.hull_alloy].item] = SH.slot_plates(s.design.frame)
        assert sim.systems(s.id, WS.OP_HARDPOINT, top).slot_jobs == 1
        sim.players[s.id].jobs[0].done = WS.HARDPOINT_S        # nearly finished
        m, _ = await c.until(lambda m: isinstance(m, P.Templates) and m.current is not None)
        assert len(m.current.slots[top]) == rows + 1 and m.current.slots[top][-1] == 0
        assert len(server.store.get("Bay").slots[top]) == rows + 1
    run(t)


@pytest.mark.parametrize("restart", [False, True])
def test_the_shipyard_shows_what_the_workshop_finished_while_away(tmp_path, restart):
    """Signed off at a dock: at the next sign-in the finished upgrade is in the
    design the shipyard offers, launching it is free, and the rest goes on."""
    from expance_server import workshop as WS
    kept = {}

    async def first(server, port):
        a = await Client.connect(port)
        await a.play("Kai", PATROL)
        sim = server.sim
        clear_vex(sim)
        s = next(x for x in sim.ships.values() if x.name == "Kai")
        s.docked = sim.galaxy.nearest_station(s.sx, s.sy)[1]
        sim.players[s.id].credits = 50_000
        rows = [(int(x), i, p) for x, i, p in s.design.parts() if p.tech and p.tech.upgrades][:2]
        for sec, i, p in rows:
            sim.systems(s.id, WS.OP_UPGRADE, sec, i, next(iter(p.tech.upgrades)))
        jobs = sim.players[s.id].jobs
        assert len(jobs) == 2
        if restart:                                  # no goodbye: the tick's own save counts
            await a.until(lambda m: isinstance(m, P.Status) and m.credits < 50_000)
            assert len(server.store.ship("Kai")["work"]["jobs"]) == 2
        a.send(P.Bye())
        assert await a.closed()
        while server.player_count():
            await asyncio.sleep(0.01)
        kept.update(job=jobs[0], credits=server.store.credits("Kai"))
        if not restart:
            await second(server, port)

    async def second(server, port):
        job, now = kept["job"], server.sim.book.now()
        server.sim.book.clock = lambda: now + job.need / WS.STATION_SPEEDUP + 0.5
        b = await Client.connect(port)
        _, _, frames, temps = await b.join("Kai")
        d = server.store.get("Kai")
        assert d.levels(job.section, job.slot) == {job.alloy: 1}
        assert len(server.store.ship("Kai")["work"]["jobs"]) == 1
        assert frames.credits == kept["credits"]
        b.send(P.DesignMsg(1, temps.current))
        r, _ = await b.until(lambda m: isinstance(m, P.DesignResult))
        assert r.ok and r.charge == 0
        await b.until(lambda m: isinstance(m, P.Msg) and "while you were away" in m.text)
        pid, me = next((i, p) for i, p in server.sim.players.items() if p.name == "Kai")
        assert len(me.jobs) == 1 and server.sim.ships[pid].design == d
    run(first, data_dir=str(tmp_path))
    if restart:
        run(second, data_dir=str(tmp_path))


def test_saved_design_offered_on_rejoin(tmp_path):
    async def t(server, port):
        a = await Client.connect(port)
        await a.play("Kai", WARDEN)
        a.send(P.Bye())
        assert await a.closed()
        while server.player_count():
            await asyncio.sleep(0.01)
        b = await Client.connect(port)
        w, _, frames, temps = await b.join("KAI")
        assert w.flags & P.WelcomeFlags.HAS_DESIGN and temps.current == WARDEN
        left = SH.START_CREDITS - SH.derive(SH.TEMPLATES[3].design).price
        assert frames.credits == left
        # relaunching the same design is free
        b.send(P.DesignMsg(0, WARDEN))
        r, _ = await b.until(lambda m: isinstance(m, P.DesignResult))
        assert r.ok and r.charge == 0 and r.credits == left
    run(t, data_dir=str(tmp_path))


def test_fresh_pilots_start_over_on_rejoin(tmp_path):
    async def t(server, port):
        a = await Client.connect(port)
        await a.play("Kai", WARDEN)
        a.send(P.Bye())
        assert await a.closed()
        while server.player_count():
            await asyncio.sleep(0.01)
        b = await Client.connect(port)
        w, _, frames, _ = await b.join("KAI")
        assert not w.flags & P.WelcomeFlags.HAS_DESIGN
        assert frames.credits == SH.START_CREDITS
    run(t, data_dir=str(tmp_path), fresh_pilots=True)
    assert (tmp_path / "designs.json").is_file()


def test_credits_charge_and_refund(tmp_path):
    async def t(server, port):
        server.store.put("Poor", credits=500)
        c = await Client.connect(port)
        _, _, frames, _ = await c.join("Poor")
        assert frames.credits == 500
        c.send(P.DesignMsg(1, PATROL))
        r, _ = await c.until(lambda m: isinstance(m, P.DesignResult))
        assert r.ok == 0 and "more credits" in r.text and r.credits == 500
        assert server.player_count() == 1
        # a saved Warden refitted down to a Patrol: refund of half the difference
        server.store.put("Rich", SH.TEMPLATES[3].design, 1000)
        d = await Client.connect(port)
        await d.join("Rich")
        d.send(P.DesignMsg(1, PATROL))
        r, _ = await d.until(lambda m: isinstance(m, P.DesignResult))
        assert r.ok == 1 and r.charge < 0 and "Refunded" in r.text
        assert r.credits == 1000 - r.charge
        assert server.store.credits("Rich") == r.credits
    run(t, data_dir=str(tmp_path))


def test_flight_messages_ignored_in_shipyard():
    async def t(server, port):
        c = await Client.connect(port)
        w = (await c.join())[0]
        c.send(P.Input(1, Controls.FIRE | Controls.YAW_LEFT))
        c.send(P.ActionMsg(Action.SPEED_UP))
        c.send(P.PowerSet(P.System.SENSORS, 3))
        c.send(P.Course(1, 1, 0xFF))
        c.send(P.Scan())
        c.send(P.ViewAck(5))
        c.send(P.Ping(3))
        m, seen = await c.until(lambda m: isinstance(m, P.Pong))
        assert m.token == 3 and seen == [m]
        assert w.player_id not in server.sim.ships
    run(t)


def test_ping_pong_before_and_after_welcome():
    async def t(server, port):
        c = await Client.connect(port)
        c.send(P.Ping(0x4242))
        assert await c.recv() == P.Pong(0x4242)
        await c.play()
        c.send(P.Ping(7))
        m, _ = await c.until(lambda m: isinstance(m, P.Pong))
        assert m.token == 7
    run(t)


@pytest.mark.parametrize("hello,reason", [
    (P.Hello(2, 0, "Kai"), P.RejectReason.BAD_VERSION),
    (P.Hello(1, P.PROTO_MINOR - 1, "Kai"), P.RejectReason.BAD_VERSION),   # old revision
    (P.Hello(1, P.PROTO_MINOR + 1, "Kai"), P.RejectReason.BAD_VERSION),   # newer revision
    (P.Hello(name=""), P.RejectReason.BAD_NAME),
    (P.Hello(name="x" * 17), P.RejectReason.BAD_NAME),
    (P.Hello(name=" Kai"), P.RejectReason.BAD_NAME),
])
def test_reject_reasons(hello, reason):
    async def t(server, port):
        c = await Client.connect(port)
        c.send(hello)
        m = await c.recv()
        assert isinstance(m, P.Reject) and m.reason == reason
        if reason == P.RejectReason.BAD_VERSION:
            assert f"{P.PROTO_MAJOR}.{P.PROTO_MINOR}" in m.text
        assert await c.closed()
    run(t)


def test_reject_nonprintable_name():
    async def t(server, port):
        c = await Client.connect(port)
        payload = bytes([P.PROTO_MAJOR, P.PROTO_MINOR, 3]) + b"a\x01b" + bytes(3)
        c.send_raw(P.encode_frame(0x01, payload))
        m = await c.recv()
        assert m == P.Reject(P.RejectReason.BAD_NAME, m.text)
    run(t)


def test_reject_name_in_use_and_full():
    async def t(server, port):
        a = await Client.connect(port)
        await a.join("Kai")
        b = await Client.connect(port)
        b.send(P.Hello(name="kai"))
        assert (await b.recv()).reason == P.RejectReason.NAME_IN_USE
        c = await Client.connect(port)
        c.send(P.Hello(name="Other"))
        assert (await c.recv()).reason == P.RejectReason.SERVER_FULL
        assert await c.closed()
    run(t, max_players=1)


@pytest.mark.parametrize("raw", [
    b"\x00\x00\x01",                      # length 0
    b"\x01\x04" + b"\x01" * 1025,         # length 1025
    b"\x01\x00\x7e",                      # unknown type before WELCOME
    b"\x01\x00\x01",                      # truncated HELLO
    b"\x01\x00\x96",                      # server->client type before WELCOME
])
def test_malformed_closes(raw):
    async def t(server, port):
        c = await Client.connect(port)
        c.send_raw(raw)
        assert await c.closed()
    run(t)


def test_unknown_type_after_welcome_skipped():
    async def t(server, port):
        c = await Client.connect(port)
        await c.join()
        c.send_raw(P.encode_frame(0x7E, b"future"))
        c.send_raw(P.encode_frame(0x96, b""))   # server->client type, skipped
        c.send(P.Ping(9))
        m, _ = await c.until(lambda m: isinstance(m, P.Pong))
        assert m.token == 9
    run(t)


@pytest.mark.parametrize("frame", [
    P.encode_frame(0x10, b"\x01"),                   # INPUT missing controls
    P.encode_frame(0x14, b"\x01"),                   # VIEW_ACK missing a byte
    P.encode_frame(0x20, b"\x01\x01\x05"),            # DESIGN with 5 slots
    P.encode_frame(0x15, b"\x01"),                   # POWER_SET missing the level
    P.encode_frame(0x16, b"\x01\x02"),               # COURSE missing the body
    P.encode_frame(0x21, b"\x00\x41\x00"),           # ASSET with 65 vertices
    P.encode_frame(0x22, b"\x02\x00\x01"),           # ASSET_MANIFEST truncated
])
def test_malformed_known_type_after_welcome_closes(frame):
    async def t(server, port):
        c = await Client.connect(port)
        await c.join()
        c.send_raw(frame)
        assert await c.closed()
    run(t)


def test_speed_actions_move_ship():
    async def t(server, port):
        c = await Client.connect(port)
        w = await c.play()
        me = server.sim.ships[w.player_id]
        p0 = me.pos
        for _ in range(3):
            c.send(P.ActionMsg(Action.SPEED_UP))
        st, _ = await c.until(lambda m: isinstance(m, P.Status) and m.speed >= 45)
        assert st.set_speed == 50
        assert V.dist(me.pos, p0) > 10
        c.send(P.ActionMsg(Action.ALL_STOP))
        st, _ = await c.until(lambda m: isinstance(m, P.Status) and m.set_speed == 0)
    run(t)


def test_actions_camera_target_weapon():
    async def t(server, port):
        c = await Client.connect(port)
        w = await c.play()
        me = server.sim.ships[w.player_id]
        c.send(P.ActionMsg(Action.TOGGLE_CAMERA))
        st, _ = await c.until(lambda m: isinstance(m, P.Status)
                              and not m.flags & StatusFlags.THIRD_PERSON)
        v, _ = await c.until(lambda m: isinstance(m, P.View))
        assert not v.flags & 0x01
        c.send(P.ActionMsg(Action.NEXT_WEAPON))
        st, _ = await c.until(lambda m: isinstance(m, P.Status) and m.weapon_sel == 1)
        assert st.weapons[1].part == SH.PartId.ROCKET_POD
        server.sim.spawn_vex(me.sx, me.sy, V.add(me.pos, V.mul(me.frame.fwd, 2000.0)))
        c.send(P.ActionMsg(Action.ENGAGE))
        st, _ = await c.until(lambda m: isinstance(m, P.Status) and m.target_id)
        assert 1900 <= st.target_range <= 2100 and st.target_hull == 100
    run(t)


def test_view_flow_control():
    """Without VIEW_ACK at most two VIEWs are in flight (plus one forced per
    second); with acks a VIEW arrives every tick."""
    async def t(server, port):
        c = await Client.connect(port)
        await c.play()
        loop = asyncio.get_running_loop()

        async def count(seconds):
            n, end = 0, loop.time() + seconds
            while loop.time() < end:
                try:
                    m = await c.recv(0.05)
                except asyncio.TimeoutError:
                    continue
                n += isinstance(m, P.View)
            return n

        c.auto_ack = False
        await count(0.2)                           # drain what was in flight
        assert await count(0.3) <= 2 + 3          # 30 ticks: window + forced
        c.auto_ack = True
        c.send(P.ViewAck(0xFFFF))                  # unknown tick: ignored
        c.send(P.ViewAck(server.sessions.copy().pop().views_unacked[-1]))
        assert await count(0.3) >= 15
    run(t)


def test_warp_flow():
    async def t(server, port):
        c = await Client.connect(port)
        await c.play(design=COURIER)
        _clear_of_wells(server)             # (no warp in the planet's gravity well)
        c.send(P.ActionMsg(Action.WARP))
        ev, _ = await c.until(lambda m: isinstance(m, P.Event)
                              and m.kind == EventKind.WARP_ENGAGED)
        assert ev.a == 10                   # from the lowest factor
        for _ in range(5):
            c.send(P.ActionMsg(Action.SPEED_UP))
        st, _ = await c.until(lambda m: isinstance(m, P.Status)
                              and m.flags & StatusFlags.WARPING and m.speed > 2 * SH.C)
        assert st.warp_max == 30
        c.send(P.ActionMsg(Action.WARP))
        ev, _ = await c.until(lambda m: isinstance(m, P.Event)
                              and m.kind == EventKind.WARP_DROPPED)
        assert ev.a == P.WarpDrop.PILOT
    run(t)


def test_warp_refused_message():
    async def t(server, port):
        c = await Client.connect(port)
        w = await c.play()
        server.sim.ships[w.player_id].docked = 0
        c.send(P.ActionMsg(Action.WARP))
        m, _ = await c.until(lambda m: isinstance(m, P.Msg) and m.channel == P.Channel.SYSTEM
                             and "Warp" in m.text)
        assert "docked" in m.text
    run(t)


def test_power_messages_and_power_set():
    async def t(server, port):
        c = await Client.connect(port)
        await c.play()
        pw, _ = await c.until(lambda m: isinstance(m, P.Power))
        assert pw.gen_max == 120 and len(pw.systems) == 7
        assert pw.systems[P.System.SENSORS].level == 10
        c.send(P.PowerSet(P.System.SENSORS, 4))
        c.send(P.PowerSet(P.System.LIFE, 0))       # refused quietly
        c.send(P.PowerSet(9, 3))                    # no such system: ignored
        pw, _ = await c.until(lambda m: isinstance(m, P.Power)
                              and m.systems[P.System.SENSORS].level == 4)
        assert pw.systems[P.System.LIFE].level == 10
    run(t)


def test_course_sets_autopilot():
    async def t(server, port):
        c = await Client.connect(port)
        w = await c.play()
        c.send(P.Course(128, 128, 3))            # the far planet
        m, _ = await c.until(lambda m: isinstance(m, P.Msg) and "Course set" in m.text)
        st, _ = await c.until(lambda m: isinstance(m, P.Status) and m.flags & StatusFlags.COURSE)
        c.send(P.Course(128, 128, 250))
        m, _ = await c.until(lambda m: isinstance(m, P.Msg) and "refused" in m.text)
        c.send(P.ActionMsg(Action.CANCEL_COURSE))
        await c.until(lambda m: isinstance(m, P.Status) and not m.flags & StatusFlags.COURSE)
    run(t)


TETRA = P.WireModel([(40, 0, 0), (-20, 30, 0), (-20, -30, 0), (-20, 0, 25)],
                    [(0, 1, 0, 0), (0, 2, 0, 0), (0, 3, 4, 0), (1, 2, 1, 0),
                     (1, 3, 1, 5), (2, 3, 1, 0)])


def value(model: P.WireModel) -> bytes:
    w = P.Writer()
    model.write(w)
    return bytes(w.buf)


def test_asset_upload_before_launch():
    async def t(server, port):
        c = await Client.connect(port)
        w = (await c.join())[0]
        c.send(P.AssetManifest([(P.AssetTag.SHIP, P.AssetFormat.MODEL), (1, P.AssetFormat.TEXTURE)]))
        for m in P.Asset.chunks(P.AssetTag.SHIP, value(TETRA)):
            c.send(m)
        r, _ = await c.until(lambda m: isinstance(m, P.AssetResult))
        assert (r.tag, r.ok) == (0, 1)
        # a 64 x 64 texture takes five chunks; scenery tags get one refusal
        tex = bytes([P.AssetFormat.TEXTURE, 64, 64]) + bytes(range(16)) * 256
        chunks = P.Asset.chunks(1, tex)
        assert len(chunks) == 5
        for m in chunks:
            c.send(m)
        r, seen = await c.until(lambda m: isinstance(m, P.AssetResult))
        assert (r.tag, r.ok) == (1, 0) and "only your ship" in r.text
        for m in P.Asset.chunks(P.AssetTag.SHIP, value(P.WireModel([(0, 0, 0)], [(0, 3, 0, 0)]))):
            c.send(m)
        r, _ = await c.until(lambda m: isinstance(m, P.AssetResult))
        assert (r.tag, r.ok) == (P.AssetTag.SHIP, 0) and "rejected" in r.text
        st = server.sim.players[w.player_id]
        assert st.model(P.AssetTag.SHIP) is not None and st.textures == {}
        await c.launch()
        await c.until(lambda m: isinstance(m, P.View))
    run(t)


def test_custom_assets_notice_names_the_policy_page():
    async def t(server, port):
        c = await Client.connect(port)
        await c.join()
        c.send(P.AssetManifest([(P.AssetTag.SHIP, P.AssetFormat.MODEL)]))
        n, _ = await c.until(lambda m: isinstance(m, P.Notice))
        assert n.title == "Your custom assets"
        assert "http://play.example.net/assets" in n.text and len(n.text) <= P.MAX_NOTICE
        assert n.text.startswith("Players near you see your custom ship")
    run(t, site_url="http://play.example.net/")


def test_repeat_infringer_gets_suspension_notice(tmp_path):
    from expance_server.policy import AssetPolicy
    AssetPolicy(tmp_path / "asset_policy.json").suspend("Pirate", "test")

    async def t(server, port):
        c = await Client.connect(port)
        await c.join("Pirate")
        c.send(P.AssetManifest([(P.AssetTag.SHIP, P.AssetFormat.MODEL)]))
        n, _ = await c.until(lambda m: isinstance(m, P.Notice))
        assert n.title == "Custom assets disabled" and "repeat-infringer" in n.text
        for m in P.Asset.chunks(P.AssetTag.SHIP, value(TETRA)):
            c.send(m)
        r, _ = await c.until(lambda m: isinstance(m, P.AssetResult))
        assert r.ok == 0 and "disabled" in r.text
    run(t, data_dir=str(tmp_path))


def test_scan():
    async def t(server, port):
        c = await Client.connect(port)
        await c.play()
        c.send(P.Scan())
        m, _ = await c.until(lambda m: isinstance(m, P.LongScan))
        assert [(e.sx, e.sy) for e in m.entries] == [HOME]       # where it has been
    run(t)


def test_combat_kills_vex():
    async def t(server, port):
        sim = server.sim
        clear_vex(sim)
        c = await Client.connect(port)
        w = await c.play()
        me = sim.ships[w.player_id]
        me.pos = V.add(me.pos, V.mul(me.frame.up, 50_000.0))   # out of the no-combat zone
        vex = sim.spawn_vex(me.sx, me.sy, V.add(me.pos, V.mul(me.frame.fwd, 500.0)))
        for sec in vex.hull.sections:          # nearly dead already
            sec.armor = 0
            sec.structure = 1
        vex.hull.keel = 1
        sim.players[w.player_id].mission = None
        c.send(P.Input(1, Controls.FIRE))
        ev, seen = await c.until(lambda m: isinstance(m, P.Event)
                                 and m.kind == EventKind.DESTROYED and m.a == vex.id,
                                 timeout=10)
        assert ev.b == w.player_id
        assert any(isinstance(m, P.Event) and m.kind == EventKind.HIT and m.a == vex.id
                   for m in seen)
        assert vex.id not in sim.ships
        c.send(P.Input(2, 0))
    run(t)


def test_two_players_on_each_others_radar():
    async def t(server, port):
        a = await Client.connect(port)
        wa = await a.play("A")
        b = await Client.connect(port)
        wb = await b.play("B")
        m, _ = await a.until(lambda m: isinstance(m, P.Contacts)
                             and any(x.id == wb.player_id for x in m.contacts))
        x = next(x for x in m.contacts if x.id == wb.player_id)
        assert x.kind == ContactKind.PLAYER and x.hull == 100
        assert wa.player_id not in [x.id for x in m.contacts]
    run(t)


def test_idle_timeout():
    async def t(server, port):
        c = await Client.connect(port)
        await c.join()
        assert await c.closed(timeout=3)
    run(t, idle_timeout=0.3)


def test_idle_timeout_in_warp_says_what_went_quiet(caplog):
    """A pilot dropped for silence mid-warp: the log line tells a dead peer
    from a stalled uplink (views still going out, the ship's state)."""
    async def t(server, port):
        c = await Client.connect(port)
        await c.play(design=COURIER)
        _clear_of_wells(server)
        c.send(P.ActionMsg(Action.WARP))
        await c.until(lambda m: isinstance(m, P.Event) and m.kind == EventKind.WARP_ENGAGED)
        c.auto_ack = False               # an uplink gone quiet: not even VIEW_ACKs
        assert await c.closed(timeout=3)
    with caplog.at_level("INFO", logger="expance.session"):
        run(t, idle_timeout=1.0)
    line = next(r.getMessage() for r in caplog.records if "idle timeout" in r.getMessage())
    assert "in warp" in line and "unacked views" in line and "send backlog" in line


def test_keepalive_prevents_idle_drop():
    async def t(server, port):
        c = await Client.connect(port)
        await c.join()
        for i in range(6):
            await asyncio.sleep(0.1)
            c.send(P.Ping(i))
        assert not c.writer.is_closing()
        c.send(P.Ping(100))
        await c.until(lambda m: isinstance(m, P.Pong) and m.token == 100)
    run(t, idle_timeout=0.3)


def test_rate_limit():
    async def t(server, port):
        c = await Client.connect(port)
        await c.join()
        c.send_raw(b"".join(P.encode(P.Input(i & 0xFF, 0)) for i in range(SS.RATE_BURST + 20)))
        assert await c.closed()
    run(t)


def test_status_rate():
    """STATUS arrives at least once a second even with no change."""
    async def t(server, port):
        c = await Client.connect(port)
        await c.play()
        n = 0
        loop = asyncio.get_running_loop()
        end = loop.time() + 0.8           # = 80 ticks at FAST: 5 game seconds
        while loop.time() < end:
            try:
                m = await c.recv(0.1)
            except asyncio.TimeoutError:
                continue
            n += isinstance(m, P.Status)
        assert n >= 4
    run(t)


# ---- robustness against hostile / broken clients ---------------------------

def test_handshake_timeout_despite_pings():
    """PINGs alone must not keep a connection that never sends HELLO."""
    async def t(server, port):
        c = await Client.connect(port)
        loop = asyncio.get_running_loop()
        end = loop.time() + 2.0
        while loop.time() < end and not c.writer.is_closing():
            c.send(P.Ping(1))
            try:
                await c.recv(0.1)
            except asyncio.TimeoutError:
                pass
            except (EOFError, ConnectionError):
                break
        else:
            pytest.fail("server kept a HELLO-less connection open")
        assert server.pending_count() == 0
    run(t, handshake_timeout=0.4, idle_timeout=5.0)


def test_partial_frame_trickle_is_idle():
    """Slowloris: bytes that never complete a frame do not count as activity."""
    async def t(server, port):
        c = await Client.connect(port)
        await c.join()
        c.send_raw(struct.pack("<HB", 1000, MsgType_INPUT))
        loop = asyncio.get_running_loop()
        end = loop.time() + 3.0
        dropped = False
        while loop.time() < end:
            try:
                c.send_raw(b"\x00")
                await c.recv(0.1)
            except asyncio.TimeoutError:
                pass
            except (EOFError, ConnectionError):
                dropped = True
                break
        assert dropped
        await asyncio.sleep(0.05)
        assert server.player_count() == 0
    run(t, idle_timeout=0.4)


MsgType_INPUT = int(P.MsgType.INPUT)


def test_pending_connection_cap():
    async def t(server, port):
        a = await Client.connect(port)
        b = await Client.connect(port)
        await asyncio.sleep(0.05)
        x = await Client.connect(port)
        assert await x.closed(timeout=1)          # over the cap: refused
        welcome = (await a.join("Alpha"))[0]      # pending ones still work
        assert isinstance(welcome, P.Welcome)
        b.close()
    run(t, max_pending=2)


def test_write_overflow_aborts_and_frees_session(monkeypatch):
    """A peer that cannot keep up is aborted, not closed gracefully (which
    would wait forever for the buffer to drain), and the session goes away."""
    monkeypatch.setattr(SS, "MAX_WRITE_BUFFER", -1)   # every send overflows

    async def t(server, port):
        c = await Client.connect(port)
        c.send(P.Hello(name="Slow"))
        loop = asyncio.get_running_loop()
        end = loop.time() + 1.0
        while server.sessions and loop.time() < end:
            await asyncio.sleep(0.02)
        assert not server.sessions
        assert server.player_count() == 0
    run(t)


def test_tick_failure_isolated_to_one_session():
    async def t(server, port):
        a = await Client.connect(port)
        b = await Client.connect(port)
        await a.play("Alpha")
        await b.play("Bravo")
        bad = next(s for s in server.sessions if s.name == "Alpha")

        def boom():
            raise ValueError("encode failure")
        bad.on_tick = boom
        assert await a.closed(timeout=2)
        m, _ = await b.until(lambda m: isinstance(m, P.View))
        assert m.prims
    run(t)


def test_invalid_motd_refused():
    with pytest.raises(ValueError):
        GameServer(motd="café")
    with pytest.raises(ValueError):
        GameServer(motd="x" * 256)


def test_trade_answers_with_market_and_cargo_is_saved(tmp_path):
    async def t(server, port):
        c = await Client.connect(port)
        w = await c.play("Trader")
        c.send(P.Trade(1, 3))                       # in space: refused
        m, _ = await c.until(lambda x: isinstance(x, P.Market))
        assert m.station == 0xFF and "Dock" in m.text
        s = server.sim.ships[w.player_id]
        info, idx, station = server.galaxy.nearest_station(s.sx, s.sy)
        s.pos = V.add(server.sim.body_pos(info, idx), (station.radius + 100, 0.0, 0.0))
        s.vel, s.set_speed, s.course = (0.0, 0.0, 0.0), 0.0, None
        c.send(P.ActionMsg(P.Action.DOCK_ORBIT))
        await c.until(lambda x: isinstance(x, P.Event) and x.kind == EventKind.DOCKED)
        c.send(P.Trade(1, 3))
        m, _ = await c.until(lambda x: isinstance(x, P.Market) and x.text.startswith("Bought"))
        row = next(r for r in m.items if r.item == 1)
        assert m.station == idx and row.have == 3 and m.cargo_kg == 180
        await asyncio.sleep(0.1)
        assert server.store.cargo("trader") == {1: 3}
    run(t, data_dir=str(tmp_path))


def test_a_view_that_fails_to_render_skips_a_frame_not_the_player():
    async def t(server, port):
        c = await Client.connect(port)
        await c.play("Glitch")
        real = server.sim.view_msgs
        calls = {"n": 0}

        def flaky(pid, number=None):
            calls["n"] += 1
            if calls["n"] <= 3:
                raise TypeError("render bug")
            return real(pid, number)
        server.sim.view_msgs = flaky
        v, _ = await c.until(lambda m: isinstance(m, P.View) and calls["n"] > 3)  # resumed
        assert calls["n"] > 3 and server.player_count() == 1
    run(t)


def test_systems_op_is_answered_and_rebuilt_alloys_survive_a_rejoin(tmp_path):
    async def t(server, port):
        a = await Client.connect(port)
        await a.play("Kai", WARDEN)
        a.send(P.SystemsOp(0))
        m, _ = await a.until(lambda m: isinstance(m, P.Systems))
        assert m.rows and m.hull == 100
        s = next(x for x in server.sim.ships.values() if x.is_player)
        sec, i, _ = next(iter(s.design.parts()))
        s.design = s.design.with_alloy(sec, i, SH.Alloy.TITANIUM)   # as a finished rebuild
        server.sim.players[s.id].design_dirty = True
        a.send(P.Bye())
        assert await a.closed()
        while server.player_count():
            await asyncio.sleep(0.01)
        b = await Client.connect(port)
        await b.play("Kai", WARDEN)
        s = next(x for x in server.sim.ships.values() if x.is_player)
        assert s.design.alloy(sec, i) == SH.Alloy.TITANIUM
        assert s.hull.module_at(sec, i) is None or s.hull.module_at(sec, i).alloy == SH.Alloy.TITANIUM
    run(t, data_dir=str(tmp_path))


def _player_ship(server):
    return next(x for x in server.sim.ships.values() if x.is_player)


def _clear_of_wells(server):
    """Move the pilot's ship out past its planet's gravity well (where it may warp)."""
    sim = server.sim
    s = _player_ship(server)
    s.docked = None
    for _ in range(8):
        i = sim.well_at(s.sx, s.sy, s.pos)
        if i is None:
            return s
        info = sim.galaxy.sector(s.sx, s.sy)
        c = sim.body_pos(info, i)
        out = V.norm(V.sub(s.pos, c))
        s.pos = V.add(c, V.mul(out, info.wells[i] * 1.2))
        s.frame = V.Frame(out)               # facing out, not back into it
        s.ref = -2
    return s


def _rel(server, s):
    """Where s is relative to the body it moves with (Earth, as it moves on)."""
    ref = server.sim.ref_of(s)
    return V.sub(s.pos, server.sim.where(s.sx, s.sy)[ref]) if ref >= 0 else s.pos


def _damage_and_move(server):
    s = _player_ship(server)
    s.docked, s.vel = None, V.ZERO
    s.pos = V.add(s.pos, (5_000_000.0, 0.0, 0.0))
    s.ref = -2
    s.hull.sections[1].structure *= 0.5
    s.hull.keel *= 0.8
    return _rel(server, s), [x.structure for x in s.hull.sections], s.hull.keel


def test_the_ship_is_where_and_as_the_pilot_left_it(tmp_path):
    async def t(server, port):
        a = await Client.connect(port)
        await a.play("Kai", WARDEN)
        pos, hull, keel = _damage_and_move(server)
        a.send(P.Bye())
        assert await a.closed()
        while server.player_count():
            await asyncio.sleep(0.01)
        b = await Client.connect(port)
        seen = await b.play("Kai", WARDEN)
        s = _player_ship(server)
        assert V.dist(_rel(server, s), pos) < 1.0 and s.hull.keel == pytest.approx(keel)
        assert [x.structure for x in s.hull.sections] == pytest.approx(hull, abs=0.5)
        await b.until(lambda m: isinstance(m, P.Msg) and "left off" in m.text)
    run(t, data_dir=str(tmp_path))


def test_the_ship_survives_a_server_restart(tmp_path):
    async def first(server, port):
        a = await Client.connect(port)
        await a.play("Kai", WARDEN)
        first.saved = _damage_and_move(server)
        await asyncio.sleep(0.05)          # still connected when the server stops

    async def second(server, port):
        b = await Client.connect(port)
        await b.play("Kai", WARDEN)
        s = _player_ship(server)
        pos, hull, keel = first.saved
        assert V.dist(_rel(server, s), pos) < 1.0 and s.hull.keel == pytest.approx(keel)
    run(first, data_dir=str(tmp_path))
    run(second, data_dir=str(tmp_path))


def test_film_battle_action_answers_the_pilot():
    """ACTION 11 asks for the film of the battle just over; with films off
    (as here) the pilot is told so, and a recorder's offer is passed on."""
    import tempfile
    from expance_server import battles as B

    async def t(server, port):
        c = await Client.connect(port)
        await c.play("Reel", PATROL)
        c.send(P.ActionMsg(Action.FILM_BATTLE))
        m, _ = await c.until(lambda m: isinstance(m, P.Msg) and "film" in m.text)
        assert m.text == "Battle films are off on this server."
        pid = next(x.id for x in server.sim.ships.values() if x.name == "Reel")
        server.recorder = B.Recorder(tempfile.mkdtemp(), lambda p: None)
        server.recorder.notices.append((pid, B.OFFER_TEXT))
        m, _ = await c.until(lambda m: isinstance(m, P.Msg) and m.text == B.OFFER_TEXT)
        c.send(P.ActionMsg(Action.FILM_BATTLE))
        m, _ = await c.until(lambda m: isinstance(m, P.Msg) and m.text.startswith("No battle"))
        server.recorder = None
    run(t)


def test_a_slow_tick_is_logged_with_its_time(caplog):
    s = GameServer(seed=7470)                     # 16 ticks/s: 62.5 ms a tick
    caplog.set_level("WARNING", logger="expance.session")
    caplog.clear()
    s.note_tick_time(0.050, now=100.0)            # in budget: nothing
    assert not caplog.records
    s.note_tick_time(0.1234, now=100.0)
    assert caplog.records[-1].getMessage().endswith("took 123.4 ms (budget 62.5 ms)")
    s.note_tick_time(0.150, now=101.0)            # within 10 s of the last line: counted
    s.note_tick_time(0.300, now=102.0)
    assert len(caplog.records) == 1
    s.note_tick_time(0.110, now=111.0)            # then one line for all of them
    msg = caplog.records[-1].getMessage()
    assert "took 110.0 ms" in msg and "3 slow ticks in the last 11 s, the slowest 300.0 ms" in msg
