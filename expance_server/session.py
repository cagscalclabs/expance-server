"""Per-connection state machine and the game server that owns the tick loop."""
from __future__ import annotations

import asyncio
from collections import deque
import logging
import time

from . import protocol as P
from . import ships as SH
from .galaxy import Galaxy
from .protocol import RejectReason
from .sim import CONTACTS_EVERY, POWER_EVERY, Sim
from .policy import AssetPolicy
from .store import PilotStore

log = logging.getLogger("expance.session")

IDLE_TIMEOUT = 10.0          # seconds without a complete frame before drop
HANDSHAKE_TIMEOUT = 10.0     # seconds from connect to a successful HELLO
MAX_PENDING = 32             # connections allowed to sit in the handshake
CLOSE_TIMEOUT = 2.0          # seconds to wait for a socket to finish closing
RATE_BURST = 48              # frames (room for an asset upload after HELLO)
RATE_PER_SEC = 30.0          # sustained frames/s (INPUT + VIEW_ACK at 10/s + PING)
MAX_WRITE_BUFFER = 64 * 1024
VIEW_SKIP_BUFFER = 3 * 1024  # skip a VIEW frame while this much is still unsent
MAX_VIEWS_IN_FLIGHT = 2      # unacknowledged VIEWs (VIEW_ACK flow control)
VIEW_ACK_TIMEOUT = 10        # ticks without an ack before one VIEW is forced
STATUS_MIN_INTERVAL = 2      # ticks between change-driven STATUS
STATUS_MAX_INTERVAL = 10     # ticks: STATUS at least 1/s
CUSTOM_ASSETS_TITLE = "Your custom assets"
SHARED_LINE = "Players near you see your custom ship during this session."
HIDDEN_LINE = "After a copyright notice, your custom ship is shown only to you."
STOCK_ONLY_LINE = "This server is in stock-art mode: only you see your custom ship."
CUSTOM_ASSETS_NOTICE = (
    "{who} Uploads stay in server memory only and are discarded when you "
    "disconnect.\n"
    "Upload only art you have the right to use. Public recordings use "
    "default art only.\n"
    "Policy: {site}")
SUSPENDED_TITLE = "Custom assets disabled"
SUSPENDED_NOTICE = (
    "This callsign's custom assets are disabled under this server's "
    "repeat-infringer policy. You will see the default ExpanCE art.\n"
    "Policy: {site}")
NO_SITE = "see this server's website."
DEFAULT_MOTD = "Welcome to ExpanCE. Vex raiders reported near the frontier."


class TokenBucket:
    def __init__(self, burst: float, rate: float, clock=time.monotonic) -> None:
        self.cap = burst
        self.rate = rate
        self.tokens = burst
        self.clock = clock
        self.last = clock()

    def take(self) -> bool:
        now = self.clock()
        self.tokens = min(self.cap, self.tokens + (now - self.last) * self.rate)
        self.last = now
        if self.tokens < 1.0:
            return False
        self.tokens -= 1.0
        return True


class Session:
    HANDSHAKE, PLAYING, CLOSED = "handshake", "playing", "closed"

    def __init__(self, server: "GameServer", reader: asyncio.StreamReader,
                 writer: asyncio.StreamWriter) -> None:
        self.server = server
        self.reader = reader
        self.writer = writer
        self.state = self.HANDSHAKE
        self.decoder = P.FrameDecoder()
        self.bucket = TokenBucket(RATE_BURST, RATE_PER_SEC)
        self.pid: int | None = None
        self.name = ""
        self.last_status: bytes | None = None
        self.last_status_tick = -10_000
        self.launched = False
        self.notice_sent = False
        self.views_skipped = 0
        self.view_error_logged = False
        self.views_unacked: deque[int] = deque()
        self.last_view_ack = 0           # sim tick of the last ack (or forced VIEW)
        self.connected_at = time.monotonic()
        peer = writer.get_extra_info("peername")
        self.peer = f"{peer[0]}:{peer[1]}" if peer else "?"

    # ------------------------------------------------------------- output
    def send(self, msg: P.Message) -> None:
        if self.state == self.CLOSED:
            return
        self.writer.write(P.encode(msg))
        transport = self.writer.transport
        if transport is not None and transport.get_write_buffer_size() > MAX_WRITE_BUFFER:
            log.warning("%s: write buffer overflow, dropping", self.peer)
            # A peer that stopped reading will never drain the buffer, so a
            # graceful close() would never finish: abort the socket instead.
            self.close(abort=True)

    def close(self, abort: bool = False) -> None:
        if self.state == self.CLOSED:
            return
        self.state = self.CLOSED
        if self.pid is not None:
            self.server.leave(self)
        try:
            transport = self.writer.transport
            if abort and transport is not None:
                transport.abort()
            else:
                self.writer.close()
        except Exception:  # pragma: no cover
            pass

    def _deadline(self, last_frame: float) -> float:
        """Monotonic time at which this connection is dropped for silence.

        Only complete frames count as activity, so a peer trickling partial
        frames (slowloris) is still dropped; a peer that never completes
        HELLO is dropped after HANDSHAKE_TIMEOUT even if it keeps pinging.
        """
        deadline = last_frame + self.server.idle_timeout
        if self.state == self.HANDSHAKE:
            deadline = min(deadline, self.connected_at + self.server.handshake_timeout)
        return deadline

    # -------------------------------------------------------------- input
    async def run(self) -> None:
        log.debug("%s: connected", self.peer)
        last_frame = time.monotonic()
        try:
            while self.state != self.CLOSED:
                remaining = self._deadline(last_frame) - time.monotonic()
                if remaining <= 0:
                    log.info("%s: %s timeout", self.peer,
                             "handshake" if self.state == self.HANDSHAKE else "idle")
                    break
                try:
                    data = await asyncio.wait_for(self.reader.read(4096), remaining)
                except asyncio.TimeoutError:
                    continue                    # re-evaluated at the loop top
                if not data:
                    break
                try:
                    frames = self.decoder.feed(data)
                except P.ProtocolError as e:
                    log.warning("%s: %s", self.peer, e)
                    break
                if frames:
                    last_frame = time.monotonic()
                for msg_type, payload in frames:
                    if not self.bucket.take():
                        log.warning("%s: rate limit exceeded", self.peer)
                        self.close()
                        break
                    if not self.handle_frame(msg_type, payload):
                        self.close()
                        break
                    if self.state == self.CLOSED:
                        break
        except (ConnectionError, OSError) as e:
            log.info("%s: connection error: %s", self.peer, e)
        finally:
            self.close()
            try:
                await asyncio.wait_for(self.writer.wait_closed(), CLOSE_TIMEOUT)
            except asyncio.TimeoutError:
                # unflushed data to a peer that is not reading: give up on it
                if self.writer.transport is not None:
                    self.writer.transport.abort()
            except Exception:
                pass
            (log.info if self.name else log.debug)("%s: disconnected (%s)", self.peer, self.name or "no name")

    def handle_frame(self, msg_type: int, payload: bytes) -> bool:
        """Process one frame. Returns False if the connection must close."""
        if msg_type >= 0x80:
            # server->client types are "unknown" when received by the server
            if self.state == self.HANDSHAKE:
                log.warning("%s: type 0x%02x before WELCOME", self.peer, msg_type)
                return False
            return True
        try:
            msg = P.decode(msg_type, payload)
        except P.UnknownMessage:
            if self.state == self.HANDSHAKE:
                log.warning("%s: unknown type 0x%02x before WELCOME", self.peer, msg_type)
                return False
            return True                     # forward compatibility: skip
        except P.ProtocolError as e:
            log.warning("%s: malformed 0x%02x: %s", self.peer, msg_type, e)
            return False

        if isinstance(msg, P.Bye):
            return False
        if isinstance(msg, P.Ping):
            self.send(P.Pong(msg.token))
            return True
        if self.state == self.HANDSHAKE:
            if isinstance(msg, P.Hello):
                return self.handle_hello(msg)
            return True                      # gameplay before HELLO: ignored
        sim = self.server.sim
        if isinstance(msg, P.DesignMsg):
            self.handle_design(msg)
            return True
        if isinstance(msg, P.AssetManifest):
            if sim.set_manifest(self.pid, msg.entries):
                if not self.notice_sent:
                    self.notice_sent = True
                    self.send(self.server.assets_notice(self.pid))
            elif msg.entries and not self.notice_sent and self.server.policy.suspended(self.name):
                self.notice_sent = True
                self.send(P.Notice(0, SUSPENDED_TITLE,
                                   SUSPENDED_NOTICE.format(site=self.server.site_ref())))
            return True
        if isinstance(msg, P.Asset):
            why = sim.asset_chunk(self.pid, msg)
            if why is not False:
                if why is None and msg.tag == P.AssetTag.PALETTE:
                    self.send(sim.palette_msg(self.pid))     # before any sprite in it
                self.send(P.AssetResult(msg.tag, 0 if why else 1,
                                        f"Asset rejected: {why}." if why else "Asset accepted."))
            return True
        if not self.launched:
            return True                      # flight input while in the shipyard
        if isinstance(msg, P.Input):
            sim.set_input(self.pid, msg.seq, msg.controls)
        elif isinstance(msg, P.ViewAck):
            self.ack_view(msg.tick)
        elif isinstance(msg, P.ActionMsg):
            sim.action(self.pid, msg.action)
        elif isinstance(msg, P.PowerSet):
            sim.set_power(self.pid, msg.system, msg.level)
        elif isinstance(msg, P.Course):
            sim.set_course(self.pid, msg.sx, msg.sy, msg.body)
        elif isinstance(msg, P.Scan):
            sim.request_scan(self.pid)
        elif isinstance(msg, P.Trade):
            self.send(sim.trade(self.pid, msg.item, msg.count))
        # a repeated HELLO after WELCOME is ignored
        return True

    def handle_hello(self, msg: P.Hello) -> bool:
        name = msg.name
        if (msg.major, msg.minor) != P.PROTO_VERSION:
            return self.reject(RejectReason.BAD_VERSION,
                               f"Server speaks protocol {P.PROTO_MAJOR}.{P.PROTO_MINOR}.")
        if not (1 <= len(name) <= P.MAX_NAME) or not P.is_valid_text(name) \
                or name.strip() != name or not name.strip():
            return self.reject(RejectReason.BAD_NAME, "Name must be 1-16 printable chars.")
        if self.server.name_in_use(name):
            return self.reject(RejectReason.NAME_IN_USE, "Name in use.")
        if self.server.player_count() >= self.server.max_players:
            return self.reject(RejectReason.SERVER_FULL, "Server full.")
        self.name = name
        self.state = self.PLAYING
        if self.server.fresh_pilots:
            self.server.store.forget(name)
        self.pid = self.server.join(self)
        saved = self.server.store.get(name)
        credits = self.server.sim.players[self.pid].credits
        log.info("%s: joined as %r id=%d (%s, %d cr)", self.peer, name, self.pid,
                 "saved design" if saved else "new pilot", credits)
        flags = P.WelcomeFlags.HAS_DESIGN if saved else P.WelcomeFlags.NONE
        self.send(P.Welcome(P.PROTO_MAJOR, P.PROTO_MINOR, self.pid, P.TICK_RATE,
                            int(flags), self.server.motd))
        self.send(self.server.sim.palette_msg(self.pid))
        for m in catalog_msgs(saved, credits):
            self.send(m)
        return True

    def handle_design(self, msg: P.DesignMsg) -> None:
        mode = 1 if msg.mode else 0
        st = self.server.sim.players[self.pid]
        ship = self.server.sim.ships.get(self.pid)
        refit = self.launched
        if refit and (ship is None or ship.docked is None or ship.destroyed):
            self.send(P.DesignResult(mode, 0, credits=st.credits,
                                     text="Dock at a station to refit."))
            return
        d = SH.Design(msg.design.frame, msg.design.slots)
        saved = self.server.store.get(self.name)
        try:
            stats = SH.validate(d)
        except SH.DesignError as e:
            ok_shape = d.frame in SH.FRAMES and SH.FRAMES[d.frame].player and _shape_ok(d)
            stats = SH.derive(d) if ok_shape else None
            charge = SH.refit_charge(saved, d) if ok_shape else 0
            self.send(design_result(mode, False, stats, charge, st.credits, str(e)))
            return
        charge = SH.refit_charge(saved, d)
        if charge > st.credits:
            self.send(design_result(mode, False, stats, charge, st.credits,
                                    f"Need {charge - st.credits} more credits."))
            return
        if mode == 0:
            text = "Design OK."
            if stats.gen < stats.draw:
                text = "Design OK (power short at full load)."
            self.send(design_result(0, True, stats, charge, st.credits, text))
            return
        st.credits -= charge
        st.credits_dirty = True
        self.server.store.put(self.name, d, st.credits)
        verb = "Refunded" if charge < 0 else "Paid"
        done = "Refitted." if refit else "Launching..."
        self.send(design_result(1, True, stats, charge, st.credits,
                                f"{verb} {abs(charge)} cr. {done}" if charge
                                else ("Refitted." if refit else "Commissioned. Launching...")))
        if refit:
            self.server.sim.refit(self.pid, d)
            log.info("%s: %r refitted to a %s (%+d cr, %d left)", self.peer, self.name,
                     SH.FRAMES[d.frame].name, -charge, st.credits)
            self.send_status(force=True)
            return
        self.server.sim.launch(self.pid, d)
        self.launched = True
        log.info("%s: %r launched a %s (%+d cr, %d left)", self.peer, self.name,
                 SH.FRAMES[d.frame].name, -charge, st.credits)
        self.send_status(force=True)

    def ack_view(self, tick: int) -> None:
        """VIEW_ACK: retire every VIEW up to and including `tick`."""
        if tick not in self.views_unacked:
            return                           # unknown or already retired
        while self.views_unacked and self.views_unacked.popleft() != tick:
            pass
        self.last_view_ack = self.server.sim.ticks

    def reject(self, reason: int, text: str) -> bool:
        log.info("%s: reject %d (%s)", self.peer, reason, text)
        self.send(P.Reject(reason, text))
        return False

    # --------------------------------------------------------------- tick
    def send_status(self, force: bool = False) -> None:
        sim = self.server.sim
        st = sim.status_msg(self.pid)
        key = P.encode(st)
        age = sim.ticks - self.last_status_tick
        changed = key != self.last_status
        if (force or age >= STATUS_MAX_INTERVAL
                or (changed and age >= STATUS_MIN_INTERVAL)):
            self.send(st)
            self.last_status = key
            self.last_status_tick = sim.ticks

    def on_tick(self) -> None:
        if self.state != self.PLAYING:
            return
        sim = self.server.sim
        for m in sim.drain(self.pid):
            self.send(m)
            if self.state == self.CLOSED:
                return
        if not self.launched or self.pid not in sim.ships:
            return
        self.send_status()
        transport = self.writer.transport
        backlog = transport.get_write_buffer_size() if transport is not None else 0
        window_open = len(self.views_unacked) < MAX_VIEWS_IN_FLIGHT
        stale = sim.ticks - self.last_view_ack >= VIEW_ACK_TIMEOUT
        if backlog <= VIEW_SKIP_BUFFER and (window_open or stale):
            if not window_open:
                # no ack for a while: assume the oldest was lost and send one
                # more, keeping the window full (so 1 VIEW/s until acks resume)
                self.views_unacked.popleft()
                self.last_view_ack = sim.ticks
            try:
                msgs = sim.view_msgs(self.pid)
            except Exception:                # a rendering bug costs one frame, not the player
                if not self.view_error_logged:
                    log.exception("%s: VIEW for %r failed (frame skipped)", self.peer, self.name)
                    self.view_error_logged = True
                msgs = []
            for m in msgs:
                self.send(m)
            if msgs:
                self.views_unacked.append(msgs[-1].tick)
        else:
            self.views_skipped += 1
        if (sim.ticks + self.pid) % CONTACTS_EVERY == 0:
            self.send(sim.contacts_msg(self.pid))
        if (sim.ticks + self.pid + 2) % POWER_EVERY == 0:
            self.send(sim.power_msg(self.pid))
        st = sim.players.get(self.pid)
        if st is not None and (st.credits_dirty or st.cargo_dirty):
            st.credits_dirty = st.cargo_dirty = False
            self.server.store.put(self.name, credits=st.credits, cargo=st.cargo)


def _shape_ok(d: SH.Design) -> bool:
    f = SH.FRAMES[d.frame]
    return len(d.slots) == SH.NSECT and all(
        len(r) == f.slots[i] and all(p == 0 or p in SH.PARTS for p in r)
        for i, r in enumerate(d.slots))


def design_result(mode: int, ok: bool, st: SH.Stats | None, charge: int, credits: int,
                  text: str) -> P.DesignResult:
    tenths = lambda v: max(0, min(0xFFFF, int(round(v * 10))))   # noqa: E731
    if st is None:
        return P.DesignResult(mode, 0, credits=credits, text=text[:60])
    return P.DesignResult(
        mode, 1 if ok else 0, min(0xFFFFFFFF, st.price),
        max(-0x80000000, min(0x7FFFFFFF, charge)), min(0xFFFFFFFF, credits),
        min(0xFFFF, st.mass), tenths(st.gen), tenths(st.draw),
        min(0xFFFFFFFF, int(round(st.sublight))), min(255, int(round(st.warp * 10))),
        min(255, int(round(st.accel))), min(255, int(round(st.turn))), min(255, st.rockets),
        min(255, int(round(st.shields))), tenths(st.capacitor),
        tuple(min(255, a) for a in st.armor), text[:60], min(0xFFFFFFFF, st.hold_kg))


def _wire(d: SH.Design) -> P.WireDesign:
    return P.WireDesign(int(d.frame), tuple(tuple(int(p) for p in r) for r in d.slots))


def catalog_msgs(current: SH.Design | None, credits: int = SH.START_CREDITS) -> list[P.Message]:
    """PARTS, FRAMES and TEMPLATES (+ the saved design) for the shipyard."""
    parts = P.Parts([P.WirePart(int(p.id), p.name, p.abbr, int(p.cat), p.cost, p.mass,
                                int(round(p.power * 10)), p.sections, p.blurb)
                     for p in SH.PARTS.values()])
    frames = P.Frames(min(0xFFFFFFFF, credits), [
        P.WireFrame(int(f.id), f.name, f.slots, f.structure, f.keel, f.mass, f.cost)
        for f in SH.FRAMES.values() if f.player])
    temps = P.Templates([P.WireTemplate(t.name, t.blurb, _wire(t.design))
                         for t in SH.TEMPLATES],
                        _wire(current) if current is not None else None)
    return [parts, frames, temps]


class GameServer:
    def __init__(self, seed: int = 7470, max_players: int = 16,
                 tick_interval: float | None = None, idle_timeout: float = IDLE_TIMEOUT,
                 motd: str = DEFAULT_MOTD,
                 handshake_timeout: float = HANDSHAKE_TIMEOUT,
                 max_pending: int = MAX_PENDING, training_drones: bool = False,
                 data_dir: str | None = None, stock_only: bool = False,
                 site_url: str = "", world: str = "galaxy",
                 fresh_pilots: bool = False) -> None:
        # MOTD goes into every WELCOME; an invalid one would make every join
        # fail at encode time, so refuse it up front.
        if not P.is_valid_text(motd) or len(motd) > P.MAX_STR:
            raise ValueError("motd must be printable ASCII (0x20-0x7E), at most 255 chars")
        self.galaxy = Galaxy(seed, world)
        self.policy = AssetPolicy(f"{data_dir}/asset_policy.json" if data_dir else None)
        self.sim = Sim(self.galaxy, training_drones=training_drones, seed=seed,
                       policy=self.policy, stock_only=stock_only)
        self.site_url = site_url
        self.store = PilotStore(f"{data_dir}/designs.json" if data_dir else None)
        self.fresh_pilots = fresh_pilots       # dev/test: every join is a new pilot
        self.max_players = max_players
        self.tick_interval = tick_interval if tick_interval is not None else 1.0 / P.TICK_RATE
        self.idle_timeout = idle_timeout
        self.handshake_timeout = handshake_timeout
        self.max_pending = max_pending
        self.motd = motd
        self.sessions: set[Session] = set()
        self.server: asyncio.base_events.Server | None = None
        self._tick_task: asyncio.Task | None = None

    # ---- custom-asset notices
    def site_ref(self) -> str:
        """Where the content & IP policy lives, for NOTICE texts."""
        if self.site_url:
            return f"{self.site_url.rstrip('/')}/assets"
        return NO_SITE

    def assets_notice(self, pid: int) -> P.Notice:
        st = self.sim.players.get(pid)
        who = SHARED_LINE
        if st is not None and not self.sim.shares_assets(st):
            who = STOCK_ONLY_LINE if self.sim.stock_only else HIDDEN_LINE
        text = CUSTOM_ASSETS_NOTICE.format(who=who, site=self.site_ref())
        return P.Notice(0, CUSTOM_ASSETS_TITLE, text[:P.MAX_NOTICE])

    # ---- membership
    def player_count(self) -> int:
        return sum(1 for s in self.sessions if s.state == Session.PLAYING)

    def name_in_use(self, name: str) -> bool:
        low = name.lower()
        return any(s.state == Session.PLAYING and s.name.lower() == low
                   for s in self.sessions)

    def join(self, session: Session) -> int:
        return self.sim.add_player(session.name, self.store.credits(session.name),
                                   self.store.cargo(session.name))

    def leave(self, session: Session) -> None:
        if session.pid is not None:
            st = self.sim.players.get(session.pid)
            if st is not None and st.combat["shots"] + st.combat["hit_by"]:
                log.info("player %r combat: %s", session.name,
                         " ".join(f"{k} {v}" for k, v in st.combat.items()))
            self.sim.remove_player(session.pid)
            log.info("player %r (id %d) left", session.name, session.pid)

    # ---- lifecycle
    async def start(self, host: str = "0.0.0.0", port: int = P.DEFAULT_PORT) -> int:
        self.server = await asyncio.start_server(self._handle, host, port)
        self._tick_task = asyncio.create_task(self._tick_loop())
        return self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._tick_task:
            self._tick_task.cancel()
            try:
                await self._tick_task
            except asyncio.CancelledError:
                pass
        for s in list(self.sessions):
            s.close()
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    def web_status(self) -> dict:
        return {"players": self.player_count(), "max_players": self.max_players}

    def pending_count(self) -> int:
        return sum(1 for s in self.sessions if s.state == Session.HANDSHAKE)

    async def _handle(self, reader, writer) -> None:
        if self.pending_count() >= self.max_pending:
            log.warning("too many connections in handshake, refusing %s",
                        writer.get_extra_info("peername"))
            writer.transport.abort()
            return
        session = Session(self, reader, writer)
        self.sessions.add(session)
        try:
            await session.run()
        finally:
            self.sessions.discard(session)

    def tick(self) -> None:
        self.sim.step()
        for s in list(self.sessions):
            try:
                s.on_tick()
            except Exception:
                # one broken session must not starve everyone else's tick
                log.exception("%s: tick output failed, dropping", s.peer)
                s.close(abort=True)

    async def _tick_loop(self) -> None:
        loop = asyncio.get_running_loop()
        next_t = loop.time()
        while True:
            next_t += self.tick_interval
            try:
                self.tick()
            except Exception:  # pragma: no cover - keep the world running
                log.exception("tick failed")
            delay = next_t - loop.time()
            if delay < -1.0:              # fell far behind: resync
                next_t = loop.time()
                delay = 0
            await asyncio.sleep(max(0.0, delay))
