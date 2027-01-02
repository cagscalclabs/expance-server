"""ExpanCE wire protocol 1.5 (X.Y = release.revision): framing plus encode/decode for every message.

PROTOCOL.md (repo root) is the authoritative spec; this module mirrors it.
All integers are little-endian. A frame is ``u16 length`` (type + payload,
1..1024) followed by ``u8 type`` and the payload.
"""
from __future__ import annotations

import hashlib
import hmac
import struct
from dataclasses import dataclass, field
from enum import IntEnum, IntFlag
from typing import ClassVar

from . import clock

# X.Y versioning: X (major) only changes on a formal release, Y (minor) on
# every private revision. Until release, peers require an exact X.Y match.
PROTO_MAJOR = 1
PROTO_MINOR = 42
PROTO_VERSION = (PROTO_MAJOR, PROTO_MINOR)
DEFAULT_PORT = 7470
TICK_RATE = clock.TICK_RATE   # ticks (and VIEWs) a second
MAX_FRAME = 1024          # max value of the u16 length field
MAX_BODIES = 32           # SECTOR count limit
BODY_NAME_MAX = 12        # SECTOR body names (32 named bodies fit one frame)
MAX_NAME = 16
MAX_STR = 255
GALAXY_SIZE = 256         # sectors per axis
FIX_ONE = 65536           # fix32: light-seconds with 16 fraction bits
NSECT = 6
MAX_SLOTS = 5             # per section in a design (1.34)
MAX_WEAPONS = 8           # STATUS weapon list
MAX_EXTRA = 2             # STATUS: locks besides the target (1.32)
MAX_CONTACTS = 16
MAX_SCAN = 49             # LONGSCAN entries
MAX_SYSTEMS = 8           # POWER systems
MAX_ASSET_TAG = 31
MAX_MODEL_VERTS = 64
MAX_MODEL_EDGES = 128
MAX_MESH_FACES = 96       # mesh models (format 3): triangles
MAX_MESH_EDGES = 64       # mesh models: optional detail lines
FACE_TWO_SIDED = 0x80     # face colour byte: draw from both sides
FACE_COLOR_MASK = 0x1F
MAX_TEXTURE = 64          # texture width/height
MAX_ASSET_LEN = 3 + MAX_TEXTURE * MAX_TEXTURE   # largest asset value (a texture)
TRANSPARENT = 255         # texture pixel: nothing here
ASSET_CHUNK_HDR = 5       # ASSET: u8 tag, u16 total, u16 at
SPRITE_POOL = 16384       # client sprite pool, bytes
SPRITE_SLOTS = 64
MAX_SPRITE_DIM = 255
SPRITE_CACHE = 0x01       # SPRITE flags: stable, keep it resident
SPRITE_SCALE_SHIFT = 1    # flags bits 1-2: blit scale log2 (1, 2, 4, 8)
SPRITE_HDR = 10           # SPRITE: slot, flags, w, h, u16 base, u16 len, u16 at
SPRITE_COLORS = 16        # a sprite's colour table (4 bits per pixel)
ART_BASE = 20             # palette 20..255: the art palette (PALETTE)
ART_COLORS = 256 - ART_BASE
MAX_NOTICE = 600          # NOTICE body text
MAX_CHAT = 64             # CHAT text
CHAT_WEB = 0x01           # CHAT flags: from the website
CHAT_OWN = 0x02           #   your own message, echoed back
CHAT_NOTE = 0x04          #   not said by them, but of them: "KAI signed in" (1.40)
ASSET_MAGIC = b"ExpanCEASSETS"
MAX_PRIMS = 120           # VIEW primitive count
MAX_SLIDES = 24           # VIEW slide runs
SLIDE_ONE = 32            # a slide share of 1: moves as the stars do
VIEW_W, VIEW_H = 320, 192
VIEW_R_MAX = 600          # DISC/RING radius clamp
NUM_COLORS = 20           # palette indices 0..19


class ProtocolError(Exception):
    """Malformed frame or payload. The connection must be closed."""


class UnknownMessage(Exception):
    """Frame type with no known decoder (skippable after WELCOME)."""

    def __init__(self, msg_type: int):
        super().__init__(f"unknown message type 0x{msg_type:02x}")
        self.msg_type = msg_type


class MsgType(IntEnum):
    HELLO = 0x01
    PING = 0x02
    BYE = 0x03
    PROOF = 0x04
    INPUT = 0x10
    SCAN = 0x12
    ACTION = 0x13
    VIEW_ACK = 0x14
    POWER_SET = 0x15
    COURSE = 0x16
    TRADE = 0x17
    TARGET = 0x18
    SYSTEMS_OP = 0x19
    CHAT_SEND = 0x1A
    PANEL_OP = 0x1B
    UI_ACK = 0x1C
    DESIGN = 0x20
    ASSET = 0x21
    ASSET_MANIFEST = 0x22
    WELCOME = 0x81
    REJECT = 0x82
    PONG = 0x83
    LOGIN = 0x84
    TOKENS = 0x85
    CHALLENGE = 0x86
    SECTOR = 0x90
    STATUS = 0x92
    EVENT = 0x93
    MESSAGE = 0x94
    LONGSCAN = 0x95
    VIEW = 0x96
    CONTACTS = 0x97
    POWER = 0x98
    SPRITE = 0x99
    PALETTE = 0x9A
    NOTICE = 0x9B
    CHAT = 0x9C
    PARTS = 0xA0
    DESIGN_RESULT = 0xA1
    FRAMES = 0xA2
    TEMPLATES = 0xA3
    ASSET_RESULT = 0xA4
    MARKET = 0xA5
    SYSTEMS = 0xA6
    PART = 0xA7
    PANEL = 0xA8
    HINT = 0xA9
    UI = 0xAA


class RejectReason(IntEnum):
    BAD_VERSION = 1
    BAD_NAME = 2
    SERVER_FULL = 3
    NAME_IN_USE = 4
    LOGIN_FAILED = 5         # sign-in denied, expired, or the login service failed
    RESTARTING = 7           # the nightly restart: try again in a few minutes
    NAME_OWNED = 6           # the callsign is another account's (or the account has another)
    REMOVED = 8              # kicked or banned by an admin (commands.py)


class Controls(IntFlag):
    NONE = 0
    PITCH_UP = 0x0001
    PITCH_DOWN = 0x0002
    YAW_LEFT = 0x0004
    YAW_RIGHT = 0x0008
    ROLL_LEFT = 0x0010
    ROLL_RIGHT = 0x0020
    FIRE = 0x0100
    ALL = 0x013F


class Action(IntEnum):
    NEXT_WEAPON = 1
    ENGAGE = 2           # X,T,θ,n: lock the next contact and engage it, or disengage
    TOGGLE_CAMERA = 3
    ALL_STOP = 4
    SPEED_UP = 5
    SPEED_DOWN = 6
    WARP = 7
    CANCEL_COURSE = 8
    DOCK_ORBIT = 9
    FIRE_AT_WILL = 10
    FILM_BATTLE = 11
    MODE_ATK_Z80 = 12    # combat modes (kept; used while engaged)
    MODE_ATK_EZ80 = 13
    MODE_DEFENSE = 14
    CLOAK = 15           # the cloaking device on / off (1.26)
    INTERPOSE = 16       # the QI Drive: jump to the course that is set (1.27)
    MULTI_TARGET = 17    # one lock at a time, or as many as the sensors keep (1.32)
    SHIELDS_EQUAL = 18   # share the shields' charge equally between the facets (1.33)
    SHIELDS_FACE = 19    # ... or keep it on those that face the locked ships, until 18
    POINT_DEFENSE = 20   # lasers with Efficiency shoot down incoming rounds, on / off (1.39)


class System(IntEnum):
    ENGINES = 0
    SHIELDS = 1
    SENSORS = 2
    WEAPONS = 3
    COOLING = 4
    RCS = 5
    LIFE = 6


class AssetTag(IntEnum):
    """Players customise only their own ship (and their own colours).
    Tags 1-6 (scenery in early 1.3 drafts) are retired; other tags are
    refused."""
    SHIP = 0
    PALETTE = 7


class AssetFormat(IntEnum):
    MODEL = 1       # wireframe: vertices + edges
    TEXTURE = 2
    MESH = 3        # solid: vertices + triangles (+ optional detail edges)
    PALETTE = 4     # art palette: u8 count, count x RGB


class BodyKind(IntEnum):
    STAR = 1
    PLANET = 2
    STATION = 3
    ASTEROIDS = 4
    NEBULA = 5
    BLACK_HOLE = 6       # a star that collapsed: no light, a crushing pull


class ContactKind(IntEnum):
    PLAYER = 1
    HOSTILE = 2
    NEUTRAL = 3
    ROCKET = 4
    STATION = 6
    CACHE = 7            # a credit cache (salvage) to fly through
    STARBASE = 8         # a pilot-built station (an entity: lockable, attackable)
    FRIEND = 9           # an ally: a member of your starbase, or who flies with you by treaty (1.40)
    FOE = 10             # a pilot who attacked you lately (1.40)


class StatusFlags(IntFlag):
    NONE = 0
    WARPING = 0x01
    DOCKED = 0x02
    COURSE = 0x04
    THIRD_PERSON = 0x08
    OVERHEAT = 0x10
    BROWNOUT = 0x20
    ORBIT = 0x40
    DESTROYED = 0x80


class StatusFlags2(IntFlag):
    """STATUS `flags2` (after `credits`)."""
    NONE = 0
    BLACKOUT = 0x01      # out of power: every system down until the capacitor is at 25 %
    SALVO = 0x02         # fire at will under way
    ENGAGED = 0x04       # locked and following (X,T,θ,n)
    MODE = 0x18          # combat mode, bits 3-4 (>> MODE_SHIFT): 0 ATK Z80, 1 ATK eZ80, 2 DEFENSE
    COLLIDE = 0x20       # on course into a planet, moon or star, too fast to stop short (1.23)
    CLOAKED = 0x40       # hidden by the cloaking device (1.26)
    CLOAK_WAIT = 0x80    # switched on, but shown until the guns are cold


class Orders(IntFlag):
    """STATUS `orders` (its last byte, 1.41): what the pilot has switched on."""
    NONE = 0
    SHIELDS_FACE = 0x01  # shields kept toward the locked ships (ACTION 19), not shared equally
    POINT_DEFENSE = 0x02
    CLAIMED = 0x80       # not an order: with DESTROYED, a black hole's centre has the ship (1.42)


HULL_ERR = 255           # CONTACTS `hull`, STATUS `target_hull`: the reading fails (1.26)
SCAN_ERR = 255           # LONGSCAN `vex`: the same
COST_POINTS = 1 << 31    # PART upgrade `cost`: the rest is stealth points, not credits (1.26)
MODE_SHIFT = 3           # StatusFlags2.MODE's low bit


class WelcomeFlags(IntFlag):
    NONE = 0
    HAS_DESIGN = 0x01


class EventKind(IntEnum):
    HIT = 1
    DESTROYED = 2
    WARP_ENGAGED = 3
    SECTOR_ENTERED = 4
    DOCKED = 5
    RESPAWN = 6
    LAUNCHED = 7
    WARP_DROPPED = 8
    COURSE_COMPLETE = 9
    CREDITS = 10
    HIT_DEALT = 11       # to the attacker: its shot hit `a`


class WarpDrop(IntEnum):
    PILOT = 0
    POWER = 1
    ENGINE = 2
    AUTOPILOT = 3
    RIM = 4
    GRAVITY = 5          # a gravity well collapsed the bubble
    HEAT = 6             # (no longer sent: a star's heat does not end warp)


class CreditReason(IntEnum):
    BOUNTY = 1
    MISSION = 2
    REFUND = 3
    SALVAGE = 4          # a credit cache picked up
    DAILY = 5            # the daily pay


class Channel(IntEnum):
    SYSTEM = 0
    MISSION = 1
    HAIL = 2
    ALERT = 3            # a contact turned hostile


class WeaponState(IntEnum):
    OK = 0
    DAMAGED = 1
    OFFLINE = 2          # knocked out
    OVERHEATED = 3
    OFF = 4              # switched off by the pilot
    SCRAMBLED = 5        # back in some seconds


class Op(IntEnum):
    LINE = 1
    DOT = 2
    DISC = 3
    RING = 4
    BRACKET = 5
    ARROW = 6
    CROSS = 7
    SPRITE = 8      # a sprite from the client's pool, top-left at (x, y)


OP_SIZES = {Op.LINE: 9, Op.DOT: 6, Op.DISC: 7, Op.RING: 7, Op.BRACKET: 6,
            Op.ARROW: 2, Op.CROSS: 6, Op.SPRITE: 5}   # payload bytes after the op byte


class Color(IntEnum):
    SPACE = 0
    WHITE = 1
    DIM = 2
    GREY = 3
    YELLOW = 4
    ORANGE = 5
    RED = 6
    GREEN = 7
    CYAN = 8
    BLUE = 9
    PURPLE = 10
    PANEL = 11
    DKRED = 12
    DKGREEN = 13
    BROWN = 14
    PINK = 15
    DKBLUE = 16
    DKCYAN = 17
    LTBLUE = 18
    DKPURPLE = 19


def is_valid_text(s: str) -> bool:
    """True if every char is printable ASCII 0x20..0x7E."""
    return all(0x20 <= ord(c) <= 0x7E for c in s)


# --------------------------------------------------------------------------
# primitive writers / readers
# --------------------------------------------------------------------------

class Writer:
    def __init__(self) -> None:
        self.buf = bytearray()

    def u8(self, v: int) -> "Writer":
        if not 0 <= v <= 0xFF:
            raise ValueError(f"u8 out of range: {v}")
        self.buf.append(v)
        return self

    def i8(self, v: int) -> "Writer":
        if not -0x80 <= v <= 0x7F:
            raise ValueError(f"i8 out of range: {v}")
        self.buf += struct.pack("<b", v)
        return self

    def u16(self, v: int) -> "Writer":
        if not 0 <= v <= 0xFFFF:
            raise ValueError(f"u16 out of range: {v}")
        self.buf += struct.pack("<H", v)
        return self

    def i16(self, v: int) -> "Writer":
        if not -0x8000 <= v <= 0x7FFF:
            raise ValueError(f"i16 out of range: {v}")
        self.buf += struct.pack("<h", v)
        return self

    def u24(self, v: int) -> "Writer":
        if not 0 <= v <= 0xFFFFFF:
            raise ValueError(f"u24 out of range: {v}")
        self.buf += v.to_bytes(3, "little")
        return self

    def u32(self, v: int) -> "Writer":
        if not 0 <= v <= 0xFFFFFFFF:
            raise ValueError(f"u32 out of range: {v}")
        self.buf += struct.pack("<I", v)
        return self

    def i32(self, v: int) -> "Writer":
        if not -0x80000000 <= v <= 0x7FFFFFFF:
            raise ValueError(f"i32 out of range: {v}")
        self.buf += struct.pack("<i", v)
        return self

    def str(self, s: str) -> "Writer":
        if not is_valid_text(s):
            raise ValueError(f"string has non-printable-ASCII chars: {s!r}")
        data = s.encode("ascii")
        if len(data) > MAX_STR:
            raise ValueError("string longer than 255 bytes")
        self.buf.append(len(data))
        self.buf += data
        return self

    def raw(self, b: bytes) -> "Writer":
        self.buf += b
        return self


class Reader:
    def __init__(self, data: bytes) -> None:
        self.data = bytes(data)
        self.pos = 0

    def _take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise ProtocolError("truncated payload")
        out = self.data[self.pos:self.pos + n]
        self.pos += n
        return out

    def u8(self) -> int:
        return self._take(1)[0]

    def i8(self) -> int:
        return struct.unpack("<b", self._take(1))[0]

    def u16(self) -> int:
        return struct.unpack("<H", self._take(2))[0]

    def i16(self) -> int:
        return struct.unpack("<h", self._take(2))[0]

    def u24(self) -> int:
        return int.from_bytes(self._take(3), "little")

    def u32(self) -> int:
        return struct.unpack("<I", self._take(4))[0]

    def i32(self) -> int:
        return struct.unpack("<i", self._take(4))[0]

    def str(self) -> str:
        n = self.u8()
        # latin-1 is lossless; callers validate charset where it matters
        # (e.g. HELLO name -> REJECT bad name rather than a dropped link).
        return self._take(n).decode("latin-1")

    def raw(self, n: int) -> bytes:
        return self._take(n)

    def rest(self) -> bytes:
        return self._take(len(self.data) - self.pos)

    @property
    def remaining(self) -> int:
        return len(self.data) - self.pos


# --------------------------------------------------------------------------
# messages
# --------------------------------------------------------------------------

REGISTRY: dict[int, type["Message"]] = {}


class Message:
    TYPE: ClassVar[int]

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        if "TYPE" in cls.__dict__:
            REGISTRY[cls.TYPE] = cls

    def write(self, w: Writer) -> None:  # pragma: no cover - trivial default
        pass

    @classmethod
    def read(cls, r: Reader) -> "Message":
        return cls()


# ---- shared: design blob ----------------------------------------------------

@dataclass(frozen=True)
class WireDesign:
    frame: int
    slots: tuple[tuple[int, ...], ...]

    def write(self, w: Writer) -> None:
        if len(self.slots) != NSECT:
            raise ValueError("design needs 6 sections")
        w.u8(self.frame)
        for row in self.slots:
            if len(row) > MAX_SLOTS:
                raise ValueError("too many slots")
            w.u8(len(row))
            for p in row:
                w.u8(p)

    @classmethod
    def read(cls, r: Reader) -> "WireDesign":
        frame = r.u8()
        rows = []
        for _ in range(NSECT):
            n = r.u8()
            if n > MAX_SLOTS:
                raise ProtocolError("design: too many slots")
            rows.append(tuple(r.u8() for _ in range(n)))
        return cls(frame, tuple(rows))


# ---- client -> server -----------------------------------------------------

# Saved sign-in (1.14): TOKENS gives the client a session ID and a session
# key. HELLO names the ID; the server answers with a CHALLENGE nonce and the
# client proves it holds the key (PROOF) without sending it. The key crosses
# the wire once, in TOKENS.
SESSION_ID_LEN = 8       # HELLO / TOKENS: which saved sign-in (not a secret)
SESSION_KEY_LEN = 32     # TOKENS: the saved sign-in's key (secret)
NONCE_LEN = 16           # CHALLENGE
PROOF_LEN = 32           # PROOF: an HMAC-SHA256
PROOF_LABEL = b"EXPANCE-PROOF"


def session_proof(key: bytes, nonce: bytes, session_id: bytes, name: str) -> bytes:
    """PROOF's mac: HMAC-SHA256 keyed with the session key over
    "EXPANCE-PROOF" | nonce | session ID | u8 name length | name."""
    raw = name.encode("ascii")
    return hmac.new(key, PROOF_LABEL + nonce + session_id + bytes([len(raw)]) + raw,
                    hashlib.sha256).digest()


@dataclass
class Hello(Message):
    """HELLO, naming the saved sign-in this client holds for the server (if
    any). The ID is not a secret: the key behind it is proven with PROOF."""
    TYPE: ClassVar[int] = MsgType.HELLO
    major: int = PROTO_MAJOR
    minor: int = PROTO_MINOR
    name: str = ""
    session_id: bytes = b""

    def write(self, w):
        w.u8(self.major).u8(self.minor).str(self.name)
        if (self.major, self.minor) == PROTO_VERSION:     # (older HELLOs differ)
            if len(self.session_id) not in (0, SESSION_ID_LEN):
                raise ValueError("HELLO: bad session ID length")
            w.u8(len(self.session_id)).raw(self.session_id)

    @classmethod
    def read(cls, r):
        major, minor, name = r.u8(), r.u8(), r.str()
        if (major, minor) != PROTO_VERSION:
            return cls(major, minor, name)       # answered with REJECT 1 either way
        n = r.u8()
        if n not in (0, SESSION_ID_LEN):
            raise ProtocolError("HELLO: bad session ID length")
        return cls(major, minor, name, r.raw(n))


@dataclass
class Proof(Message):
    """PROOF: the answer to CHALLENGE (see session_proof)."""
    TYPE: ClassVar[int] = MsgType.PROOF
    mac: bytes = b""

    def write(self, w):
        if len(self.mac) != PROOF_LEN:
            raise ValueError("PROOF: bad length")
        w.raw(self.mac)

    @classmethod
    def read(cls, r):
        return cls(r.raw(PROOF_LEN))


@dataclass
class Ping(Message):
    TYPE: ClassVar[int] = MsgType.PING
    token: int = 0

    def write(self, w):
        w.u16(self.token)

    @classmethod
    def read(cls, r):
        return cls(r.u16())


@dataclass
class Bye(Message):
    TYPE: ClassVar[int] = MsgType.BYE


@dataclass
class Input(Message):
    TYPE: ClassVar[int] = MsgType.INPUT
    seq: int = 0
    controls: int = 0
    t: int = 0              # client clock (ms, wrapping) when it sent this

    def write(self, w):
        w.u8(self.seq).u16(int(self.controls)).u16(self.t & 0xFFFF)

    @classmethod
    def read(cls, r):
        return cls(r.u8(), r.u16(), r.u16())


@dataclass
class Scan(Message):
    TYPE: ClassVar[int] = MsgType.SCAN


@dataclass
class ActionMsg(Message):
    TYPE: ClassVar[int] = MsgType.ACTION
    action: int = 0

    def write(self, w):
        w.u8(int(self.action))

    @classmethod
    def read(cls, r):
        return cls(r.u8())


@dataclass
class ViewAck(Message):
    """VIEW_ACK (0x14): newest VIEW tick the client has consumed."""
    TYPE: ClassVar[int] = MsgType.VIEW_ACK
    tick: int = 0

    def write(self, w):
        w.u16(self.tick)

    @classmethod
    def read(cls, r):
        return cls(r.u16())


@dataclass
class PowerSet(Message):
    """POWER_SET (0x15): allocation level 0..10 for one system."""
    TYPE: ClassVar[int] = MsgType.POWER_SET
    system: int = 0
    level: int = 10

    def write(self, w):
        w.u8(int(self.system)).u8(self.level)

    @classmethod
    def read(cls, r):
        return cls(r.u8(), r.u8())


@dataclass
class Course(Message):
    """COURSE (0x16): autopilot to a body (0xFF = sector centre)."""
    TYPE: ClassVar[int] = MsgType.COURSE
    sx: int = 0
    sy: int = 0
    body: int = 0xFF

    def write(self, w):
        w.u8(self.sx).u8(self.sy).u8(self.body)

    @classmethod
    def read(cls, r):
        return cls(r.u8(), r.u8(), r.u8())


@dataclass
class Trade(Message):
    """TRADE (0x17): buy (count > 0) or sell (count < 0) an item at the
    station the ship is docked at; count 0 asks for the MARKET."""
    TYPE: ClassVar[int] = MsgType.TRADE
    item: int = 0
    count: int = 0

    def write(self, w):
        w.u8(self.item).i16(self.count)

    @classmethod
    def read(cls, r):
        return cls(r.u8(), r.i16())


TARGET_INTERCEPT = 0x01   # TARGET flags: also set an intercept course
TARGET_FOLLOW = 0x02      # ... or follow it (sensors above 50 %)


@dataclass
class Target(Message):
    """TARGET (0x18): lock a sensor contact (0 clears the lock); flag 0x01
    also sets the autopilot to intercept it, 0x02 to follow it."""
    TYPE: ClassVar[int] = MsgType.TARGET
    id: int = 0
    flags: int = 0

    def write(self, w):
        w.u16(self.id).u8(self.flags)

    @classmethod
    def read(cls, r):
        return cls(r.u16(), r.u8())


@dataclass
class SystemsOp(Message):
    """SYSTEMS_OP (0x19): the ship's workshop. op 0 query, 1 repair the
    part at (section, slot) (section 0xFF: the hull), 2 rebuild it in
    `alloy`, 3 stop the current job, 7 fit a hardpoint kit in `section`,
    8 stop the first hardpoint, 9 set slot online (alloy=1) or offline (alloy=0):
    answered with SYSTEMS. op 4 the part's stats, 5 upgrade its stat
    `alloy` (a tech.StatId), 6 load its launcher with item `alloy`:
    answered with PART. SYSTEMS rows encode per-slot offline state in bit 7
    of the `plates` field (0x80 set = offline)."""
    TYPE: ClassVar[int] = MsgType.SYSTEMS_OP
    op: int = 0
    section: int = 0
    slot: int = 0
    alloy: int = 0

    def write(self, w):
        w.u8(self.op).u8(self.section).u8(self.slot).u8(self.alloy)

    @classmethod
    def read(cls, r):
        return cls(r.u8(), r.u8(), r.u8(), r.u8())


@dataclass
class DesignMsg(Message):
    """DESIGN (0x20): mode 0 = check only, 1 = commission and launch."""
    TYPE: ClassVar[int] = MsgType.DESIGN
    mode: int = 0
    design: WireDesign = field(default_factory=lambda: WireDesign(0, ((),) * NSECT))

    def write(self, w):
        w.u8(self.mode)
        self.design.write(w)

    @classmethod
    def read(cls, r):
        return cls(r.u8(), WireDesign.read(r))


@dataclass(frozen=True)
class WireModel:
    """Client model. verts are (fwd, right, up) i8. edges are (a, b,
    section 0..5 or 255, colour 0 = default). A wireframe (asset format 1)
    has edges only; a mesh (format 3) has faces (a, b, c, section, colour)
    and optional detail edges. A face is seen from the side where
    (b - a) x (c - a), computed on the (fwd, right, up) triples, points;
    colour bit 0x80 makes it two-sided, colour 0 = the ship's base colour."""
    verts: tuple[tuple[int, int, int], ...]
    edges: tuple[tuple[int, int, int, int], ...]
    faces: tuple[tuple[int, int, int, int, int], ...] = ()

    @property
    def format(self) -> int:
        return AssetFormat.MESH if self.faces else AssetFormat.MODEL

    def write(self, w: Writer) -> None:
        if self.faces:
            w.u8(AssetFormat.MESH).u8(len(self.verts)).u8(len(self.faces)).u8(len(self.edges))
        else:
            w.u8(AssetFormat.MODEL).u8(len(self.verts)).u8(len(self.edges))
        for v in self.verts:
            w.i8(v[0]).i8(v[1]).i8(v[2])
        for f in self.faces:
            w.u8(f[0]).u8(f[1]).u8(f[2]).u8(f[3]).u8(f[4])
        for e in self.edges:
            w.u8(e[0]).u8(e[1]).u8(e[2]).u8(e[3])

    @classmethod
    def read(cls, r: Reader) -> "WireModel":
        fmt = r.u8()
        if fmt == AssetFormat.MODEL:
            nv, nf, ne = r.u8(), 0, r.u8()
            if not (1 <= nv <= MAX_MODEL_VERTS and 1 <= ne <= MAX_MODEL_EDGES):
                raise ProtocolError("ASSET: bad vertex/edge count")
        elif fmt == AssetFormat.MESH:
            nv, nf, ne = r.u8(), r.u8(), r.u8()
            if not (1 <= nv <= MAX_MODEL_VERTS and 1 <= nf <= MAX_MESH_FACES
                    and ne <= MAX_MESH_EDGES):
                raise ProtocolError("ASSET: bad vertex/face/edge count")
        else:
            raise ProtocolError("ASSET: not a model")
        verts = tuple((r.i8(), r.i8(), r.i8()) for _ in range(nv))
        faces = tuple((r.u8(), r.u8(), r.u8(), r.u8(), r.u8()) for _ in range(nf))
        edges = tuple((r.u8(), r.u8(), r.u8(), r.u8()) for _ in range(ne))
        return cls(verts, edges, faces)

    def problem(self) -> str | None:
        """Why the model is unusable (player-readable), or None."""
        nv = len(self.verts)
        for a, b, sec, col in self.edges:
            if a >= nv or b >= nv:
                return "edge uses a missing vertex"
            if sec > 5 and sec != 255:
                return "bad section on an edge"
            if col >= NUM_COLORS:
                return "bad colour on an edge"
        for a, b, c, sec, col in self.faces:
            if a >= nv or b >= nv or c >= nv:
                return "face uses a missing vertex"
            if sec > 5 and sec != 255:
                return "bad section on a face"
            if col & ~(FACE_TWO_SIDED | FACE_COLOR_MASK) or (col & FACE_COLOR_MASK) >= NUM_COLORS:
                return "bad colour on a face"
        if all(v == (0, 0, 0) for v in self.verts):
            return "model has no size"
        return None


@dataclass
class Asset(Message):
    """ASSET (0x21): one chunk of an asset value (format byte first).
    `total` is the whole value's length, `at` where this chunk goes; chunks
    of one value arrive in order."""
    TYPE: ClassVar[int] = MsgType.ASSET
    tag: int = 0
    total: int = 0
    at: int = 0
    data: bytes = b""

    def write(self, w):
        w.u8(self.tag).u16(self.total).u16(self.at).raw(self.data)

    @classmethod
    def read(cls, r):
        tag, total, at = r.u8(), r.u16(), r.u16()
        data = r.rest()
        if tag > MAX_ASSET_TAG:
            raise ProtocolError("ASSET: bad tag")
        if not 1 <= total <= MAX_ASSET_LEN or not data or at + len(data) > total:
            raise ProtocolError("ASSET: bad chunk")
        return cls(tag, total, at, bytes(data))

    @classmethod
    def chunks(cls, tag: int, value: bytes, size: int = MAX_FRAME - 1 - ASSET_CHUNK_HDR
               ) -> list["Asset"]:
        return [cls(tag, len(value), i, value[i:i + size]) for i in range(0, len(value), size)]


@dataclass
class AssetManifest(Message):
    """ASSET_MANIFEST (0x22): every tag the client has, with its format."""
    TYPE: ClassVar[int] = MsgType.ASSET_MANIFEST
    entries: list[tuple[int, int]] = field(default_factory=list)

    def write(self, w):
        if len(self.entries) > MAX_ASSET_TAG + 1:
            raise ValueError("ASSET_MANIFEST: too many entries")
        w.u8(len(self.entries))
        for tag, fmt in self.entries:
            w.u8(tag).u8(int(fmt))

    @classmethod
    def read(cls, r):
        n = r.u8()
        if n > MAX_ASSET_TAG + 1:
            raise ProtocolError("ASSET_MANIFEST: too many entries")
        return cls([(r.u8(), r.u8()) for _ in range(n)])


# ---- server -> client -----------------------------------------------------

@dataclass
class Welcome(Message):
    TYPE: ClassVar[int] = MsgType.WELCOME
    major: int = PROTO_MAJOR
    minor: int = PROTO_MINOR
    player_id: int = 0
    tick_rate: int = TICK_RATE
    flags: int = 0
    motd: str = ""

    def write(self, w):
        w.u8(self.major).u8(self.minor).u16(self.player_id).u8(self.tick_rate)
        w.u8(int(self.flags)).str(self.motd)

    @classmethod
    def read(cls, r):
        return cls(r.u8(), r.u8(), r.u16(), r.u8(), r.u8(), r.str())


@dataclass
class Reject(Message):
    TYPE: ClassVar[int] = MsgType.REJECT
    reason: int = 0
    text: str = ""

    def write(self, w):
        w.u8(int(self.reason)).str(self.text)

    @classmethod
    def read(cls, r):
        return cls(r.u8(), r.str())


MAX_LOGIN_URL = 96       # LOGIN url (the client keeps 96 chars of text)
MAX_LOGIN_CODE = 16      # LOGIN code


@dataclass
class Login(Message):
    """Sign in before WELCOME: visit `url` on another device and enter `code`
    within `expires` seconds."""
    TYPE: ClassVar[int] = MsgType.LOGIN
    expires: int = 0
    url: str = ""
    code: str = ""

    def write(self, w):
        w.u16(self.expires).str(self.url).str(self.code)

    @classmethod
    def read(cls, r):
        return cls(r.u16(), r.str(), r.str())


@dataclass
class Tokens(Message):
    """After a sign-in with the code: keep these for this server; name the
    ID in the next HELLO and prove the key with PROOF. The key is a secret."""
    TYPE: ClassVar[int] = MsgType.TOKENS
    session_id: bytes = b""
    key: bytes = b""

    def __repr__(self) -> str:              # never log the key
        return f"Tokens(id={self.session_id.hex()}, key={len(self.key)} B)"

    def write(self, w):
        if len(self.session_id) != SESSION_ID_LEN or len(self.key) != SESSION_KEY_LEN:
            raise ValueError("TOKENS: bad length")
        w.raw(self.session_id).raw(self.key)

    @classmethod
    def read(cls, r):
        return cls(r.raw(SESSION_ID_LEN), r.raw(SESSION_KEY_LEN))


@dataclass
class Challenge(Message):
    """CHALLENGE: the server knows HELLO's session ID; prove the key with
    PROOF over this nonce."""
    TYPE: ClassVar[int] = MsgType.CHALLENGE
    nonce: bytes = b""

    def write(self, w):
        if len(self.nonce) != NONCE_LEN:
            raise ValueError("CHALLENGE: bad nonce length")
        w.raw(self.nonce)

    @classmethod
    def read(cls, r):
        return cls(r.raw(NONCE_LEN))


@dataclass
class Pong(Message):
    TYPE: ClassVar[int] = MsgType.PONG
    token: int = 0

    def write(self, w):
        w.u16(self.token)

    @classmethod
    def read(cls, r):
        return cls(r.u16())


def to_fix(ls: float) -> int:
    """Light-seconds -> fix32 (clamped to the i32 range)."""
    return max(-0x80000000, min(0x7FFFFFFF, int(round(ls * FIX_ONE))))


@dataclass(frozen=True)
class Body:
    """Static sector body. x, y, z are fix32 light-seconds from the sector
    centre; radius in km."""
    kind: int
    x: int
    y: int
    z: int
    radius_km: int
    name: str = ""     # <= BODY_NAME_MAX; "" = the client names it ("Planet 2")


@dataclass
class Sector(Message):
    TYPE: ClassVar[int] = MsgType.SECTOR
    sx: int = 0
    sy: int = 0
    seed: int = 0
    bodies: list[Body] = field(default_factory=list)

    def write(self, w):
        if len(self.bodies) > MAX_BODIES:
            raise ValueError("SECTOR: more than 32 bodies")
        w.u8(self.sx).u8(self.sy).u16(self.seed).u8(len(self.bodies))
        for b in self.bodies:
            w.u8(int(b.kind)).i32(b.x).i32(b.y).i32(b.z).u32(b.radius_km)
            w.str(b.name[:BODY_NAME_MAX])

    @classmethod
    def read(cls, r):
        sx, sy, seed, n = r.u8(), r.u8(), r.u16(), r.u8()
        if n > MAX_BODIES:
            raise ProtocolError("SECTOR: count > 32")
        bodies = []
        for _ in range(n):
            b = Body(r.u8(), r.i32(), r.i32(), r.i32(), r.u32(), r.str())
            if len(b.name) > BODY_NAME_MAX:
                raise ProtocolError("SECTOR: body name too long")
            bodies.append(b)
        return cls(sx, sy, seed, bodies)


@dataclass(frozen=True)
class SectionStatus:
    structure: int   # % of max
    armor: int       # % of max (design armor)
    heat: int        # 0..250, 100 = overheat threshold


@dataclass(frozen=True)
class WeaponStatus:
    part: int
    section: int
    state: int
    ammo: int        # ready rounds in the magazine, 255 = not applicable
    ready: int       # 0..100
    reserve: int = 0xFFFF   # rounds of its ammo in the hold, 0xFFFF = n/a


@dataclass
class Status(Message):
    TYPE: ClassVar[int] = MsgType.STATUS
    id: int = 0
    sx: int = 0
    sy: int = 0
    x: int = 0              # fix32 ls
    y: int = 0
    z: int = 0
    heading: int = 0        # u8 chart heading
    flags: int = 0
    speed: int = 0          # m/s
    set_speed: int = 0      # m/s
    max_speed: int = 0      # m/s
    warp_set: int = 10      # x10
    warp_max: int = 0       # x10
    warp_now: int = 0       # x10, effective factor in warp (after brownout), else 0
    capacitor: int = 0      # 0..100
    shields: int = 255      # 0..100, 255 = none
    hull: int = 0           # overall integrity 0..100
    sections: list[SectionStatus] = field(
        default_factory=lambda: [SectionStatus(0, 0, 0)] * NSECT)
    weapon_sel: int = 0xFF
    weapons: list[WeaponStatus] = field(default_factory=list)
    target_id: int = 0
    target_range: int = 0   # m
    target_hull: int = 0
    credits: int = 0
    flags2: int = 0         # StatusFlags2 (1.13)
    grav: int = 0           # the pull, % of what the drive holds (0: none; 255: >= 255) (1.22)
    grav_dir: int = 0       # its chart angle (as heading)
    grav_flat: int = 0      # 0..100: how much of it lies in the chart's plane
    patrol_sx: int = 0      # the patrol mission (1.23): its sector,
    patrol_sy: int = 0
    patrol_body: int = 0xFF  # its body there (0xFF: no patrol)
    patrol_done: int = 0    # Vex destroyed so far
    patrol_need: int = 0    # of how many
    shield_sections: tuple = (255,) * NSECT  # charge of the facet covering each (255: no shield) (1.24)
    gas: int = 255          # % of the tank, 0x80 collecting; 255: no reactor that burns gas (1.26)
    multi: int = 0          # multi-target on: ships it can lock at once; 0: off (1.32)
    extra: tuple = ()       # ... those locked besides target_id (at most MAX_EXTRA)
    orders: int = 0         # Orders (1.41)

    def write(self, w):
        if len(self.sections) != NSECT or len(self.shield_sections) != NSECT \
                or len(self.weapons) > MAX_WEAPONS or len(self.extra) > MAX_EXTRA:
            raise ValueError("STATUS: bad section/weapon list")
        w.u16(self.id).u8(self.sx).u8(self.sy)
        w.i32(self.x).i32(self.y).i32(self.z).u8(self.heading).u8(int(self.flags))
        w.u32(self.speed).u32(self.set_speed).u32(self.max_speed)
        w.u8(self.warp_set).u8(self.warp_max).u8(self.warp_now).u8(self.capacitor).u8(self.shields)
        w.u8(self.hull)
        for s in self.sections:
            w.u8(s.structure).u8(s.armor).u8(s.heat)
        w.u8(self.weapon_sel).u8(len(self.weapons))
        for wp in self.weapons:
            w.u8(wp.part).u8(wp.section).u8(wp.state).u8(wp.ammo).u8(wp.ready)
            w.u16(wp.reserve)
        w.u16(self.target_id).u32(self.target_range).u8(self.target_hull)
        w.u32(self.credits).u8(int(self.flags2))
        w.u8(self.grav).u8(self.grav_dir).u8(min(100, self.grav_flat))
        w.u8(self.patrol_sx).u8(self.patrol_sy).u8(self.patrol_body)
        w.u8(self.patrol_done).u8(self.patrol_need)
        for v in self.shield_sections:
            w.u8(v)
        w.u8(self.gas).u8(self.multi)
        for k in range(MAX_EXTRA):
            w.u16(self.extra[k] if k < len(self.extra) else 0)
        w.u8(int(self.orders))

    @classmethod
    def read(cls, r):
        m = cls(r.u16(), r.u8(), r.u8(), r.i32(), r.i32(), r.i32(), r.u8(), r.u8(),
                r.u32(), r.u32(), r.u32(), r.u8(), r.u8(), r.u8(), r.u8(), r.u8(), r.u8())
        m.sections = [SectionStatus(r.u8(), r.u8(), r.u8()) for _ in range(NSECT)]
        m.weapon_sel = r.u8()
        n = r.u8()
        if n > MAX_WEAPONS:
            raise ProtocolError("STATUS: too many weapons")
        m.weapons = [WeaponStatus(r.u8(), r.u8(), r.u8(), r.u8(), r.u8(), r.u16())
                     for _ in range(n)]
        m.target_id, m.target_range, m.target_hull = r.u16(), r.u32(), r.u8()
        m.credits = r.u32()
        m.flags2 = r.u8()
        m.grav, m.grav_dir, m.grav_flat = r.u8(), r.u8(), r.u8()
        m.patrol_sx, m.patrol_sy, m.patrol_body = r.u8(), r.u8(), r.u8()
        m.patrol_done, m.patrol_need = r.u8(), r.u8()
        m.shield_sections = tuple(r.u8() for _ in range(NSECT))
        m.gas, m.multi = r.u8(), r.u8()
        m.extra = tuple(t for t in [r.u16() for _ in range(MAX_EXTRA)] if t)
        m.orders = r.u8()
        return m


@dataclass
class Event(Message):
    TYPE: ClassVar[int] = MsgType.EVENT
    kind: int = 0
    a: int = 0
    b: int = 0

    def write(self, w):
        w.u8(int(self.kind)).u16(self.a).u16(self.b)

    @classmethod
    def read(cls, r):
        return cls(r.u8(), r.u16(), r.u16())


@dataclass
class Msg(Message):
    """MESSAGE (0x94). Named ``Msg`` to avoid clashing with the base class."""
    TYPE: ClassVar[int] = MsgType.MESSAGE
    channel: int = 0
    text: str = ""

    def write(self, w):
        w.u8(int(self.channel)).str(self.text)

    @classmethod
    def read(cls, r):
        return cls(r.u8(), r.str())


@dataclass
class Hint(Message):
    """HINT (0xA9): what the pilot's mission needs next, for the HUD and the
    maps (1.28). Body 0xFF: no place; ship 0: none; no text: nothing to show."""
    TYPE: ClassVar[int] = MsgType.HINT
    color: int = 0
    sx: int = 0
    sy: int = 0
    body: int = 0xFF
    ship: int = 0
    text: str = ""

    def write(self, w):
        w.u8(self.color).u8(self.sx).u8(self.sy).u8(self.body).u16(self.ship).str(self.text)

    @classmethod
    def read(cls, r):
        return cls(r.u8(), r.u8(), r.u8(), r.u8(), r.u16(), r.str())


@dataclass
class ChatSend(Message):
    """CHAT (0x1A), client to server: a line for everyone on the server."""
    TYPE: ClassVar[int] = MsgType.CHAT_SEND
    text: str = ""

    def write(self, w):
        w.str(self.text)

    @classmethod
    def read(cls, r):
        return cls(r.str())


@dataclass
class Chat(Message):
    """CHAT (0x9C), server to client: `sender` is a callsign, or WEB."""
    TYPE: ClassVar[int] = MsgType.CHAT
    flags: int = 0
    sender: str = ""
    text: str = ""

    def write(self, w):
        w.u8(self.flags).str(self.sender).str(self.text)

    @classmethod
    def read(cls, r):
        return cls(r.u8(), r.str(), r.str())


@dataclass(frozen=True)
class ScanEntry:
    sx: int
    sy: int
    hostiles: int
    stations: int
    stars: int


@dataclass
class LongScan(Message):
    TYPE: ClassVar[int] = MsgType.LONGSCAN
    entries: list[ScanEntry] = field(default_factory=list)

    def write(self, w):
        if len(self.entries) > MAX_SCAN:
            raise ValueError("LONGSCAN: too many entries")
        w.u8(len(self.entries))
        for e in self.entries:
            w.u8(e.sx).u8(e.sy).u8(e.hostiles).u8(e.stations).u8(e.stars)

    @classmethod
    def read(cls, r):
        n = r.u8()
        if n > MAX_SCAN:
            raise ProtocolError("LONGSCAN: too many entries")
        return cls([ScanEntry(r.u8(), r.u8(), r.u8(), r.u8(), r.u8())
                    for _ in range(n)])


@dataclass(frozen=True)
class Prim:
    """One VIEW draw primitive. ``args`` are the op's fields in wire order
    (colour first; SPRITE's first field is the slot)."""
    op: int
    args: tuple[int, ...]


_PRIM_FMT = {
    Op.LINE: "Bhhhh", Op.DOT: "BhhB", Op.DISC: "BhhH", Op.RING: "BhhH",
    Op.BRACKET: "BhhB", Op.ARROW: "BB", Op.CROSS: "BhhB", Op.SPRITE: "Bhh",
}


def slide_of(share: float) -> int:
    """A slide share as sent: SLIDE_ONE x share, in steps of 2 (so that
    neighbours share a run)."""
    return max(-2 * SLIDE_ONE, min(2 * SLIDE_ONE, 2 * round(share * SLIDE_ONE / 2)))


def slide_runs(slides: list[int]) -> list[tuple[int, int]]:
    """The runs for a share per primitive: exact if they fit in MAX_SLIDES,
    else the closest neighbours joined until they do (the own ship's 0 is
    never blurred)."""
    runs: list[list[int]] = []
    for s in slides:
        if runs and runs[-1][1] == s:
            runs[-1][0] += 1
        else:
            runs.append([1, s])
    if runs and runs[-1][1] == SLIDE_ONE:
        runs.pop()
    while len(runs) > MAX_SLIDES:
        def cost(i: int) -> int:
            (n, a), (m, b) = runs[i], runs[i + 1]
            return min(n, m) * abs(a - b) + (10_000 if 0 in (a, b) else 0)
        i = min(range(len(runs) - 1), key=cost)
        (n, a), (m, b) = runs[i], runs[i + 1]
        runs[i:i + 2] = [[n + m, a if n >= m else b]]
    return [(n, s) for n, s in runs]


GLOW_RINGS = 9
GLOW_WEIGHTS = (234, 191, 152, 116, 84, 56, 33, 15, 3)      # /256 of the way from the ambient colour to the core's,
#                                                the innermost ring first
HUD_COLORS = (47, 103, 159, 215)     # palette entries the client keeps for its HUD (1.41)
GLOW_COLORS = (33, 61, 75, 89, 117, 131, 145, 173, 187, 201)  # the client's own palette entries for it (the ambient
#                                                 one, then the rings): no sprite uses them
GLOW_R_MAX = 800
GLOW_SIZE = 14
VIEW_GLOW = 0x08


@dataclass(frozen=True)
class Glow:
    """The light that fills space in a VIEW (flag VIEW_GLOW, 1.26): `ambient`
    everywhere, and GLOW_RINGS rings from r0 out to r round (x, y), toward `core`
    (r 0: none)."""
    x: int
    y: int
    r0: int
    r: int
    core: tuple[int, int, int]
    ambient: tuple[int, int, int]

    def weight(self, d: float) -> float:
        """How far from the ambient colour to the core's it is, d px from (x, y)."""
        if d >= self.r:
            return 0.0
        i = int((d - self.r0) * GLOW_RINGS / max(1, self.r - self.r0))
        return GLOW_WEIGHTS[max(0, min(GLOW_RINGS - 1, i))] / 256


@dataclass
class View(Message):
    """`slide` (1.25): runs of (count, share) from the first primitive on: how
    far each moves when the client pans the view for the pilot's own turn,
    in SLIDE_ONE-ths of what a star does (0: the own ship). Primitives past
    the last run move like the stars."""
    TYPE: ClassVar[int] = MsgType.VIEW
    tick: int = 0           # view number (two per sim tick), echoed by VIEW_ACK
    flags: int = 0
    prims: list[Prim] = field(default_factory=list)
    turn: int = 0           # deg/s the ship turns at now; 0 = do not predict turns
    in_seq: int = 0         # the newest INPUT seq the server had applied
    in_age: int = 0         # ms that INPUT had been in effect at this view's time
    slide: list[tuple[int, int]] = field(default_factory=list)
    glow: Glow | None = None

    def write(self, w):
        if len(self.prims) > MAX_PRIMS:
            raise ValueError("VIEW: too many primitives")
        if len(self.slide) > MAX_SLIDES or sum(n for n, _ in self.slide) > len(self.prims):
            raise ValueError("VIEW: slides past the primitives")
        g = self.glow
        w.u16(self.tick).u8(self.flags & ~VIEW_GLOW | (VIEW_GLOW if g else 0)).u8(self.turn)
        w.u8(self.in_seq & 0xFF).u16(max(0, min(0xFFFF, self.in_age)))
        w.u8(len(self.slide)).u8(len(self.prims))
        if g:
            w.raw(struct.pack("<hhHH6B", g.x, g.y, g.r0, g.r, *g.core, *g.ambient))
        for n, share in self.slide:
            w.u8(n).i8(share)
        for p in self.prims:
            w.u8(int(p.op))
            w.raw(struct.pack("<" + _PRIM_FMT[Op(p.op)], *p.args))

    @classmethod
    def read(cls, r):
        tick, flags, turn = r.u16(), r.u8(), r.u8()
        in_seq, in_age, ns, n = r.u8(), r.u16(), r.u8(), r.u8()
        if n > MAX_PRIMS:
            raise ProtocolError("VIEW: too many primitives")
        if ns > MAX_SLIDES:
            raise ProtocolError("VIEW: too many slides")
        glow = None
        if flags & VIEW_GLOW:
            x, y, r0, r1, *rgb = struct.unpack("<hhHH6B", r.raw(GLOW_SIZE))
            if r1 > GLOW_R_MAX or r0 > r1 or max(abs(x), abs(y)) > 2 * GLOW_R_MAX:
                raise ProtocolError("VIEW: bad glow")
            glow = Glow(x, y, r0, r1, tuple(rgb[:3]), tuple(rgb[3:]))
        slide = [(r.u8(), r.i8()) for _ in range(ns)]
        if sum(k for k, _ in slide) > n:
            raise ProtocolError("VIEW: slides past the primitives")
        prims = []
        for _ in range(n):
            op = r.u8()
            if op not in OP_SIZES:
                raise ProtocolError(f"VIEW: bad op {op}")
            fmt = "<" + _PRIM_FMT[Op(op)]
            args = struct.unpack(fmt, r.raw(struct.calcsize(fmt)))
            if op == Op.SPRITE:
                if args[0] >= SPRITE_SLOTS:
                    raise ProtocolError("VIEW: bad sprite slot")
            elif args[0] >= NUM_COLORS:
                raise ProtocolError("VIEW: bad colour")
            prims.append(Prim(op, tuple(args)))
        return cls(tick, flags, prims, turn, in_seq, in_age, slide, glow)


@dataclass(frozen=True)
class Contact:
    id: int
    kind: int
    rx: int      # radar plot, body frame: right (-63..63)
    ry: int      # forward (-63..63)
    rz: int      # up (-63..63)
    range_m: int  # metres, saturating at 0xFFFFFFFF
    bearing: int  # u8 chart bearing from own ship
    hull: int


@dataclass
class Contacts(Message):
    TYPE: ClassVar[int] = MsgType.CONTACTS
    contacts: list[Contact] = field(default_factory=list)

    def write(self, w):
        if len(self.contacts) > MAX_CONTACTS:
            raise ValueError("CONTACTS: too many")
        w.u8(len(self.contacts))
        for c in self.contacts:
            w.u16(c.id).u8(c.kind).i8(c.rx).i8(c.ry).i8(c.rz).u32(c.range_m)
            w.u8(c.bearing).u8(c.hull)

    @classmethod
    def read(cls, r):
        n = r.u8()
        if n > MAX_CONTACTS:
            raise ProtocolError("CONTACTS: too many")
        return cls([Contact(r.u16(), r.u8(), r.i8(), r.i8(), r.i8(), r.u32(), r.u8(),
                            r.u8()) for _ in range(n)])


@dataclass(frozen=True)
class SystemPower:
    system: int
    level: int       # 0..10
    draw: int        # tenths of PU/s requested now
    supplied: int    # 0..100 %


@dataclass
class Power(Message):
    TYPE: ClassVar[int] = MsgType.POWER
    gen: int = 0
    gen_max: int = 0
    demand: int = 0
    cap: int = 0
    cap_max: int = 0
    systems: list[SystemPower] = field(default_factory=list)
    gas: int = 0xFFFF           # kg aboard, hold included; 0xFFFF: no reactor that burns it (1.26)
    gas_minutes: int = 0xFFFF   # it lasts, at the present draw; 0xFFFF: none is burning

    def write(self, w):
        if len(self.systems) > MAX_SYSTEMS:
            raise ValueError("POWER: too many systems")
        w.u16(self.gen).u16(self.gen_max).u16(self.demand).u16(self.cap).u16(self.cap_max)
        w.u8(len(self.systems))
        for s in self.systems:
            w.u8(int(s.system)).u8(s.level).u16(s.draw).u8(s.supplied)
        w.u16(self.gas).u16(self.gas_minutes)

    @classmethod
    def read(cls, r):
        m = cls(r.u16(), r.u16(), r.u16(), r.u16(), r.u16())
        n = r.u8()
        if n > MAX_SYSTEMS:
            raise ProtocolError("POWER: too many systems")
        m.systems = [SystemPower(r.u8(), r.u8(), r.u16(), r.u8()) for _ in range(n)]
        m.gas, m.gas_minutes = r.u16(), r.u16()
        return m


@dataclass(frozen=True)
class WirePart:
    id: int
    name: str
    abbr: str
    cat: int
    cost: int        # credits
    mass: int
    power: int       # tenths of PU/s, + output / - draw
    sections: int
    blurb: str


@dataclass
class Parts(Message):
    """PARTS (0xA0): the parts catalog, in one or more frames (1.13): this
    frame holds parts first .. first + count - 1 of `total`."""
    TYPE: ClassVar[int] = MsgType.PARTS
    parts: list[WirePart] = field(default_factory=list)
    first: int = 0
    total: int | None = None        # None: just these

    def write(self, w):
        w.u8(len(self.parts) if self.total is None else self.total).u8(self.first)
        w.u8(len(self.parts))
        for p in self.parts:
            w.u8(p.id).str(p.name).str(p.abbr).u8(p.cat).u16(p.cost).u8(p.mass)
            w.i16(p.power).u8(p.sections).str(p.blurb)

    @classmethod
    def read(cls, r):
        total, first, n = r.u8(), r.u8(), r.u8()
        if first + n > total:
            raise ProtocolError("PARTS: past the total")
        return cls([WirePart(r.u8(), r.str(), r.str(), r.u8(), r.u16(), r.u8(), r.i16(),
                             r.u8(), r.str()) for _ in range(n)], first, total)


@dataclass(frozen=True)
class WireFrame:
    id: int
    name: str
    slots: tuple[int, ...]
    structure: int
    keel: int
    mass: int
    cost: int        # credits


@dataclass
class Frames(Message):
    TYPE: ClassVar[int] = MsgType.FRAMES
    credits: int = 0
    frames: list[WireFrame] = field(default_factory=list)

    def write(self, w):
        w.u32(self.credits).u8(len(self.frames))
        for f in self.frames:
            w.u8(f.id).str(f.name)
            for n in f.slots:
                w.u8(n)
            w.u16(f.structure).u16(f.keel).u16(f.mass).u16(f.cost)

    @classmethod
    def read(cls, r):
        credits, n = r.u32(), r.u8()
        out = []
        for _ in range(n):
            fid, name = r.u8(), r.str()
            slots = tuple(r.u8() for _ in range(NSECT))
            out.append(WireFrame(fid, name, slots, r.u16(), r.u16(), r.u16(), r.u16()))
        return cls(credits, out)


@dataclass(frozen=True)
class WireTemplate:
    name: str
    blurb: str
    design: WireDesign


@dataclass
class Templates(Message):
    TYPE: ClassVar[int] = MsgType.TEMPLATES
    templates: list[WireTemplate] = field(default_factory=list)
    current: WireDesign | None = None   # the player's saved design, if any

    def write(self, w):
        w.u8(len(self.templates))
        for t in self.templates:
            w.str(t.name).str(t.blurb)
            t.design.write(w)
        w.u8(1 if self.current is not None else 0)
        if self.current is not None:
            self.current.write(w)

    @classmethod
    def read(cls, r):
        n = r.u8()
        ts = [WireTemplate(r.str(), r.str(), WireDesign.read(r)) for _ in range(n)]
        cur = WireDesign.read(r) if r.u8() else None
        return cls(ts, cur)


@dataclass
class DesignResult(Message):
    TYPE: ClassVar[int] = MsgType.DESIGN_RESULT
    mode: int = 0
    ok: int = 0
    price: int = 0          # credits
    charge: int = 0         # credits, > 0 pay, < 0 refund
    credits: int = 0
    mass: int = 0           # t
    gen: int = 0            # tenths of PU/s
    draw: int = 0           # tenths of PU/s, full load
    max_speed: int = 0      # m/s
    warp_max: int = 0       # x10
    accel: int = 0          # m/s^2
    turn: int = 0           # deg/s
    rockets: int = 0        # ready rounds in the pods
    shields: int = 0
    capacitor: int = 0      # tenths of PU
    armor: tuple[int, ...] = (0,) * NSECT
    text: str = ""
    hold_kg: int = 0        # cargo capacity

    def write(self, w):
        w.u8(self.mode).u8(self.ok).u32(self.price).i32(self.charge).u32(self.credits)
        w.u16(self.mass).u16(self.gen).u16(self.draw).u32(self.max_speed)
        w.u8(self.warp_max).u8(self.accel).u8(self.turn).u8(self.rockets)
        w.u8(self.shields).u16(self.capacitor).u32(self.hold_kg)
        for a in self.armor:
            w.u8(a)
        w.str(self.text)

    @classmethod
    def read(cls, r):
        m = cls(r.u8(), r.u8(), r.u32(), r.i32(), r.u32(), r.u16(), r.u16(), r.u16(),
                r.u32(), r.u8(), r.u8(), r.u8(), r.u8(), r.u8(), r.u16())
        m.hold_kg = r.u32()
        m.armor = tuple(r.u8() for _ in range(NSECT))
        m.text = r.str()
        return m


@dataclass
class Sprite(Message):
    """SPRITE (0x99): a chunk of sprite `slot`'s run-length data, which
    occupies pool bytes [base, base + len). `at` is the chunk's offset in the
    sprite's data; chunks arrive in order and the slot is usable once the
    last one is in."""
    TYPE: ClassVar[int] = MsgType.SPRITE
    slot: int = 0
    flags: int = 0
    w: int = 1
    h: int = 1
    base: int = 0
    length: int = 0
    at: int = 0
    data: bytes = b""

    def write(self, w):
        w.u8(self.slot).u8(self.flags).u8(self.w).u8(self.h)
        w.u16(self.base).u16(self.length).u16(self.at).raw(self.data)

    @classmethod
    def read(cls, r):
        m = cls(r.u8(), r.u8(), r.u8(), r.u8(), r.u16(), r.u16(), r.u16())
        m.data = bytes(r.rest())
        if (m.slot >= SPRITE_SLOTS or not m.w or not m.h or not m.data
                or m.flags & ~(SPRITE_CACHE | (3 << SPRITE_SCALE_SHIFT))
                or m.base + m.length > SPRITE_POOL or m.at + len(m.data) > m.length):
            raise ProtocolError("SPRITE: bad header")
        return m

    @classmethod
    def chunks(cls, slot: int, flags: int, w: int, h: int, base: int, data: bytes,
               size: int = MAX_FRAME - 1 - SPRITE_HDR) -> list["Sprite"]:
        return [cls(slot, flags, w, h, base, len(data), i, data[i:i + size])
                for i in range(0, len(data), size)]


@dataclass
class Palette(Message):
    """PALETTE (0x9A): art palette entries first..first+count-1 as RGB888.
    Sprites sent after it use these colours."""
    TYPE: ClassVar[int] = MsgType.PALETTE
    first: int = ART_BASE
    rgb: bytes = b""

    def write(self, w):
        n = len(self.rgb) // 3
        if len(self.rgb) % 3 or not 1 <= n <= ART_COLORS or not (
                ART_BASE <= self.first and self.first + n <= 256):
            raise ValueError("PALETTE: bad range")
        w.u8(self.first).u8(n).raw(self.rgb)

    @classmethod
    def read(cls, r):
        first, n = r.u8(), r.u8()
        if not n or first < ART_BASE or first + n > 256:
            raise ProtocolError("PALETTE: bad range")
        return cls(first, bytes(r.raw(3 * n)))


@dataclass
class Notice(Message):
    """NOTICE (0x9B): a message box the player dismisses: title, then the
    body (u16 length, printable ASCII; '\n' breaks a line)."""
    TYPE: ClassVar[int] = MsgType.NOTICE
    flags: int = 0
    title: str = ""
    text: str = ""

    def write(self, w):
        body = self.text.encode("ascii")
        if len(body) > MAX_NOTICE or any(not (0x20 <= c <= 0x7E or c == 10) for c in body):
            raise ValueError("NOTICE: bad text")
        w.u8(self.flags).str(self.title).u16(len(body)).raw(body)

    @classmethod
    def read(cls, r):
        flags, title, n = r.u8(), r.str(), r.u16()
        if n > MAX_NOTICE:
            raise ProtocolError("NOTICE: too long")
        body = bytes(r.raw(n))
        if any(not (0x20 <= c <= 0x7E or c == 10) for c in body):
            raise ProtocolError("NOTICE: bad text")
        return cls(flags, title, body.decode("ascii"))


@dataclass
class AssetResult(Message):
    TYPE: ClassVar[int] = MsgType.ASSET_RESULT
    tag: int = 0
    ok: int = 0
    text: str = ""

    def write(self, w):
        w.u8(self.tag).u8(self.ok).str(self.text)

    @classmethod
    def read(cls, r):
        return cls(r.u8(), r.u8(), r.str())


MAX_MARKET_ITEMS = 24


@dataclass(frozen=True)
class MarketItem:
    item: int
    name: str        # <= 16 chars
    mass_kg: int     # per unit
    price: int       # buy, credits per unit
    sell: int        # what the station pays per unit
    have: int        # units in the hold
    max_buy: int     # units that fit and are affordable now
    cat: int = 0     # 1 materials, 2 modules, 3 ammunition, 4 upgrades, 5 services (1.13)


@dataclass
class Market(Message):
    """MARKET (0xA5): the docked station's supplies and the ship's hold."""
    TYPE: ClassVar[int] = MsgType.MARKET
    station: int = 0xFF     # index in the sector's SECTOR list, 0xFF = not docked
    credits: int = 0
    hold_kg: int = 0        # capacity of the working holds
    cargo_kg: int = 0       # mass of the cargo
    items: list[MarketItem] = field(default_factory=list)
    text: str = ""          # result of the last TRADE (<= 60 chars)

    def write(self, w):
        w.u8(self.station).u32(self.credits).u32(self.hold_kg).u32(self.cargo_kg)
        w.u8(len(self.items[:MAX_MARKET_ITEMS]))
        for it in self.items[:MAX_MARKET_ITEMS]:
            w.u8(it.item).str(it.name).u16(it.mass_kg).u16(it.price).u16(it.sell)
            w.u16(it.have).u16(it.max_buy).u8(it.cat)
        w.str(self.text[:60])

    @classmethod
    def read(cls, r):
        m = cls(r.u8(), r.u32(), r.u32(), r.u32())
        n = r.u8()
        if n > MAX_MARKET_ITEMS:
            raise ProtocolError("MARKET: too many items")
        m.items = [MarketItem(r.u8(), r.str(), r.u16(), r.u16(), r.u16(), r.u16(), r.u16(),
                              r.u8()) for _ in range(n)]
        m.text = r.str()
        return m


# ---- PANEL: server-built list screens (1.21) ------------------------------------
# The station's [y=] screen (Buy, Sell, Store, Refit, Station), the cargo
# hold and the construction screen are lists the server lays out; the
# client draws them and sends the keys pressed (PANEL_OP). See PROTOCOL.md.

class PanelId(IntEnum):
    NONE = 0          # closed (the server ended it: undocked, destroyed)
    STATION = 1       # [y=] docked
    CARGO = 2         # [window], the Cargo tab
    SPACE = 3         # [y=] in space with nothing to dock with: build a station
    MISSIONS = 4      # sensors, the third tab: the patrol and the planets' missions
    INTEL = 5         # [math]: scan the locked ship; once read, its shields and modules (intel.py)
    PDA = 6           # sensors, the fourth tab: the intel the pilot has (clues.py, 1.36)
    TRANSPORT = 7     # quantum teleporter screen (sensors, fifth tab: requires QTEL, 1.37)


class PanelKey(IntEnum):
    OPEN = 0          # show it (the server answers PANEL)
    SELECT = 1        # the selected row changed (up / down)
    TAB = 2           # another tab (left / right)
    ADD = 3           # [+]
    SUB = 4           # [-]
    ENTER = 5
    DEL = 6
    SECOND = 7        # [2nd]
    TEXT = 8          # text typed for the row (a row with PANEL_ROW_TEXT)
    CLOSE = 9         # the pilot left the screen
    STAT = 10         # [stat]: the page behind the row, or back from it (1.35)
    ALPHA = 11        # [alpha]: secondary action (QTEL: send cargo, 1.40)


PANEL_SEL = 0x01      # PANEL flags: jump to row `sel`
PANEL_REFIT = 0x02    # open the shipyard (a refit where the ship is docked)
PANEL_SHOW = 0x04     # show it now (the answer to [y=] in space)
PANEL_ROW_HEAD = 0x01   # row flags: a heading (not selectable)
PANEL_ROW_DIM = 0x02
PANEL_ROW_GOOD = 0x04   # green
PANEL_ROW_WARN = 0x08   # orange
PANEL_ROW_TEXT = 0x10   # ENTER types a line for it (PANEL_OP TEXT)
MAX_PANEL_TABS = 6
MAX_PANEL_ROWS = 16     # rows in one PANEL (a window of the list: `first`, `total`)
MAX_PANEL_COLS = 4
PANEL_CELL = 40         # chars in a row (cells, '|'-separated)


@dataclass(frozen=True)
class PanelRow:
    flags: int
    cells: str          # cells separated by '|', drawn at the panel's columns


@dataclass
class Panel(Message):
    """PANEL (0xA8): a list screen laid out by the server."""
    TYPE: ClassVar[int] = MsgType.PANEL
    panel: int = PanelId.NONE
    tab: int = 0
    tabs: list[str] = field(default_factory=list)   # <= 10 chars each
    sel: int = 0              # the selected row (absolute)
    flags: int = 0
    title: str = ""           # header, left (<= 26)
    corner: str = ""          # header, right (<= 18)
    info: str = ""            # the line under the header (<= 52)
    cols: list[int] = field(default_factory=list)   # x / 2 of cells 1.. (0: right edge)
    heads: str = ""           # column headings, '|'-separated
    total: int = 0            # rows in the whole list
    first: int = 0            # index of rows[0]
    rows: list[PanelRow] = field(default_factory=list)
    detail: str = ""          # about the selected row: two lines, '|'-separated (<= 104)
    note: str = ""            # the last result (<= 52; a leading '!' draws it orange)
    keys: str = ""            # key hints, '|'-separated lines (<= 120)

    def write(self, w):
        w.u8(self.panel).u8(self.tab)
        tabs = self.tabs[:MAX_PANEL_TABS]
        w.u8(len(tabs))
        for t in tabs:
            w.str(t[:10])
        w.u8(self.sel).u8(self.flags)
        w.str(self.title[:26]).str(self.corner[:18]).str(self.info[:52])
        cols = self.cols[:MAX_PANEL_COLS]
        w.u8(len(cols))
        for c in cols:
            w.u8(c)
        w.str(self.heads[:52])
        tail = Writer()
        tail.str(self.detail[:104]).str(self.note[:52]).str(self.keys[:120])
        # as many rows as fit the frame (the selected one's window first)
        room = MAX_FRAME - 1 - len(w.buf) - 3 - len(tail.buf)
        rows = []
        for r in self.rows[:MAX_PANEL_ROWS]:
            n = 2 + len(r.cells[:PANEL_CELL])
            if n > room:
                break
            rows.append(r)
            room -= n
        w.u8(self.total).u8(self.first).u8(len(rows))
        for r in rows:
            w.u8(r.flags).str(r.cells[:PANEL_CELL])
        w.buf += tail.buf

    @classmethod
    def read(cls, r):
        m = cls(r.u8(), r.u8())
        n = r.u8()
        if n > MAX_PANEL_TABS:
            raise ProtocolError("PANEL: too many tabs")
        m.tabs = [r.str() for _ in range(n)]
        m.sel, m.flags = r.u8(), r.u8()
        m.title, m.corner, m.info = r.str(), r.str(), r.str()
        n = r.u8()
        if n > MAX_PANEL_COLS:
            raise ProtocolError("PANEL: too many columns")
        m.cols = [r.u8() for _ in range(n)]
        m.heads = r.str()
        m.total, m.first, n = r.u8(), r.u8(), r.u8()
        if n > MAX_PANEL_ROWS:
            raise ProtocolError("PANEL: too many rows")
        m.rows = [PanelRow(r.u8(), r.str()) for _ in range(n)]
        m.detail, m.note, m.keys = r.str(), r.str(), r.str()
        return m

    def to_ui(self, class_: int, sub: int, keymask: int = 0) -> "Ui":
        """Convert to a Ui message for the wire (1.31+). Strips PANEL_SHOW."""
        ui_flags = 0
        if self.flags & PANEL_SEL:   ui_flags |= UI_F_SEL
        if self.flags & PANEL_REFIT: ui_flags |= UI_F_REFIT
        return Ui(class_=class_, sub=sub, tab=self.tab, tabs=list(self.tabs),
                  sel=self.sel, flags=ui_flags, keymask=keymask,
                  title=self.title, corner=self.corner, info=self.info,
                  cols=list(self.cols), heads=self.heads, total=self.total,
                  first=self.first, rows=list(self.rows), detail=self.detail,
                  note=self.note, keys=self.keys)


@dataclass
class PanelOp(Message):
    """PANEL_OP (0x1B), client to server: a key on a PANEL screen."""
    TYPE: ClassVar[int] = MsgType.PANEL_OP
    panel: int = 0
    tab: int = 0
    row: int = 0
    key: int = 0
    text: str = ""            # PanelKey.TEXT: what was typed (<= 16)

    def write(self, w):
        w.u8(self.panel).u8(self.tab).u8(self.row).u8(self.key).str(self.text[:16])

    @classmethod
    def read(cls, r):
        return cls(r.u8(), r.u8(), r.u8(), r.u8(), r.str())


# ---- UI: unified screen protocol (1.31) ------------------------------------------
# MSG_UI replaces MSG_PANEL; MSG_UI_ACK replaces MSG_PANEL_OP.
# Unknown class or sub: the calculator logs "Unknown screen [class.sub]" and shows
# only CLEAR — adding a new screen never breaks an old client.

class UiClass(IntEnum):
    DOCK    = 1   # station / waypoint / planet menus
    CARGO   = 2   # hold, blueprints, points
    SENSORS = 3   # scan result
    POWER   = 4   # power management (nav-only: data via MSG_POWER)
    SYSTEMS = 5   # parts and repair (nav-only: data via MSG_SYSTEMS)
    MAP     = 6   # sector chart / galaxy (nav-only)
    TRANSPORT = 7 # quantum teleporter ops (nav-only: requires QTEL installed)


class UiSub(IntEnum):
    # UiClass.DOCK
    WAYPOINT = 1   # NPC waypoint station: Buy | Sell | Vault | Refit
    STATION  = 2   # player station: [Vault] | Refit | [Buy] | Station
    SPACE    = 3   # [y=] in space: found station / build site
    # UiClass.CARGO
    HOLD     = 1   # Systems + Cargo tabs
    MISSIONS = 2   # the map's third page: Sector | Tactical | Missions | PDA
    PDA      = 3   # ... and its fourth (1.36)
    # UiClass.SENSORS
    SCAN     = 1   # locked ship, once read: shields and modules
    # UiClass.POWER / SYSTEMS / MAP
    OVERVIEW = 1
    PART_STAT = 2  # UiClass.SYSTEMS: one part's stat view
    GALAXY   = 2   # UiClass.MAP: galaxy grid


class UiKey(IntEnum):
    """Action codes sent in MSG_UI_ACK (same values as PanelKey for compat)."""
    OPEN   = 0
    SELECT = 1
    TAB    = 2
    ADD    = 3
    SUB    = 4
    ENTER  = 5
    DEL    = 6
    SECOND = 7
    TEXT   = 8
    CLOSE  = 9
    STAT   = 10
    ALPHA  = 11


class UiMask(IntEnum):
    """Bitmask in MSG_UI (a byte, full: STAT and ALPHA have no bit): which keys
    the client may send back."""
    SELECT = 0x01
    TAB    = 0x02
    ADD    = 0x04
    SUB    = 0x08
    ENTER  = 0x10
    DEL    = 0x20
    SECOND = 0x40
    TYPE   = 0x80


UI_F_SEL   = 0x01   # UI flags: jump to row `sel`
UI_F_REFIT = 0x02   # open the shipyard on ENTER
UI_F_BACK  = 0x08   # a page behind a row: [stat] and [clear] go back (key STAT, 1.35)


@dataclass
class Ui(Message):
    """UI (0xAA): a screen the server lays out (1.31). Replaces PANEL."""
    TYPE: ClassVar[int] = MsgType.UI
    class_: int = UiClass.DOCK
    sub: int = UiSub.WAYPOINT
    tab: int = 0
    tabs: list[str] = field(default_factory=list)
    sel: int = 0
    flags: int = 0
    keymask: int = 0
    title: str = ""
    corner: str = ""
    info: str = ""
    cols: list[int] = field(default_factory=list)
    heads: str = ""
    total: int = 0
    first: int = 0
    rows: list[PanelRow] = field(default_factory=list)
    detail: str = ""
    note: str = ""
    keys: str = ""

    def write(self, w):
        w.u8(self.class_).u8(self.sub).u8(self.tab)
        tabs = self.tabs[:MAX_PANEL_TABS]
        w.u8(len(tabs))
        for t in tabs:
            w.str(t[:10])
        w.u8(self.sel).u8(self.flags).u8(self.keymask)
        w.str(self.title[:26]).str(self.corner[:18]).str(self.info[:52])
        cols = self.cols[:MAX_PANEL_COLS]
        w.u8(len(cols))
        for c in cols:
            w.u8(c)
        w.str(self.heads[:52])
        tail = Writer()
        tail.str(self.detail[:104]).str(self.note[:52]).str(self.keys[:120])
        room = MAX_FRAME - 1 - len(w.buf) - 3 - len(tail.buf)
        # as many rows as fit the frame: those farthest from the selected one go
        rows, first = self.rows[:MAX_PANEL_ROWS], self.first
        size = [2 + len(r.cells[:PANEL_CELL]) for r in rows]
        while rows and sum(size) > room:
            if self.sel - first > first + len(rows) - 1 - self.sel:
                del rows[0], size[0]
                first += 1
            else:
                del rows[-1], size[-1]
        w.u8(self.total).u8(first).u8(len(rows))
        for r in rows:
            w.u8(r.flags).str(r.cells[:PANEL_CELL])
        w.buf += tail.buf

    @classmethod
    def read(cls, r):
        m = cls(r.u8(), r.u8(), r.u8())
        n = r.u8()
        if n > MAX_PANEL_TABS:
            raise ProtocolError("UI: too many tabs")
        m.tabs = [r.str() for _ in range(n)]
        m.sel, m.flags, m.keymask = r.u8(), r.u8(), r.u8()
        m.title, m.corner, m.info = r.str(), r.str(), r.str()
        n = r.u8()
        if n > MAX_PANEL_COLS:
            raise ProtocolError("UI: too many cols")
        m.cols = [r.u8() for _ in range(n)]
        m.heads = r.str()
        m.total, m.first, n = r.u8(), r.u8(), r.u8()
        if n > MAX_PANEL_ROWS:
            raise ProtocolError("UI: too many rows")
        m.rows = [PanelRow(r.u8(), r.str()) for _ in range(n)]
        m.detail, m.note, m.keys = r.str(), r.str(), r.str()
        return m


@dataclass
class UiAck(Message):
    """UI_ACK (0x1C), client to server: a key on a UI screen. Replaces PANEL_OP."""
    TYPE: ClassVar[int] = MsgType.UI_ACK
    class_: int = 0
    sub: int = 0
    tab: int = 0
    row: int = 0
    key: int = 0
    text: str = ""

    def write(self, w):
        w.u8(self.class_).u8(self.sub).u8(self.tab).u8(self.row).u8(self.key).str(self.text[:16])

    @classmethod
    def read(cls, r):
        return cls(r.u8(), r.u8(), r.u8(), r.u8(), r.u8(), r.str())


MAX_SYSTEM_ROWS = 30      # SYSTEMS rows (6 sections x 5 slots)


@dataclass
class SystemRow:
    section: int
    slot: int
    part: int
    alloy: int       # 0 steel, 1 titanium, 2 durasteel
    health: int      # 0..100 % (an armor plate: its section's armor)
    plates: int      # plates (of the new alloy) a rebuild takes
    build_s: int     # seconds a rebuild takes from here, now


@dataclass
class Systems(Message):
    """SYSTEMS (0xA6): every part's alloy and health, the alloy plates in
    the hold and the workshop job (see workshop.py)."""
    TYPE: ClassVar[int] = MsgType.SYSTEMS
    flags: int = 0                       # 0x01 in a fight, 0x02 near a station, 0x04 docked
    plates: tuple[int, ...] = (0, 0, 0, 0, 0, 0)   # steel, titanium, durasteel, electrum, neutronium, voidsteel in hold
    job: int = 0                         # 0 none, 1 repair, 2 rebuild
    job_section: int = 0
    job_slot: int = 0
    job_alloy: int = 0
    job_left: int = 0                    # s (estimate)
    hull: int = 0                        # 0..100 % structure + keel
    rows: list[SystemRow] = field(default_factory=list)
    text: str = ""                       # result of the last SYSTEMS_OP (<= 60 chars)
    # the hull row (section 0xFF), on the wire after `hull` (1.12)
    hull_alloy: int = 0                  # the frame's alloy
    hull_plates: int = 0                 # plates (of the new alloy) a frame rebuild takes
    hull_build_s: int = 0                # seconds a frame rebuild takes from here, now
    # (1.13) the job queue and hardpoints, after hull_build_s
    queued: int = 0                      # jobs waiting after the current one (no hardpoints)
    kits: int = 0                        # hardpoint kits in the hold
    slot_plates: int = 0                 # plates of the frame's alloy a hardpoint takes
    slot_mask: int = 0                   # bit n: section n can take another slot
    # (1.26) the hardpoints ordered, after slot_mask: `job` and `queued` are the rest
    slot_jobs: int = 0                   # how many
    slot_section: int = 0                # the first one's section ...
    slot_left: int = 0                   # ... and s until it is done

    def write(self, w):
        w.u8(self.flags)
        for n in self.plates:
            w.u16(n)
        w.u8(self.job).u8(self.job_section).u8(self.job_slot).u8(self.job_alloy)
        w.u16(self.job_left).u8(self.hull)
        w.u8(self.hull_alloy).u16(self.hull_plates).u16(self.hull_build_s)
        w.u8(self.queued).u16(self.kits).u16(self.slot_plates).u8(self.slot_mask)
        w.u8(self.slot_jobs).u8(self.slot_section).u16(self.slot_left)
        rows = self.rows[:MAX_SYSTEM_ROWS]
        w.u8(len(rows))
        for x in rows:
            w.u8(x.section).u8(x.slot).u8(x.part).u8(x.alloy).u8(x.health).u8(x.plates)
            w.u16(x.build_s)
        w.str(self.text[:60])

    @classmethod
    def read(cls, r):
        m = cls(r.u8(), tuple(r.u16() for _ in range(6)), r.u8(), r.u8(), r.u8(), r.u8(),
                r.u16(), r.u8())
        m.hull_alloy, m.hull_plates, m.hull_build_s = r.u8(), r.u16(), r.u16()
        m.queued, m.kits, m.slot_plates, m.slot_mask = r.u8(), r.u16(), r.u16(), r.u8()
        m.slot_jobs, m.slot_section, m.slot_left = r.u8(), r.u8(), r.u16()
        n = r.u8()
        if n > MAX_SYSTEM_ROWS:
            raise ProtocolError("SYSTEMS: too many rows")
        m.rows = [SystemRow(r.u8(), r.u8(), r.u8(), r.u8(), r.u8(), r.u8(), r.u16())
                  for _ in range(n)]
        m.text = r.str()
        return m


MAX_PART_LINES = 12       # PART stat rows
MAX_PART_UPGRADES = 4
MAX_PART_MUNITIONS = 4
PART_LABEL_MAX = 12
PART_VALUE_MAX = 16


@dataclass(frozen=True)
class PartUpgrade:
    stat: int        # tech.StatId
    name: str        # <= 12 chars
    level: int
    max_level: int
    cost: int        # credits for the next level (0: at the top)
    seconds: int     # work for the next level, at the station rate (0: at the top)


@dataclass(frozen=True)
class PartMunition:
    item: int        # a MARKET item id (a round of this launcher's family)
    name: str        # <= 16 chars
    have: int        # in the hold


@dataclass
class PartInfo(Message):
    """PART (0xA7): one fitted part's stats (SYSTEMS_OP ops 4-6)."""
    TYPE: ClassVar[int] = MsgType.PART
    section: int = 0
    slot: int = 0
    part: int = 0                        # PARTS id
    alloy: int = 0
    health: int = 0                      # 0..100
    hp: int = 0                          # hit points now / at full (0 / 0: not a module)
    max_hp: int = 0
    resist: tuple[int, int, int] = (100, 100, 100)   # % of thermal / kinetic / explosive taken
    lines: list[tuple[str, str]] = field(default_factory=list)
    upgrades: list[PartUpgrade] = field(default_factory=list)
    munition: int = 0                    # the round it loads (launchers), 0 = n/a
    munitions: list[PartMunition] = field(default_factory=list)
    text: str = ""                       # result of the last op (<= 60 chars)

    def write(self, w):
        w.u8(self.section).u8(self.slot).u8(self.part).u8(self.alloy).u8(self.health)
        w.u16(self.hp).u16(self.max_hp)
        for k in self.resist:
            w.u8(k)
        lines = self.lines[:MAX_PART_LINES]
        w.u8(len(lines))
        for label, value in lines:
            w.str(label[:PART_LABEL_MAX]).str(value[:PART_VALUE_MAX])
        ups = self.upgrades[:MAX_PART_UPGRADES]
        w.u8(len(ups))
        for u in ups:
            w.u8(u.stat).str(u.name[:PART_LABEL_MAX]).u8(u.level).u8(u.max_level)
            w.u32(u.cost).u16(u.seconds)
        w.u8(self.munition)
        muns = self.munitions[:MAX_PART_MUNITIONS]
        w.u8(len(muns))
        for m in muns:
            w.u8(m.item).str(m.name[:MAX_NAME]).u16(m.have)
        w.str(self.text[:60])

    @classmethod
    def read(cls, r):
        m = cls(r.u8(), r.u8(), r.u8(), r.u8(), r.u8(), r.u16(), r.u16(),
                (r.u8(), r.u8(), r.u8()))
        n = r.u8()
        if n > MAX_PART_LINES:
            raise ProtocolError("PART: too many lines")
        m.lines = [(r.str(), r.str()) for _ in range(n)]
        n = r.u8()
        if n > MAX_PART_UPGRADES:
            raise ProtocolError("PART: too many upgrades")
        m.upgrades = [PartUpgrade(r.u8(), r.str(), r.u8(), r.u8(), r.u32(), r.u16())
                      for _ in range(n)]
        m.munition = r.u8()
        n = r.u8()
        if n > MAX_PART_MUNITIONS:
            raise ProtocolError("PART: too many munitions")
        m.munitions = [PartMunition(r.u8(), r.str(), r.u16()) for _ in range(n)]
        m.text = r.str()
        return m


# --------------------------------------------------------------------------
# framing
# --------------------------------------------------------------------------

def encode_frame(msg_type: int, payload: bytes = b"") -> bytes:
    length = 1 + len(payload)
    if length > MAX_FRAME:
        raise ValueError(f"frame too long ({length} > {MAX_FRAME})")
    return struct.pack("<HB", length, msg_type) + payload


def encode(msg: Message) -> bytes:
    """Encode a message object as a complete frame."""
    w = Writer()
    msg.write(w)
    return encode_frame(msg.TYPE, bytes(w.buf))


def decode(msg_type: int, payload: bytes) -> Message:
    """Decode a payload. Raises UnknownMessage or ProtocolError.

    Trailing bytes beyond the defined fields are ignored (forward compat).
    """
    cls = REGISTRY.get(msg_type)
    if cls is None:
        raise UnknownMessage(msg_type)
    return cls.read(Reader(payload))


def decode_frame(frame: bytes) -> Message:
    """Decode exactly one complete frame (convenience for tests/tools)."""
    frames = FrameDecoder().feed(frame)
    if len(frames) != 1:
        raise ProtocolError("expected exactly one frame")
    return decode(*frames[0])


class FrameDecoder:
    """Incremental frame splitter. ``feed`` returns complete (type, payload)."""

    def __init__(self) -> None:
        self.buf = bytearray()

    def feed(self, data: bytes) -> list[tuple[int, bytes]]:
        self.buf += data
        out: list[tuple[int, bytes]] = []
        while len(self.buf) >= 2:
            length = self.buf[0] | (self.buf[1] << 8)
            if length == 0 or length > MAX_FRAME:
                raise ProtocolError(f"bad frame length {length}")
            if len(self.buf) < 2 + length:
                break
            msg_type = self.buf[2]
            payload = bytes(self.buf[3:2 + length])
            del self.buf[:2 + length]
            out.append((msg_type, payload))
        return out

    @property
    def pending(self) -> int:
        return len(self.buf)
