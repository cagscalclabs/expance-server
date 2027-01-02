"""Per-connection state machine and the game server that owns the tick loop."""
from __future__ import annotations

import asyncio
from collections import Counter, deque
import logging
import secrets
import time

from . import advanced as AD
from . import chat as CH
from . import webchat as WC
from . import commands as CMD
from . import endgame as EG
from . import fleet as FL
from . import reality as RL
from .clock import TICK_RATE, ticks
from . import protocol as P
from . import ships as SH
from .battles import (BUSY_SHARE as FILM_BUSY, DEFAULT_QUOTA, FilmLibrary, FilmMaker, Recorder,
                      start_films)
from .galaxy import ALPHA_EPOCH_UNIX, Galaxy, ring_of
from .growth import World, size
from .mail import Mail
from .news import News
from .pda import Pda
from .protocol import RejectReason
from .sim import CONTACTS_EVERY, POWER_EVERY, Sim
from .oidc import LoginError, LoginPending, OidcClient
from .sessions import SessionStore, wrap_secret
from .policy import AssetPolicy
from . import raster as R
from .load import ContainerLoad
from .render_pool import RenderPool, WorldConfig
from .sprites import SpriteCache
from .store import PilotStore, SharedBook, account_key
from . import stations as SN
from . import supernova as SNV
from . import yard as YD
from .stations import StationBook

SHIP_SAVE_TICKS = ticks(60)   # a playing pilot's ship is saved this often (and on leaving)
STATION_SAVE_TICKS = ticks(30)  # player stations (stations.json): their damage, place and changes

log = logging.getLogger("expance.session")

# callsigns nobody can have: who the server and the Time-shifters speak as
RESERVED_NAMES = {x.upper() for x in (CMD.SERVER_NAME, EG.SHIFTER, EG.SHIFTERS, *(k.name for k in FL.CLASSES))}

IDLE_TIMEOUT = 30.0          # seconds without a complete frame before drop
HANDSHAKE_TIMEOUT = 10.0     # seconds from connect to a successful HELLO
MAX_PENDING = 32             # connections allowed to sit in the handshake
MAX_LOGINS = 16              # sign-ins waiting for the player's approval ...
MAX_LOGINS_PER_IP = 2        # ... and from one address
CLOSE_TIMEOUT = 2.0          # seconds to wait for a socket to finish closing
RATE_BURST = 48              # frames (room for an asset upload after HELLO)
RATE_PER_SEC = 50.0          # sustained frames/s (INPUT + VIEW_ACK at 16/s + PING)
MAX_WRITE_BUFFER = 64 * 1024
VIEW_SKIP_BUFFER = 3 * 1024  # skip a VIEW frame while this much is still unsent
MAX_VIEWS_IN_FLIGHT = 3      # unacknowledged VIEWs (VIEW_ACK flow control)
VIEWS_PER_SEC = TICK_RATE    # a VIEW every tick
# Load shedding. Clients get VIEWS_PER_SEC views a second unless the
# container is short of memory or CPU (shares of its memory limit and CPU
# quota, CPU averaged over ~5 s; load.py). The higher of the two sets the
# rate: at each step's share or more, that many views a second (one every
# TICK_RATE / rate ticks), so the world keeps its full tick rate. The rate
# drops at once to the lowest step the load reaches and climbs back one step
# at a time, each once the load is SHED_HYSTERESIS below that step's share. Without cgroup files (not in a
# container) nothing is shed.
SHED_STEPS = ((0.80, 8), (0.90, 4), (0.95, 1))     # (load share, views a second)
SHED_HYSTERESIS = 0.05
MAIL_AT_LAUNCH = 5           # private messages told as a pilot launches; the rest are on the PDA
AWAY_S = 30.0                # a pilot gone this long has signed out: back sooner, nothing is said of it
LOAD_SAMPLE_TICKS = ticks(1.0)   # read the cgroup once a second
VIEW_ACK_TIMEOUT = ticks(1.0)    # without an ack, then one VIEW is forced
SLOW_TICK_LOG_S = 10.0       # after a slow-tick warning, the next waits this long (and counts)
# Dynamic tick rate. The world runs at TICK_RATE ticks a second; when a
# tick's work (averaged over RATE_AVERAGE_S) fills RATE_STRUGGLE of its
# interval, the rate drops a step (WARNING in the log, a line to every
# pilot), down to TICK_RATES[-1]; struggling there is an overload (ERROR,
# at most every OVERLOAD_LOG_S). It climbs back a step once the work would
# fill under RATE_RECOVER of the faster interval for RATE_RECOVER_S. Game
# time stays real time: each tick advances the sim by more (Sim.set_rate).
TICK_RATES = (TICK_RATE, 14, 12, 10)
RATE_STRUGGLE = 0.90
RATE_RECOVER = 0.65
RATE_AVERAGE_S = 2.0
RATE_RECOVER_S = 10.0
RATE_HOLD_S = 3.0            # at least this long between two changes
OVERLOAD_LOG_S = 10.0
STATUS_MIN_INTERVAL = ticks(0.2)   # between change-driven STATUS
STATUS_MAX_INTERVAL = ticks(1.0)   # STATUS at least once a second
INSTRUMENTS_WAIT = ticks(0.5)      # STATUS, CONTACTS, POWER: at most this late, for a client behind with its VIEWs
VIEW_LATE_S = 0.05                 # what is queued waits this long for a VIEW being drawn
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


class ViewDelays:
    """How old each VIEW is when the calculator has drawn it (VIEW sent, or
    asked of a render worker, to its VIEW_ACK), for the log. With more VIEWs
    in flight than the link and the calculator keep busy with, the extra ones
    only wait: the delay grows and the rate does not."""

    STEP = 0.01                          # s per histogram bucket
    PAUSE = 2.0                          # s without an ack: on another screen, not flying

    def __init__(self, clock=time.monotonic) -> None:
        self.clock = clock
        self.waiting: dict[int, float] = {}          # VIEW number -> when it was sent
        self.ages: Counter[int] = Counter()          # bucket -> VIEWs
        self.count = 0
        self.flying = 0.0                            # s between acks, pauses left out
        self.spans = 0                               # ... and how many of those
        self.last: float | None = None

    def sent(self, number: int) -> None:
        self.waiting[number] = self.clock()
        while len(self.waiting) > 2 * MAX_VIEWS_IN_FLIGHT:      # never acknowledged
            del self.waiting[next(iter(self.waiting))]

    def acked(self, number: int) -> None:
        at = self.waiting.get(number)
        if at is None:
            return
        while next(iter(self.waiting)) != number:               # older ones: skipped
            del self.waiting[next(iter(self.waiting))]
        del self.waiting[number]
        now = self.clock()
        gap, self.last = (now - self.last if self.last is not None else None), now
        if gap is not None and gap <= self.PAUSE:
            self.flying += gap
            self.spans += 1
        if now - at <= self.PAUSE:
            self.ages[int((now - at) / self.STEP)] += 1
            self.count += 1

    def share(self, p: float) -> int:
        """The delay (ms) that a share `p` of the VIEWs stay within."""
        left = p * self.count
        for bucket in sorted(self.ages):
            left -= self.ages[bucket]
            if left <= 0:
                break
        return round((bucket + 0.5) * self.STEP * 1000)

    def __str__(self) -> str:
        rate = self.spans / self.flying if self.flying else 0.0
        return (f"{self.count} drawn, {rate:.1f}/s, delay (10/50/90 %) {self.share(0.1)}/"
                f"{self.share(0.5)}/{self.share(0.9)} ms, up to {MAX_VIEWS_IN_FLIGHT} in flight")


class Session:
    # HANDSHAKE until HELLO; on servers with OIDC, CHALLENGE while a saved
    # sign-in is proven, LOGIN while the player signs in with the code;
    # PLAYING after WELCOME.
    HANDSHAKE, CHALLENGE, LOGIN, PLAYING, CLOSED = ("handshake", "challenge", "login",
                                                   "playing", "closed")

    def __init__(self, server: "GameServer", reader: asyncio.StreamReader,
                 writer: asyncio.StreamWriter) -> None:
        self.server = server
        self.reader = reader
        self.writer = writer
        self.state = self.HANDSHAKE
        self.decoder = P.FrameDecoder()
        # VIEW_ACKs follow the VIEW rate, which follows the tick speed (tests
        # run the world faster than real time)
        speedup = max(1.0, 1.0 / (P.TICK_RATE * server.tick_interval))
        self.bucket = TokenBucket(RATE_BURST, RATE_PER_SEC * speedup)
        self.chat_bucket = CH.Bucket(CH.PILOT_BURST, CH.PILOT_RATE)
        self.pid: int | None = None
        self.name = ""
        self.key = ""                    # pilot record: account key, or the callsign
        self.login_task: asyncio.Task | None = None
        self.login_deadline = 0.0
        self.challenge: tuple[bytes, bytes] | None = None   # (session ID, nonce) sent
        self.last_status: bytes | None = None
        self.last_status_tick = -10_000
        self.launched = False
        self.yard = False                    # the shipyard has a station's catalog (enter_yard)
        self.last_pm_from: str | None = None   # callsign of last PM received, for /r
        self.notice_sent = False
        self.views_skipped = 0
        self.view_error_logged = False
        self.delays = ViewDelays()
        self.views_unacked: deque[int] = deque()
        self.outbuf = bytearray()        # frames queued this event-loop pass
        self.contacts_due = self.power_due = False
        self.power_asked = False         # a level was just set: its POWER does not wait
        self.instruments = None          # tick since when STATUS, CONTACTS and POWER wait for a VIEW
        self.view_due: asyncio.TimerHandle | None = None   # a VIEW is being drawn: what is queued goes with it
        self.flush_soon = False
        self.last_view_ack = 0           # sim tick of the last ack (or forced VIEW)
        self.connected_at = time.monotonic()
        peer = writer.get_extra_info("peername")
        self.peer = f"{peer[0]}:{peer[1]}" if peer else "?"
        self.ip = peer[0] if peer else ""

    # ------------------------------------------------------------- output
    def send(self, msg: P.Message) -> None:
        """Queue a frame. Everything queued in one pass of the event loop (a
        tick's VIEW, SPRITEs, STATUS, ...) goes out in one write, so the
        calculator's TCP/IP stack handles one segment instead of many: it
        pays per packet, and asyncio sets TCP_NODELAY."""
        if self.state == self.CLOSED:
            return
        self.outbuf += P.encode(msg)
        if not self.flush_soon:
            self.flush_soon = True
            asyncio.get_running_loop().call_soon(self.flush)

    def send_frames(self, data: bytes) -> None:
        """Queue frames already encoded (a VIEW from a render worker)."""
        if self.state == self.CLOSED:
            return
        self.outbuf += data
        self._view_came()
        if not self.flush_soon:
            self.flush_soon = True
            asyncio.get_running_loop().call_soon(self.flush)

    def _view_came(self) -> None:
        if self.view_due is not None:
            self.view_due.cancel()
            self.view_due = None

    def _view_late(self) -> None:
        self.view_due = None
        self.flush()

    def flush(self) -> None:
        self.flush_soon = False
        if self.view_due is not None and self.state == self.PLAYING \
                and len(self.outbuf) < VIEW_SKIP_BUFFER:
            return                           # goes out with the VIEW, or at _view_late
        if not self.outbuf or self.writer.transport is None or self.writer.transport.is_closing():
            self.outbuf.clear()
            return
        self.writer.write(bytes(self.outbuf))
        self.outbuf.clear()
        if self.state == self.CLOSED:
            return
        transport = self.writer.transport
        if transport is not None and transport.get_write_buffer_size() > MAX_WRITE_BUFFER:
            log.warning("%s: write buffer overflow, dropping", self.peer)
            # A peer that stopped reading will never drain the buffer, so a
            # graceful close() would never finish: abort the socket instead.
            self.close(abort=True)

    def close(self, abort: bool = False) -> None:
        if self.state == self.CLOSED:
            return
        self._view_came()
        if not abort:
            self.flush()                 # a REJECT or NOTICE queued just before
        self.state = self.CLOSED
        if self.login_task is not None and not self.login_task.done():
            self.login_task.cancel()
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
        elif self.state in (self.LOGIN, self.CHALLENGE):
            deadline = min(deadline, self.login_deadline)
        return deadline

    def _idle_detail(self) -> str:
        """What the idle-timeout log line adds for a pilot in flight, to tell
        a peer that died from one whose uplink stalled: a partial frame
        still buffered, how much we are still sending, the ship's state."""
        if self.state != self.PLAYING:
            return ""
        transport = self.writer.transport
        backlog = transport.get_write_buffer_size() if transport is not None else 0
        part = f"; {len(self.decoder.buf)} B of a frame" if self.decoder.buf else ""
        ship = self.server.sim.ships.get(self.pid) if self.pid is not None else None
        flight = ""
        if ship is not None:
            flight = "; docked" if ship.docked is not None else \
                     ("; in warp" if ship.warp else "; flying")
        return (f" (unacked views {len(self.views_unacked)}, skipped {self.views_skipped},"
                f" send backlog {backlog} B{part}{flight})")

    # -------------------------------------------------------------- input
    async def run(self) -> None:
        log.debug("%s: connected", self.peer)
        last_frame = time.monotonic()
        try:
            while self.state != self.CLOSED:
                remaining = self._deadline(last_frame) - time.monotonic()
                if remaining <= 0:
                    log.info("%s: %s timeout%s", self.peer,
                             {self.HANDSHAKE: "handshake", self.LOGIN: "sign-in",
                              self.CHALLENGE: "sign-in"}
                             .get(self.state, "idle"), self._idle_detail())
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
                    try:
                        more = self.handle_frame(msg_type, payload)
                    except Exception:            # a bug here costs the pilot this key, not the session
                        if self.state != self.PLAYING:
                            raise
                        log.exception("%s: 0x%02x failed", self.peer, msg_type)
                        more = True
                    if not more:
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

    def handle_chat(self, text: str) -> None:
        """CHAT from this pilot: to everyone, under their callsign."""
        text = CH.clean(text)
        if not text or self.pid is None:
            return
        if not self.chat_bucket.take():
            self.send(P.Msg(P.Channel.SYSTEM, "Chat: one line every 2 seconds, please."))
            return
        if text.startswith("/"):
            self.server.commands.run(self, text)
            return
        if self.server.blocks.get("mute", self.key):
            self.send(P.Msg(P.Channel.SYSTEM, "You are muted."))
            return
        log.info("chat %s: %s", self.name, text)
        self.server.chat(self.name, text, origin=self.pid)

    def handle_frame(self, msg_type: int, payload: bytes) -> bool:
        """Process one frame. Returns False if the connection must close."""
        if msg_type >= 0x80:
            # server->client types are "unknown" when received by the server
            if self.state in (self.HANDSHAKE, self.CHALLENGE, self.LOGIN):
                log.warning("%s: type 0x%02x before WELCOME", self.peer, msg_type)
                return False
            return True
        try:
            msg = P.decode(msg_type, payload)
        except P.UnknownMessage:
            if self.state in (self.HANDSHAKE, self.CHALLENGE, self.LOGIN):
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
        if self.state == self.CHALLENGE:
            if isinstance(msg, P.Proof):
                return self.handle_proof(msg)
            return True                      # waiting for PROOF: only PING/BYE count
        if self.state == self.LOGIN:
            return True                      # waiting for sign-in: only PING/BYE count
        sim = self.server.sim
        if isinstance(msg, P.ChatSend):
            self.handle_chat(msg.text)
            return True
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
            sim.set_input(self.pid, msg.seq, msg.controls, msg.t, self.server.since_tick())
        elif isinstance(msg, P.ViewAck):
            self.ack_view(msg.tick)
        elif isinstance(msg, P.ActionMsg):
            if msg.action == P.Action.FILM_BATTLE:
                self.server.film_battle(self.pid)
            else:
                sim.action(self.pid, msg.action)
        elif isinstance(msg, P.PowerSet):
            sim.set_power(self.pid, msg.system, msg.level)
            self.power_asked = True          # (shown with the next tick, whatever the views are at)
        elif isinstance(msg, P.Course):
            sim.set_course(self.pid, msg.sx, msg.sy, msg.body)
        elif isinstance(msg, P.Scan):
            sim.request_scan(self.pid)
        elif isinstance(msg, P.Target):
            sim.set_target(self.pid, msg.id, bool(msg.flags & P.TARGET_INTERCEPT),
                           bool(msg.flags & P.TARGET_FOLLOW))
        elif isinstance(msg, P.Trade):
            self.send(sim.trade(self.pid, msg.item, msg.count))
        elif isinstance(msg, P.SystemsOp):
            self._view_came()                # (a key waits for this: not for a VIEW nobody looks at)
            self.send(sim.systems(self.pid, msg.op, msg.section, msg.slot, msg.alloy))
        elif isinstance(msg, (P.PanelOp, P.UiAck)):
            if self.yard:                    # (it comes back to the panel from there)
                self.leave_yard()
            reply = sim.panel_op(self.pid, msg)
            if reply is not None:
                self._view_came()
                if reply.flags & P.UI_F_REFIT and sim.players[self.pid].ui.yard:
                    self.enter_yard()
                self.send(reply)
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
        if name.upper() in RESERVED_NAMES:
            return self.reject(RejectReason.BAD_NAME, "That callsign is the server's own.")
        banned = self.server.blocks.ip_refusal(self.ip)
        if banned is not None:
            return self.reject(RejectReason.REMOVED, banned)
        if self.server.closed_text:
            return self.reject(RejectReason.RESTARTING, self.server.closed_text)
        if self.server.name_in_use(name):
            return self.reject(RejectReason.NAME_IN_USE, "Name in use.")
        if self.server.player_count() >= self.server.max_players:
            return self.reject(RejectReason.SERVER_FULL, "Server full.")
        self.name = name
        if self.server.oidc is not None:
            return self.begin_login(msg.session_id)
        return self.welcome(name)

    # ---- sign-in (servers with OIDC)
    # A HELLO naming a saved sign-in the server knows gets a CHALLENGE; a
    # right PROOF signs in at once. Otherwise (no ID, unknown, expired, or a
    # wrong proof) the player signs in with the code (LOGIN), which issues
    # a new saved sign-in (TOKENS).
    def begin_login(self, session_id: bytes = b"") -> bool:
        srv = self.server
        if session_id:
            if srv.session_tokens.known(session_id):
                nonce = secrets.token_bytes(P.NONCE_LEN)
                self.challenge = (session_id, nonce)
                self.state = self.CHALLENGE
                self.login_deadline = time.monotonic() + srv.handshake_timeout
                self.send(P.Challenge(nonce))
                return True
            log.info("%s: %r: saved sign-in unknown or expired", self.peer, self.name)
        return self.begin_code_login()

    def handle_proof(self, msg: P.Proof) -> bool:
        session_id, nonce = self.challenge
        self.challenge = None
        key = self.server.session_tokens.verify(session_id, nonce, self.name, msg.mac)
        if key is not None:
            bound = self.server.store.callsign(key)
            if bound is not None and bound.lower() != self.name.lower():
                # a new callsign takes a new sign-in, if they can have it at all
                if self.server.callsign_taken(self.name, key):
                    return self.reject(RejectReason.NAME_OWNED, self.taken_text(bound))
                log.info("%s: %r asks to be %r: asking for the code", self.peer, bound, self.name)
                return self.begin_code_login()
            log.info("%s: %r signed in with a saved sign-in", self.peer, self.name)
            return self.finish_login(key, "", issue=False)
        log.warning("%s: %r: wrong proof for a saved sign-in; asking for the code",
                    self.peer, self.name)
        return self.begin_code_login()

    def begin_code_login(self) -> bool:
        srv = self.server
        ip = self.peer.rsplit(":", 1)[0]
        if (srv.login_count() >= srv.max_logins
                or srv.login_count(ip) >= MAX_LOGINS_PER_IP):
            return self.reject(RejectReason.LOGIN_FAILED,
                               "Too many sign-ins in progress. Try again shortly.")
        self.state = self.LOGIN
        # until the provider answers; then until the code expires
        self.login_deadline = time.monotonic() + srv.handshake_timeout + 20.0
        self.login_task = asyncio.create_task(self.run_login())
        return True

    async def run_login(self) -> None:
        oidc = self.server.oidc
        try:
            dc = await asyncio.to_thread(oidc.start)
            url = dc.verification_uri.split("://", 1)[-1]      # shorter on the calculator
            if (len(url) > P.MAX_LOGIN_URL or len(dc.user_code) > P.MAX_LOGIN_CODE
                    or not P.is_valid_text(url) or not P.is_valid_text(dc.user_code)):
                raise LoginError("The login service sent a code the calculator can't show.")
            if self.state != self.LOGIN:
                return
            self.login_deadline = time.monotonic() + dc.expires_in
            self.send(P.Login(dc.expires_in, url, dc.user_code))
            log.info("%s: %r signing in (code expires in %d s)", self.peer, self.name,
                     dc.expires_in)
            interval = dc.interval
            while self.state == self.LOGIN:
                await asyncio.sleep(interval)
                if self.state != self.LOGIN:
                    return
                try:
                    ident = await asyncio.to_thread(oidc.poll, dc.device_code)
                except LoginPending as p:
                    if p.slow_down:
                        interval += 5
                    continue
                if self.state == self.LOGIN:
                    self.finish_login(account_key(ident.subject), ident.username)
                return
        except LoginError as e:
            if self.state == self.LOGIN:
                self.reject(RejectReason.LOGIN_FAILED, str(e))
                self.close()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("%s: sign-in failed", self.peer)
            if self.state == self.LOGIN:
                self.reject(RejectReason.LOGIN_FAILED, "Sign-in failed. Try again later.")
                self.close()

    def taken_text(self, bound: str | None) -> str:
        return (f"The callsign {self.name} belongs to another account."
                + (f" Your account plays as {bound}." if bound else ""))

    def finish_login(self, key: str, username: str, issue: bool = True) -> bool:
        """Signed in as account `key`, which takes a callsign of its own, or
        changes it. issue: send a new saved sign-in (TOKENS); not after signing
        in with one (the calculator keeps it), which cannot change the callsign
        either (handle_proof)."""
        srv, name = self.server, self.name
        bound = srv.store.callsign(key)
        refusal = None
        banned = srv.blocks.refusal(key)
        if banned is not None:
            refusal = (RejectReason.REMOVED, banned)
        elif srv.callsign_taken(name, key):
            refusal = (RejectReason.NAME_OWNED, self.taken_text(bound))
        elif srv.name_in_use(name) or srv.account_in_use(key):
            refusal = (RejectReason.NAME_IN_USE, "Already signed in elsewhere.")
        elif srv.player_count() >= srv.max_players:
            refusal = (RejectReason.SERVER_FULL, "Server full.")
        if refusal is not None:
            self.reject(*refusal)
            self.close()
            return False
        new_account = bound is None
        if new_account:
            srv.store.claim(key, name)
            log.info("%s: account %r claimed callsign %r", self.peer, username or "?", name)
        elif bound.lower() != name.lower():
            srv.rename(key, bound, name)
        self.welcome(name, key, new_account=new_account)
        if issue:
            self.send(P.Tokens(*srv.session_tokens.issue(key)))
        return True

    def welcome(self, name: str, key: str | None = None, new_account: bool = False) -> bool:
        """Join the game as `name`, the pilot record under `key` (the account,
        or the callsign on a server without sign-in)."""
        self.key = key or name
        self.state = self.PLAYING
        self.server.last_ip[self.key] = self.ip
        if self.server.fresh_pilots:
            self.server.store.forget(self.key)
        self.pid = self.server.join(self)
        saved = self.server.store.get(self.key)
        if saved is not None:
            # docked, the workshop went on without them: the shipyard shows the result
            work = self.server.sim.work_away(self.pid, saved, self.server.store.ship(self.key))
            if work is not None:
                saved, ship = work
                self.server.store.put(self.key, design=saved, ship=ship)
        credits = self.server.sim.players[self.pid].credits
        log.info("%s: joined as %r id=%d (%s, %d cr)", self.peer, name, self.pid,
                 "saved design" if saved else "new pilot", credits)
        if saved is None and (key is None or new_account):
            text = f"{name} has joined the server!"
            for s in self.server.playing():
                if s.pid != self.pid:
                    s.send(P.Msg(P.Channel.ALERT, text))
            self.server.news.post(text, "join")
            self.server.away.pop(self.key, None)
        else:
            self.server.signed_in(self)
        flags = P.WelcomeFlags.HAS_DESIGN if saved else P.WelcomeFlags.NONE
        self.send(P.Welcome(P.PROTO_MAJOR, P.PROTO_MINOR, self.pid, self.server.rate,
                            int(flags), self.server.motd))
        self.send(self.server.sim.palette_msg(self.pid))
        for m in catalog_msgs(saved, credits, self.server.sim.builds(self.pid),
                              self.server.sim.players[self.pid]):
            self.send(m)
        return True

    def enter_yard(self) -> None:
        """The shipyard screen is about to open for the station (yard.py)."""
        sim = self.server.sim
        st = YD.at(sim, self.pid)
        if st is None:
            return
        self.yard = True
        parts, frames, templates = YD.catalog(sim, self.pid, st)
        for m in (*in_frames(parts), frames, templates):
            self.send(m)

    def leave_yard(self) -> None:
        """It has closed: the ship's catalog again."""
        self.yard = False
        sim = self.server.sim
        me, ship = sim.players[self.pid], sim.ships.get(self.pid)
        me.catalog_dirty = False
        for m in catalog_msgs(ship.design if ship is not None else self.server.store.get(self.key), me.credits,
                              sim.builds(self.pid), me):
            self.send(m)

    def handle_design(self, msg: P.DesignMsg) -> None:
        mode = 1 if msg.mode else 0
        st = self.server.sim.players[self.pid]
        ship = self.server.sim.ships.get(self.pid)
        refit = self.launched
        if refit and (ship is None or ship.docked is None or ship.destroyed):
            self.send(P.DesignResult(mode, 0, credits=st.credits,
                                     text="Dock at a station to refit."))
            return
        if msg.design.frame == SH.FrameId.STARBASE:
            a = YD.design(self.server.sim, self.pid, msg.design, bool(mode))
            if a.ok and mode:
                YD.say(self.server.sim, self.pid, a.text)
                log.info("%s: %r rebuilt a station: %s", self.peer, self.name, a.text)
            self.send(design_result(mode, a.ok, a.stats, a.charge, a.credits, a.text))
            return
        saved = self.server.store.get(self.key)
        # parts that stay where they are keep the alloy they were built in
        # (or, taken off earlier, get it back)
        d, kept = SH.refit_design(ship.design if ship is not None else saved,
                                  SH.Design(msg.design.frame, msg.design.slots), st.kept)
        def price(part: int) -> int:
            return AD.part_price(st, part)
        try:
            stats = SH.validate(d)
            locked = next((p for p in d.part_ids() if not SH.buildable(p, self.server.sim.builds(self.pid))),
                          None)
            if locked is not None:
                raise SH.DesignError(f"{SH.PARTS[locked].name}: no blueprint.")
            far = SH.sold_further_out(saved, d, max(st.reach, ring_of(ship.sx, ship.sy) if ship is not None else 0))
            if far is not None:
                raise SH.DesignError(f"{SH.PARTS[far].name}: dock in ring {SH.OUTER_PARTS[far]} once first.")
            at_waypoint = ship is not None and ship.docked is not None and \
                self.server.sim.station_at(self.server.sim.galaxy.sector(ship.sx, ship.sy), ship.docked) is None
            why = SH.sold_elsewhere(saved, d, ring_of(ship.sx, ship.sy) if at_waypoint else -1)
            if why:
                raise SH.DesignError(why)
        except SH.DesignError as e:
            ok_shape = d.frame in SH.FRAMES and SH.FRAMES[d.frame].player and _shape_ok(d)
            stats = SH.derive(d) if ok_shape else None
            charge = SH.refit_charge(saved, d, price) if ok_shape else 0
            self.send(design_result(mode, False, stats, charge, st.credits, str(e)))
            return
        charge = SH.refit_charge(saved, d, price)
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
        self.server.store.put(self.key, d, st.credits, kept=kept)
        verb = "Refunded" if charge < 0 else "Paid"
        done = "Refitted." if refit else "Launching..."
        self.send(design_result(1, True, stats, charge, st.credits,
                                f"{verb} {abs(charge)} cr. {done}" if charge
                                else ("Refitted." if refit else "Commissioned. Launching...")))
        if refit:
            self.server.sim.refit(self.pid, d)
            if saved is None or saved.frame != d.frame:
                self.server.sim.frame_bought(self.pid, d.frame)
            log.info("%s: %r refitted to a %s (%+d cr, %d left)", self.peer, self.name,
                     SH.FRAMES[d.frame].name, -charge, st.credits)
            self.send_status(force=True)
            return
        st.kept = kept                       # (Sim.refit does this for a refit)
        self.server.sim.launch(self.pid, d, self.server.store.ship(self.key))
        self.launched = True
        log.info("%s: %r launched a %s (%+d cr, %d left)", self.peer, self.name,
                 SH.FRAMES[d.frame].name, -charge, st.credits)
        world = self.server.growth
        if world.opened:                     # until the next start: a day, with the nightly one
            self.send(P.Msg(P.Channel.SYSTEM, f"The map has grown to {size(world.rings)} sectors. "
                                              "[graph], [mode]: the galaxy grid."))
        self.server.deliver_mail(self)
        self.send_status(force=True)

    def send_view(self, number: int) -> None:
        """VIEW `number` (and the SPRITEs it needs), unless flow control
        holds it back. With render workers it is queued there and sent when
        done (RenderPool)."""
        sim = self.server.sim
        if (self.state != self.PLAYING or not self.launched or self.pid is None
                or self.pid not in sim.ships):
            return
        transport = self.writer.transport
        backlog = transport.get_write_buffer_size() if transport is not None else 0
        window_open = len(self.views_unacked) < MAX_VIEWS_IN_FLIGHT
        stale = sim.ticks - self.last_view_ack >= VIEW_ACK_TIMEOUT
        if backlog > VIEW_SKIP_BUFFER or not (window_open or stale):
            self.views_skipped += 1
            return
        pool = self.server.pool
        if pool is not None and not pool.broken:
            if not pool.request(sim, self.pid, number):
                self.views_skipped += 1
                return
            self._forced(window_open)
            self.views_unacked.append(number & 0xFFFF)
            self.delays.sent(number & 0xFFFF)
            self._instruments()
            if self.view_due is None:
                self.view_due = asyncio.get_running_loop().call_later(VIEW_LATE_S, self._view_late)
            return
        self._forced(window_open)
        try:
            msgs = sim.view_msgs(self.pid, number)
        except Exception:                # a rendering bug costs one frame, not the player
            if not self.view_error_logged:
                log.exception("%s: VIEW for %r failed (frame skipped)", self.peer, self.name)
                self.view_error_logged = True
            msgs = []
        for m in msgs:
            self.send(m)
        self._instruments()
        if msgs:
            self.views_unacked.append(msgs[-1].tick)
            self.delays.sent(msgs[-1].tick)

    def _forced(self, window_open: bool) -> None:
        if not window_open:
            # no ack for a while: assume the oldest was lost and send one
            # more, keeping the window full (so 1 VIEW/s until acks resume)
            self.views_unacked.popleft()
            self.last_view_ack = self.server.sim.ticks

    def ack_view(self, tick: int) -> None:
        """VIEW_ACK: retire every VIEW up to and including `tick`."""
        if tick not in self.views_unacked:
            return                           # unknown or already retired
        while self.views_unacked and self.views_unacked.popleft() != tick:
            pass
        self.delays.acked(tick)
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

    def _instruments(self) -> None:
        """What is due of STATUS, CONTACTS and POWER."""
        sim = self.server.sim
        self.send_status()
        if self.contacts_due:
            self.contacts_due = False
            self.send(sim.contacts_msg(self.pid))
        if self.power_due:
            self.power_due = False
            self.send(sim.power_msg(self.pid))

    def on_tick(self) -> None:
        if self.state != self.PLAYING:
            return
        sim = self.server.sim
        for m in sim.drain(self.pid):
            self.send(m)
            if self.state == self.CLOSED:
                return
        me = sim.players[self.pid]
        if self.yard and ((s := sim.ships.get(self.pid)) is None or s.docked is None):
            self.leave_yard()
        if me.catalog_dirty and not self.yard:   # a blueprint home: the shipyard has a new part
            me.catalog_dirty = False
            for m in parts_msgs(self.server.sim.builds(self.pid), me):
                self.send(m)
        if not self.launched or self.pid not in sim.ships:
            return
        if sim.every(TICK_RATE, self.pid):
            sim.daily_pay(self.pid)              # (saved with save_dirty below)
        self.contacts_due |= sim.every(CONTACTS_EVERY, self.pid)
        self.power_due |= sim.every(POWER_EVERY, self.pid + 2)
        # A calculator pays per packet (10-15 ms each, whatever is in it). One
        # that has not caught up with its VIEWs gets its instruments with the
        # next of them, not in packets of their own that hold it up further.
        if len(self.views_unacked) < MAX_VIEWS_IN_FLIGHT:
            self._instruments()
            self.instruments = None
        elif self.instruments is None:
            self.instruments = sim.ticks
        elif sim.ticks - self.instruments >= INSTRUMENTS_WAIT:
            self.instruments = sim.ticks     # (paused: on another screen, perhaps)
            self._instruments()
        if self.power_asked:
            self.power_asked = self.power_due = False
            self.send(sim.power_msg(self.pid))
        self.save_dirty()
        if sim.every(SHIP_SAVE_TICKS, self.pid):
            self.save_ship(leaving=False)

    def save_ship(self, leaving: bool = True) -> None:
        """Save where the ship is and its damage, so the pilot comes back
        to it (leaving: also ends a practice)."""
        if not self.launched or self.pid is None:
            return
        self.server.store.put_ship(self.key, self.server.sim.ship_state(self.pid, leaving))

    def save_dirty(self) -> None:
        """Save credits, cargo and the design if the sim changed them."""
        sim = self.server.sim
        st = sim.players.get(self.pid) if self.pid is not None else None
        if st is not None and (st.credits_dirty or st.cargo_dirty or st.design_dirty
                               or st.record_dirty):
            ship = sim.ships.get(self.pid) if st.design_dirty else None
            st.credits_dirty = st.cargo_dirty = st.design_dirty = st.record_dirty = False
            self.server.store.put(self.key, design=ship.design if ship else None,
                                  credits=st.credits, cargo=sim.spars.cargo(self.pid),
                                  missions=st.missions_done, vault=st.vault,
                                  unlocked=st.unlocked, blueprints=st.blueprints,
                                  points=st.points, feats=st.feats, kept=st.kept,
                                  advanced=st.advanced, charted=st.charted, treaties=st.treaties,
                                  daily=st.daily, errands=sim.errands_saved(self.pid),
                                  reach=st.reach, known=st.known, clues=st.clues, wins=st.wins,
                                  prey=st.prey, peak=st.peak,
                                  last_pacify_date=st.last_pacify_date,
                                  cloak_backtrace_stacks=st.cloak_backtrace_stacks,
                                  offline_slots=st.offline_slots,
                                  # with the workshop's queue: what a job took and the
                                  # job itself must never be saved one without the other
                                  ship=(sim.ship_state(self.pid, leaving=False)
                                        if self.launched else False))
            if ship is not None and self.state == Session.PLAYING:
                # the client's shipyard starts from its copy of the saved design
                self.send(templates_msg(ship.design))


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


PARTS_PER_FRAME = 12      # 12 x at most 61 bytes: well inside a frame


def parts_msgs(unlocked=(), st=None) -> list[P.Message]:
    """PARTS, in frames of PARTS_PER_FRAME: what the pilot's shipyard builds
    (blueprint parts only once `unlocked`), at what it costs them (`st`:
    their PlayerState). Sent again when that changes."""
    wire = [P.WirePart(int(p.id), p.name, p.abbr, int(p.cat), AD.part_price(st, p.id), p.mass,
                       int(round(p.power * 10)), p.sections, p.blurb)
            for p in SH.PARTS.values() if SH.buildable(p.id, unlocked) and p.id not in SH.BASE_PARTS]
    return in_frames(wire)


def in_frames(wire: list[P.WirePart]) -> list[P.Message]:
    return [P.Parts(wire[i:i + PARTS_PER_FRAME], i, len(wire))
            for i in range(0, len(wire), PARTS_PER_FRAME)]


def catalog_msgs(current: SH.Design | None, credits: int = SH.START_CREDITS,
                 unlocked=(), st=None) -> list[P.Message]:
    """PARTS, FRAMES and TEMPLATES (+ the saved design) for the shipyard."""
    frames = P.Frames(min(0xFFFFFFFF, credits), [
        P.WireFrame(int(f.id), f.name, f.slots, f.structure, f.keel, f.mass, f.cost)
        for f in SH.FRAMES.values() if f.player])
    return [*parts_msgs(unlocked, st), frames, templates_msg(current)]


def templates_msg(current: SH.Design | None) -> P.Templates:
    """TEMPLATES: the starter designs and the player's saved design. Sent
    again mid-game when the server changes the design (a hardpoint fitted, a
    module bought or sold), so the shipyard edits the ship as it now is."""
    return P.Templates([P.WireTemplate(t.name, t.blurb, _wire(t.design)) for t in SH.TEMPLATES],
                       _wire(current) if current is not None else None)


class GameServer:
    def __init__(self, seed: int = 7470, max_players: int = 16,
                 tick_interval: float | None = None, idle_timeout: float = IDLE_TIMEOUT,
                 motd: str = DEFAULT_MOTD,
                 handshake_timeout: float = HANDSHAKE_TIMEOUT,
                 max_pending: int = MAX_PENDING, training_drones: bool = False,
                 data_dir: str | None = None, stock_only: bool = False,
                 site_url: str = "", world: str = "galaxy",
                 fresh_pilots: bool = False, oidc: OidcClient | None = None,
                 max_logins: int = MAX_LOGINS, render_workers: int = 0,
                 raster: str = "numpy", battle_films: str = "off",
                 battle_quota: int = DEFAULT_QUOTA, web_chat: bool = True,
                 start: float | None = None, dynamic_rate: bool | None = None,
                 nightly_films: bool = False, admins: frozenset[str] = frozenset(),
                 growth: tuple[float, ...] = ()) -> None:
        # MOTD goes into every WELCOME; an invalid one would make every join
        # fail at encode time, so refuse it up front.
        if not P.is_valid_text(motd) or len(motd) > P.MAX_STR:
            raise ValueError("motd must be printable ASCII (0x20-0x7E), at most 255 chars")
        # the bodies where they are at `start` (unix time; the server's start
        # in production, so each restart finds the planets moved on)
        # and as big as it has grown (growth.py)
        if data_dir:
            RL.renew(data_dir)           # (the white hole may have come: then it is a new one)
        self.growth = World(f"{data_dir}/world.json" if data_dir else None, growth)
        # and with the last ring, if the invasion has begun (endgame.py)
        self.endgame = EG.Endgame(f"{data_dir}/endgame.json" if data_dir else None)
        self.galaxy = Galaxy(seed, world, ALPHA_EPOCH_UNIX if start is None else start,
                             self.growth.rings, tuple(self.growth.seeds), self.endgame.final(),
                             self.endgame.phase == EG.WON, self.growth.odd_from,
                             self.growth.magnetar_from, self.growth.singular_from,
                             self.growth.systems_from, self.growth.supernova_from,
                             tuple(self.growth.opened_at))
        self.news = News(f"{data_dir}/news.json" if data_dir else None)
        self.policy = AssetPolicy(f"{data_dir}/asset_policy.json" if data_dir else None)
        self.stations = StationBook(f"{data_dir}/stations.json" if data_dir else None)
        self.novae = SNV.Supernovae(f"{data_dir}/supernovae.json" if data_dir else None)
        self.sim = Sim(self.galaxy, training_drones=training_drones, seed=seed,
                       policy=self.policy, stock_only=stock_only, stations=self.stations,
                       shared=SharedBook(f"{data_dir}/shared.json" if data_dir else None),
                       news=self.news, endgame=self.endgame, novae=self.novae)
        if self.growth.opened and self.galaxy.single:
            self.news.post("Command has enough information to approximate the farther reaches: "
                           f"the {size(self.growth.rings)} map is now available.", "map")
        self.site_url = site_url
        self.store = PilotStore(f"{data_dir}/designs.json" if data_dir else None)
        # saved sign-ins are masked with a secret kept out of the data dir: the
        # sign-in client secret. Without one, a per-run secret (they end with
        # the process).
        if oidc is not None and oidc.client_secret:
            wrap = wrap_secret(oidc.client_secret)
        else:
            if oidc is not None:
                log.warning("no sign-in client secret: saved sign-ins end when the server stops")
            wrap = secrets.token_bytes(32)
        self.session_tokens = SessionStore(f"{data_dir}/sessions.json" if data_dir else None, wrap)
        if data_dir:
            log.info("pilot records: %s/designs.json (%d pilots)", data_dir,
                     len(self.store.data))
        else:
            log.warning("no data dir: pilot records are lost when the server stops")
        self.fresh_pilots = fresh_pilots       # dev/test: every join is a new pilot
        self.oidc = oidc                       # None: callsigns are not authenticated
        self.max_logins = max_logins
        self.max_players = max_players
        self.tick_interval = tick_interval if tick_interval is not None else 1.0 / P.TICK_RATE
        self.base_interval = self.tick_interval    # at the full rate
        # (tests that run the clock fast keep the full rate)
        self.dynamic_rate = tick_interval is None if dynamic_rate is None else dynamic_rate
        self.rate = TICK_RATE                      # ticks a second now
        self.work_avg = 0.0                        # s of work a tick, averaged
        self.rate_changed: float | None = None     # monotonic time of the last change
        self.calm_since: float | None = None       # light enough to climb since
        self.overload_logged: float | None = None
        self.view_rate = VIEWS_PER_SEC   # views a second now (less while short of memory or CPU)
        self.load = ContainerLoad()
        self.view_number = 0             # VIEW slots so far (the VIEW's number)
        self.tick_due: float | None = None   # loop time the current tick interval began
        self.render_workers = render_workers
        self.world_cfg = WorldConfig(seed, world, training_drones, stock_only, self.sim.pvp,
                                     raster, self.galaxy.start, self.galaxy.rings,
                                     self.galaxy.seeds, self.galaxy.final, self.galaxy.hole,
                                     self.galaxy.odd_from, self.galaxy.magnetar_from,
                                     self.galaxy.singular_from, self.galaxy.systems_from)
        R.use(raster, warm=render_workers == 0)   # for views rendered here (no workers)
        self.pool: RenderPool | None = None
        # battle films (battles.py): set up in start()
        self.data_dir, self.world = data_dir, world
        self.battle_films, self.battle_quota = battle_films, battle_quota
        self.nightly_films = nightly_films     # films wait for the nightly restart
        self.closed_text = ""                  # the game is closed (nightly.py): why
        self.recorder: Recorder | None = None
        self.films: FilmMaker | None = None
        self.film_task: asyncio.Task | None = None       # an admin's /vidgennow at work
        self.film_library: FilmLibrary | None = None
        self.idle_timeout = idle_timeout
        self.handshake_timeout = handshake_timeout
        self.max_pending = max_pending
        self.motd = motd
        self.web_chat = web_chat               # the website may post to the game's chat
        # pilots' lines, for the website and the PDA; private ones (sign-in only)
        self.chat_feed = CH.ChatFeed(path=f"{data_dir}/chat.json" if data_dir else None)
        self.mail = Mail(f"{data_dir}/mail.json" if data_dir else None)
        self.stations.on_notice = self._station_news
        # chat commands (commands.py)
        self.admins = admins                   # the admins' pilot keys
        self.blocks = CMD.Blocks(f"{data_dir}/bans.json" if data_dir else None)
        self.commands = CMD.Commands(self)
        self.away: dict[str, tuple[str, float]] = {}     # just left: key -> callsign, when that is said
        self.web_talk = WC.WebChat(self, data_dir)       # the website's chat box
        self.pda = Pda(self, data_dir)                   # the pilots' web app
        self.last_ip: dict[str, str] = {}      # pilot key -> address, since the start only
        self.restart_task: asyncio.Task | None = None    # /restart's countdown ...
        self.restart_asked = asyncio.Event()             # ... and its end (__main__.py)
        self.restart_text = CMD.RESTART_TEXT             # what pilots are told as it closes
        self.sessions: set[Session] = set()
        self.server: asyncio.base_events.Server | None = None
        self._tick_task: asyncio.Task | None = None
        self.slow_ticks = 0                    # over budget since the last warning
        self.slow_worst = 0.0                  # (the slowest of them, s)
        self.slow_logged: float | None = None  # monotonic time of that warning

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
    def playing(self) -> list[Session]:
        return [s for s in self.sessions if s.state == Session.PLAYING]

    def player_count(self) -> int:
        return len(self.playing())

    def name_in_use(self, name: str) -> bool:
        low = name.lower()
        return any(s.state == Session.PLAYING and s.name.lower() == low
                   for s in self.sessions)

    def callsign_taken(self, name: str, key: str) -> bool:
        """Whether a callsign is someone else's than the account `key`."""
        return self.store.callsign_owner(name) not in (None, key)

    def rename(self, key: str, old: str, new: str) -> None:
        """An account (not in the game) changes its callsign. Its record goes by
        the account; everything kept by callsign moves along: stations, news
        for them, what they shared or are owed, takedown strikes."""
        self.store.claim(key, new)
        self.stations.rename(old, new)
        self.save_stations()
        self.sim.shared.rename(old, new)
        self.store.rename_beaten(old, new)
        for st in self.sim.players.values():
            for had in (st.wins, st.prey):
                if old.lower() in had:
                    had[new.lower()] = had.pop(old.lower())
        for ship in self.sim.ships.values():         # a boss that will owe them a point
            if old.lower() in ship.fought:
                ship.fought.discard(old.lower())
                ship.fought.add(new.lower())
        self.policy.rename(old, new)
        self.endgame.rename(old, new)
        self.blocks.rename(key, new)
        log.info("callsign changed: %r is now %r (%s)", old, new, key)
        self.broadcast(P.Msg(P.Channel.SYSTEM, f"{old} is now {new}."))

    def account_in_use(self, key: str) -> bool:
        return any(s.state == Session.PLAYING and s.key == key for s in self.sessions)

    def login_count(self, ip: str | None = None) -> int:
        return sum(1 for s in self.sessions if s.state == Session.LOGIN
                   and (ip is None or s.peer.rsplit(":", 1)[0] == ip))

    def join(self, session: Session) -> int:
        return self.sim.add_player(session.name, self.store.credits(session.key),
                                   self.store.cargo(session.key),
                                   self.store.missions(session.key),
                                   self.store.vault(session.key),
                                   self.store.unlocked(session.key),
                                   self.store.blueprints(session.key),
                                   self.store.points(session.key),
                                   self.store.feats(session.key),
                                   self.store.kept(session.key),
                                   self.store.advanced(session.key),
                                   self.store.charted(session.key),
                                   self.store.treaties(session.key),
                                   self.store.daily(session.key),
                                   self.store.errands(session.key),
                                   self.store.reach(session.key),
                                   self.store.known(session.key),
                                   self.store.clues(session.key),
                                   self.store.wins(session.key),
                                   self.store.prey(session.key),
                                   self.store.peak(session.key),
                                   self.store.last_pacify_date(session.key),
                                   self.store.cloak_backtrace_stacks(session.key),
                                   self.store.offline_slots(session.key))

    def leave(self, session: Session) -> None:
        if session.pid is not None:
            session.save_ship()
            session.save_dirty()                # what changed since the last tick
            st = self.sim.players.get(session.pid)
            if st is not None and st.combat["shots"] + st.combat["hit_by"]:
                log.info("player %r combat: %s", session.name,
                         " ".join(f"{k} {v}" for k, v in st.combat.items()))
            if session.delays.count:
                log.info("player %r views: %s", session.name, session.delays)
            self.sim.remove_player(session.pid)
            self.away[session.key] = (session.name, time.monotonic() + AWAY_S)
            log.info("player %r (id %d) left", session.name, session.pid)

    # ---- who comes and goes, in the chat
    def signed_in(self, session: Session) -> None:
        """Tell the others, unless it is only a lost connection come back."""
        if self.away.pop(session.key, None) is None:
            self._note(session.name, "signed in", but=session)

    def _signed_out(self) -> None:
        """Those who have been gone for AWAY_S have signed out."""
        now = time.monotonic()
        for key in [k for k, (_, due) in self.away.items() if due <= now]:
            self._note(self.away.pop(key)[0], "signed out")

    def _note(self, name: str, text: str, but: Session | None = None) -> None:
        for s in self.playing():
            if s is not but:
                s.send(P.Chat(P.CHAT_NOTE, name, text))
        self.chat_feed.add(name, text, note=True)

    # ---- lifecycle
    async def start(self, host: str = "0.0.0.0", port: int = P.DEFAULT_PORT) -> int:
        if self.render_workers > 0 and self.pool is None:
            self.pool = RenderPool(self.render_workers, self.world_cfg, self._deliver_view,
                                   self._pool_failed)
        if self.recorder is None and self.film_library is None:
            self.recorder, self.films, self.film_library = start_films(
                self.data_dir, self.battle_films, self.battle_quota, self.films_wait, self.world,
                self.nightly_films)
        self.server = await asyncio.start_server(self._handle, host, port)
        self._tick_task = asyncio.create_task(self._tick_loop())
        return self.server.sockets[0].getsockname()[1]

    def save_stations(self, force: bool = False) -> None:
        """Player stations (stations.py): their damage and place, and any change;
        and the chat."""
        self.chat_feed.save()
        if self.endgame.phase == EG.OPEN:
            self.endgame.checkpoint()
        if self.stations.path is None:
            return
        if self.sim.station_ships:
            SN.save_hulls(self.sim)
        self.stations.save(force)

    async def close_game(self, text: str) -> None:
        """Stop the world and save it: every pilot is saved and sent off with
        `text`, and so is whoever connects from now on. The port stays open,
        and the film maker is left to finish its queue (nightly.py)."""
        self.closed_text = text
        if self._tick_task:
            self._tick_task.cancel()
            try:
                await self._tick_task
            except asyncio.CancelledError:
                pass
            self._tick_task = None
        for s in list(self.sessions):
            if s.state not in (Session.CLOSED, Session.HANDSHAKE):
                s.reject(RejectReason.RESTARTING, text)
                s.close()
        self.save_stations(force=True)
        if self.recorder is not None:
            self.recorder.close()
            self.recorder = None
        if self.pool is not None:                # its cores are for the films now
            pool, self.pool = self.pool, None
            await asyncio.get_running_loop().run_in_executor(None, pool.close)

    async def stop(self) -> None:
        if self.restart_task is not None:
            self.restart_task.cancel()
        if self._tick_task:
            self._tick_task.cancel()
            try:
                await self._tick_task
            except asyncio.CancelledError:
                pass
        self.save_stations()
        await self.pda.stop()
        for s in list(self.sessions):
            s.close()
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        if self.pool is not None:
            await asyncio.get_running_loop().run_in_executor(None, self.pool.close)
            self.pool = None
        if self.recorder is not None:
            self.recorder.close()
        if self.films is not None:
            await asyncio.get_running_loop().run_in_executor(None, self.films.close)
            self.films = None

    def film_battle(self, pid: int) -> None:
        """ACTION 11: the pilot asks for the film of the battle they were
        just in (offered for battles.OFFER_TICKS after it ends)."""
        if self.recorder is None:
            text = "Battle films are off on this server."
        else:
            text = self.recorder.keep(pid, self.sim.ticks)
        self.sim.send(pid, P.Msg(P.Channel.SYSTEM, text))

    def films_wait(self) -> bool:
        """Battle films hold off while the container is short of CPU or
        memory (FilmMaker's thread asks)."""
        return any(x is not None and x >= FILM_BUSY for x in (self.load.cpu, self.load.memory))

    # ---- chat (chat.py)
    def chat(self, sender: str, text: str, origin: int | None = None,
             web: bool = False) -> None:
        """A cleaned line to every player past WELCOME (echoed to its
        sender, `origin`), and a pilot's to the website's feed too. One from
        the website or a PDA may be longer: a calculator gets it in pieces."""
        base = P.CHAT_WEB if web else 0
        for s in list(self.sessions):
            if s.state == Session.PLAYING:
                for part in WC.pieces(text):
                    s.send(P.Chat(base | (P.CHAT_OWN if s.pid == origin and not web else 0),
                                  sender, part))
        self.chat_feed.add(sender, text, web=web)

    def private(self, sender: str, to: str, text: str) -> bool:
        """A private message between two accounts (their keys). True: they are in
        the game, and have it. It is kept either way (mail.py)."""
        there = next((s for s in self.playing() if s.key == to), None)
        name = self.store.callsign(sender) or "?"
        if there is not None:
            self._pm(there, name, text)
            there.last_pm_from = name
        self.mail.send(sender, to, text, read=there is not None)
        log.info("private message %s to %s", name, self.store.callsign(to))
        return there is not None

    @staticmethod
    def _pm(s: Session, name: str, text: str) -> None:
        for part in WC.pieces(text, CMD.PM_MARK):
            s.send(P.Chat(0, name, part))

    def deliver_mail(self, s: Session) -> None:
        """A pilot launches: what was written to them meanwhile."""
        got = self.mail.unread(s.key) if self.oidc is not None else []
        for x in got[-MAIL_AT_LAUNCH:]:
            sender_name = self.store.callsign(x["a"]) or "(gone)"
            self._pm(s, sender_name, x["text"])
            s.last_pm_from = sender_name
        if len(got) > MAIL_AT_LAUNCH:        # (those stay unread)
            s.send(P.Msg(P.Channel.SYSTEM, f"{len(got) - MAIL_AT_LAUNCH} older messages are on your PDA "
                                           "(the website's /pda)."))
        self.mail.seen(got[-MAIL_AT_LAUNCH:])

    def _station_news(self, name: str, text: str, key: str) -> None:
        """What a pilot who is away is told of their station: on the PDA too."""
        who = self.store.callsign_owner(name) if self.oidc is not None else None
        if who is not None:
            self.mail.alert(who, text, key)

    def post_web_chat(self, text: str, ip: str, name: str = CH.WEB_NAME) -> str | None:
        """A line from the website (after WebChat's limits), as `name`: the cleaned line,
        "" if nothing was left to send, or None if it may not be sent (web
        chat is off, or the address is banned)."""
        if not self.web_chat or self.blocks.ip_refusal(ip) is not None:
            return None
        text = CH.clean(text, WC.MAX_LINE)
        if text:
            log.info("chat %s (web %s): %s", name, ip, text)
            self.chat(name, text, web=True)
        return text

    def chat_json(self, after: int, history: bool = False) -> bytes:
        if history:
            return self.chat_feed.history_body(self.web_chat)
        return self.chat_feed.body(after, self.web_chat)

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
        if self.endgame.over and not self.restart_asked.is_set():     # reality.renew, at the next start
            log.warning("the white hole: starting again")
            self.restart_text = EG.OVER_TEXT
            self.restart_asked.set()
        if self.away:
            self._signed_out()
        if self.sim.every(STATION_SAVE_TICKS):
            self.save_stations()
        if self.recorder is not None:
            self.recorder.observe(self.sim)
            for pid, text in self.recorder.take_notices():
                self.sim.send(pid, P.Msg(P.Channel.SYSTEM, text))
        self.sim.begin_output()
        try:
            for s in list(self.sessions):
                try:
                    s.on_tick()
                except Exception:
                    # one broken session must not starve everyone else's tick
                    log.exception("%s: tick output failed, dropping", s.peer)
                    s.close(abort=True)
        finally:
            self.sim.end_output()

    def since_tick(self) -> float:
        """Seconds since the current tick interval began (when the last
        tick was due), for steering that takes effect between ticks."""
        if self.tick_due is None:
            return 0.0
        return asyncio.get_running_loop().time() - self.tick_due

    def view_slot(self) -> None:
        """One VIEW for every player, of the world after this tick
        (view_rate of these a second)."""
        self.view_number = (self.view_number + 1) & 0xFFFF
        if self.pool is not None and not self.pool.broken:
            self.pool.begin_slot(self.sim)
        else:
            self.sim.begin_output()
        try:
            for s in list(self.sessions):
                try:
                    s.send_view(self.view_number)
                except Exception:
                    log.exception("%s: view output failed, dropping", s.peer)
                    s.close(abort=True)
        finally:
            self.sim.end_output()

    def _deliver_view(self, pid: int, serial: int, number: int, frames: bytes) -> None:
        """A view back from a render worker."""
        st = self.sim.players.get(pid)
        if st is None or st.serial != serial:
            return                               # they left meanwhile
        for s in self.sessions:
            if s.pid == pid and s.state == Session.PLAYING:
                s.send_frames(frames)
                return

    def _pool_failed(self) -> None:
        # views go inline from now on; each player's sprite pool is rebuilt
        # from scratch (the dead worker held the server's copy of it)
        for st in self.sim.players.values():
            st.sprites = SpriteCache()

    def track_load(self, memory: float | None, cpu: float | None) -> bool:
        """Sets view_rate from the container's memory and CPU use (shares of
        its limits; None: unknown). True when the rate changed."""
        known = [x for x in (memory, cpu) if x is not None]
        load = max(known) if known else 0.0
        rate = VIEWS_PER_SEC
        for share, r in SHED_STEPS:          # the lowest step reached
            if load >= share:
                rate = r
        if rate > self.view_rate:            # up: one step, and only past the margin
            step = next(i for i, (_, r) in enumerate(SHED_STEPS) if r == self.view_rate)
            if load < SHED_STEPS[step][0] - SHED_HYSTERESIS:
                rate = SHED_STEPS[step - 1][1] if step else VIEWS_PER_SEC
            else:
                rate = self.view_rate
        if rate == self.view_rate:
            return False
        what = f"memory {'?' if memory is None else f'{memory:.0%}'}, CPU {'?' if cpu is None else f'{cpu:.0%}'}"
        if rate < self.view_rate:
            log.warning("container at %s: %d VIEWs a second until it recovers", what, rate)
        else:
            log.info("container load down (%s): %d VIEWs a second", what, rate)
        self.view_rate = rate
        return True

    def track_rate(self, took: float, now: float | None = None) -> bool:
        """Average the tick's work and step the tick rate down (struggling)
        or back up (recovered); True when it changed."""
        if not self.dynamic_rate:
            return False
        now = time.monotonic() if now is None else now
        k = min(1.0, self.tick_interval / RATE_AVERAGE_S)
        self.work_avg += (took - self.work_avg) * k
        share = self.work_avg / self.tick_interval
        held = self.rate_changed is not None and now - self.rate_changed < RATE_HOLD_S
        step = TICK_RATES.index(self.rate)
        if share >= RATE_STRUGGLE:
            self.calm_since = None
            if step + 1 < len(TICK_RATES):
                if held:
                    return False
                self._set_rate(TICK_RATES[step + 1], now)
                log.warning("server struggling (tick work %.1f ms of %.1f ms): tick rate %d -> "
                            "%d a second", self.work_avg * 1000, self.tick_interval * 1000,
                            TICK_RATES[step], self.rate)
                self.broadcast(P.Msg(P.Channel.ALERT, f"Server under load: {self.rate} ticks "
                                                      "a second for now."))
                return True
            if self.overload_logged is None or now - self.overload_logged >= OVERLOAD_LOG_S:
                if self.overload_logged is None:
                    self.broadcast(P.Msg(P.Channel.ALERT, "Server overloaded: expect lag."))
                self.overload_logged = now
                log.error("server overloaded: tick work %.1f ms of %.1f ms at %d ticks a second "
                          "(the lowest rate)", self.work_avg * 1000, self.tick_interval * 1000,
                          self.rate)
            return False
        if step == 0:
            self.calm_since = None
            return False
        faster = self.base_interval * TICK_RATE / TICK_RATES[step - 1]
        if self.work_avg >= RATE_RECOVER * faster:
            self.calm_since = None
            return False
        if self.calm_since is None:
            self.calm_since = now
        if now - self.calm_since < RATE_RECOVER_S or held:
            return False
        was = self.rate
        self._set_rate(TICK_RATES[step - 1], now)
        self.overload_logged = None
        log.info("server load eased (tick work %.1f ms): tick rate %d -> %d a second",
                 self.work_avg * 1000, was, self.rate)
        self.broadcast(P.Msg(P.Channel.SYSTEM, f"Server load eased: {self.rate} ticks a second."))
        return True

    def _set_rate(self, rate: int, now: float) -> None:
        self.rate = rate
        self.tick_interval = self.base_interval * TICK_RATE / rate
        self.sim.set_rate(rate)
        self.rate_changed = now
        self.calm_since = None

    def broadcast(self, msg: P.Message) -> None:
        """A message to every player past WELCOME."""
        for s in list(self.sessions):
            if s.state == Session.PLAYING:
                s.send(msg)

    def note_tick_time(self, took: float, now: float | None = None) -> None:
        """Warn when a tick's work (the simulation, publishing it to the
        render workers, the view slot at its start) overran its interval.
        The first overrun is logged at once; after that at most one line
        every SLOW_TICK_LOG_S, counting the slow ticks in between."""
        if took <= self.tick_interval:
            return
        now = time.monotonic() if now is None else now
        self.slow_ticks += 1
        self.slow_worst = max(self.slow_worst, took)
        if self.slow_logged is not None and now - self.slow_logged < SLOW_TICK_LOG_S:
            return
        budget = self.tick_interval * 1000
        if self.slow_ticks == 1:
            log.warning("tick %d took %.1f ms (budget %.1f ms)", self.sim.ticks,
                        took * 1000, budget)
        else:
            log.warning("tick %d took %.1f ms (budget %.1f ms); %d slow ticks in the "
                        "last %.0f s, the slowest %.1f ms", self.sim.ticks, took * 1000,
                        budget, self.slow_ticks, now - self.slow_logged,
                        self.slow_worst * 1000)
        self.slow_ticks, self.slow_worst, self.slow_logged = 0, 0.0, now

    async def _tick_loop(self) -> None:
        loop = asyncio.get_running_loop()
        next_t = loop.time()
        due = 0                          # ticks until the next VIEW
        while True:
            next_t += self.tick_interval
            self.tick_due = next_t - self.tick_interval   # INPUTs count from here
            work0 = time.perf_counter()
            try:
                self.tick()
            except Exception:  # pragma: no cover - keep the world running
                log.exception("tick failed")
            if self.sim.every(LOAD_SAMPLE_TICKS):
                self.load.sample()
                if self.track_load(self.load.memory, self.load.cpu):
                    due = 0              # a new rate starts with a view now
            # a VIEW every tick, or every rate / view_rate ticks while
            # the container is short of memory or CPU
            if due <= 0:
                self.view_slot()
                due = max(1, round(self.rate / self.view_rate))
            due -= 1
            took = time.perf_counter() - work0
            self.note_tick_time(took)
            if self.track_rate(took):
                next_t = loop.time() + self.tick_interval
            delay = next_t - loop.time()
            if delay < -1.0:              # fell far behind: resync
                next_t = loop.time()
                delay = 0
            await asyncio.sleep(max(0.0, delay))
