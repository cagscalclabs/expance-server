"""Byte-exact framing tests for every message type in PROTOCOL.md."""
import pytest

from expance_server import protocol as P

# (message object, exact frame bytes)
D = P.WireDesign(1, ((3,), (2, 9), (), (8,), (0,), (1,)))
D_BYTES = bytes([1, 1, 3, 2, 2, 9, 0, 1, 8, 1, 0, 1, 1])
SECS = [P.SectionStatus(100, 80, 5), P.SectionStatus(90, 0, 120)] + [P.SectionStatus(0, 0, 0)] * 4

import struct


def frame(t: int, payload: bytes) -> bytes:
    return struct.pack("<HB", len(payload) + 1, t) + payload


MODEL = P.WireModel(((10, 0, 0), (-5, -4, 1), (-5, 4, -1)), ((0, 1, 2, 0), (1, 2, 255, 7)))
MODEL_BYTES = bytes([1, 3, 2, 10, 0, 0, 0xFB, 0xFC, 1, 0xFB, 4, 0xFF,
                     0, 1, 2, 0, 1, 2, 255, 7])

# (message object, exact frame bytes)
VECTORS = [
    # client -> server
    (P.Hello(1, 3, "Kai"), bytes([0x07, 0x00, 0x01, 0x01, 0x03, 0x03]) + b"Kai"),
    (P.Hello(name="Kai"), frame(0x01, bytes([P.PROTO_MAJOR, P.PROTO_MINOR, 3]) + b"Kai"
                                + bytes([0]))),
    (P.Hello(name="Kai", session_id=bytes(range(8))),
     frame(0x01, bytes([P.PROTO_MAJOR, P.PROTO_MINOR, 3]) + b"Kai" + bytes([8])
           + bytes(range(8)))),
    (P.Proof(bytes(range(32))), frame(0x04, bytes(range(32)))),
    (P.Ping(0xBEEF), bytes([0x03, 0x00, 0x02, 0xEF, 0xBE])),
    (P.Bye(), bytes([0x01, 0x00, 0x03])),
    (P.Input(7, 0x0121, 0xBEEF), bytes([0x06, 0x00, 0x10, 0x07, 0x21, 0x01, 0xEF, 0xBE])),
    (P.Scan(), bytes([0x01, 0x00, 0x12])),
    (P.ActionMsg(7), bytes([0x02, 0x00, 0x13, 0x07])),
    (P.ViewAck(0x1234), bytes([0x03, 0x00, 0x14, 0x34, 0x12])),
    (P.PowerSet(2, 7), bytes([0x03, 0x00, 0x15, 0x02, 0x07])),
    (P.Course(128, 127, 0xFF), bytes([0x04, 0x00, 0x16, 0x80, 0x7F, 0xFF])),
    (P.Trade(1, -5), bytes([0x04, 0x00, 0x17, 0x01, 0xFB, 0xFF])),
    (P.SystemsOp(2, 0xFF, 3, 1), bytes([0x05, 0x00, 0x19, 0x02, 0xFF, 0x03, 0x01])),
    (P.Target(0x1234, 0x01), bytes([0x04, 0x00, 0x18, 0x34, 0x12, 0x01])),
    (P.DesignMsg(1, D), bytes([0x0F, 0x00, 0x20, 0x01]) + D_BYTES),
    (P.Asset(0, len(MODEL_BYTES), 0, MODEL_BYTES),
     frame(0x21, b"\x00" + struct.pack("<HH", len(MODEL_BYTES), 0) + MODEL_BYTES)),
    (P.Asset(2, 4099, 1000, b"\x05\xff"),
     frame(0x21, bytes([2]) + struct.pack("<HH", 4099, 1000) + b"\x05\xff")),
    (P.AssetManifest([(0, 1), (1, 2), (6, 2)]),
     bytes([0x08, 0x00, 0x22, 0x03, 0, 1, 1, 2, 6, 2])),
    # server -> client
    (P.Welcome(1, 5, 0x0102, 10, 0x01, "Hi"),
     bytes([0x0A, 0x00, 0x81, 0x01, 0x05, 0x02, 0x01, 0x0A, 0x01, 0x02]) + b"Hi"),
    (P.Login(600, "auth.example/device", "ABCD-EFGH"),
     bytes([0x21, 0x00, 0x84]) + struct.pack("<H", 600) + bytes([19]) + b"auth.example/device"
     + bytes([9]) + b"ABCD-EFGH"),
    (P.Reject(4, "Name in use."),
     bytes([0x0F, 0x00, 0x82, 0x04, 0x0C]) + b"Name in use."),
    (P.Pong(0x0001), bytes([0x03, 0x00, 0x83, 0x01, 0x00])),
    (P.Tokens(bytes(range(8)), bytes(range(100, 132))),
     frame(0x85, bytes(range(8)) + bytes(range(100, 132)))),
    (P.Challenge(bytes(range(16))), frame(0x86, bytes(range(16)))),
    (P.Systems(0x03, (5, 0x0102, 0, 9, 4, 7), 2, 1, 4, 2, 300, 87,
               [P.SystemRow(1, 4, 0x95, 1, 50, 6, 0x0201)], "Ok",
               hull_alloy=1, hull_plates=30, hull_build_s=0x0496,
               queued=2, kits=1, slot_plates=8, slot_mask=0x3D,
               slot_jobs=2, slot_section=4, slot_left=0x0102),
     frame(0xA6, bytes([0x03, 5, 0, 0x02, 0x01, 0, 0, 9, 0, 4, 0, 7, 0, 2, 1, 4, 2]) + struct.pack("<H", 300)
           + bytes([87, 1, 30, 0, 0x96, 0x04]) + bytes([2, 1, 0, 8, 0, 0x3D, 2, 4, 2, 1])
           + bytes([1, 1, 4, 0x95, 1, 50, 6, 0x01, 0x02, 2]) + b"Ok")),
    (P.Systems(), frame(0xA6, bytes(35) + bytes([0, 0]))),
    (P.PartInfo(2, 1, 6, 1, 80, 16, 20, (75, 85, 90), [("Mass", "8 t")],
                [P.PartUpgrade(5, "Magazine", 1, 3, 700, 120)], 8,
                [P.PartMunition(1, "Rkt", 4)], "Ok"),
     frame(0xA7, bytes([2, 1, 6, 1, 80, 16, 0, 20, 0, 75, 85, 90, 1, 4]) + b"Mass"
           + bytes([3]) + b"8 t" + bytes([1, 5, 8]) + b"Magazine" + bytes([1, 3])
           + struct.pack("<IH", 700, 120) + bytes([8, 1, 1, 3]) + b"Rkt" + bytes([4, 0, 2])
           + b"Ok")),
    (P.PartInfo(), frame(0xA7, bytes(9) + bytes([100, 100, 100]) + bytes(5))),
    (P.Sector(128, 9, 0xA1B2, [P.Body(1, 0, -65536, 32768, 700000, "Earth"),
                               P.Body(3, -1, 2, 3, 1)]),
     frame(0x90, bytes([128, 9, 0xB2, 0xA1, 2])
           + struct.pack("<BiiiI", 1, 0, -65536, 32768, 700000) + bytes([5]) + b"Earth"
           + struct.pack("<BiiiI", 3, -1, 2, 3, 1) + bytes([0]))),
    (P.Sector(0, 0, 0, []), bytes([0x06, 0x00, 0x90, 0, 0, 0, 0, 0])),
    (P.Status(0x0203, 4, 5, 65536, -32768, 7, 64, 0x2D, 300, 250, 89_937_737, 23, 60, 19,
              70, 255, 99, SECS, 0,
              [P.WeaponStatus(5, 0, 1, 255, 100), P.WeaponStatus(6, 2, 0, 3, 40, 20)],
              0x0010, 123_456, 77, 15_000, 0x01, 92, 160, 75, 128, 129, 5, 1, 3,
              (100, 40, 0, 7, 100, 255), 0xC2, 3, (0x0011,), 3),
     frame(0x92, struct.pack("<HBBiiiBBIIIBBBBBB", 0x0203, 4, 5, 65536, -32768, 7, 64, 0x2D,
                             300, 250, 89_937_737, 23, 60, 19, 70, 255, 99)
           + bytes([100, 80, 5, 90, 0, 120] + [0] * 12
                   + [0, 2, 5, 0, 1, 255, 100, 0xFF, 0xFF, 6, 2, 0, 3, 40, 20, 0])
           + struct.pack("<HIBIB", 0x0010, 123_456, 77, 15_000, 0x01) + bytes([92, 160, 75, 128, 129, 5, 1, 3,
                                                                               100, 40, 0, 7, 100, 255, 0xC2,
                                                                               3, 0x11, 0, 0, 0, 3]))),
    (P.Event(4, (128 << 8) | 7, 0), bytes([0x06, 0x00, 0x93, 0x04, 0x07, 0x80, 0x00, 0x00])),
    (P.Msg(1, "Go"), bytes([0x05, 0x00, 0x94, 0x01, 0x02]) + b"Go"),
    (P.ChatSend("hi"), bytes([0x04, 0x00, 0x1A, 0x02]) + b"hi"),
    (P.Chat(3, "AB", "yo"), bytes([0x08, 0x00, 0x9C, 0x03, 0x02]) + b"AB" + bytes([0x02]) + b"yo"),
    (P.LongScan([P.ScanEntry(1, 2, 3, 0, 1), P.ScanEntry(255, 15, 0, 1, 0)]),
     bytes([0x0C, 0x00, 0x95, 0x02, 1, 2, 3, 0, 1, 255, 15, 0, 1, 0])),
    (P.LongScan([]), bytes([0x02, 0x00, 0x95, 0x00])),
    (P.View(0x0102, 0x07, [P.Prim(P.Op.LINE, (4, -1, 2, 300, 191)),
                           P.Prim(P.Op.DOT, (1, 160, 96, 2)),
                           P.Prim(P.Op.DISC, (7, -5, 10, 600)),
                           P.Prim(P.Op.ARROW, (2, 64)),
                           P.Prim(P.Op.SPRITE, (5, 100, -20))], 90, 0xC3, 0x0123, [(2, 32), (1, 0), (1, -6)]),
     bytes([0x32, 0x00, 0x96, 0x02, 0x01, 0x07, 90, 0xC3, 0x23, 0x01, 0x03, 0x05,
            2, 32, 1, 0, 1, 0xFA,
            P.Op.LINE, 4, 0xFF, 0xFF, 2, 0, 0x2C, 0x01, 0xBF, 0x00,
            P.Op.DOT, 1, 0xA0, 0x00, 0x60, 0x00, 2,
            P.Op.DISC, 7, 0xFB, 0xFF, 0x0A, 0x00, 0x58, 0x02,
            P.Op.ARROW, 2, 64,
            P.Op.SPRITE, 5, 100, 0, 0xEC, 0xFF])),
    (P.Sprite(3, 0x03, 10, 4, 100, 20, 18, b"\x01\x02"),
     frame(0x99, bytes([3, 3, 10, 4]) + struct.pack("<HHH", 100, 20, 18) + b"\x01\x02")),
    (P.Palette(250, bytes([1, 2, 3, 250, 251, 252])),
     frame(0x9A, bytes([250, 2, 1, 2, 3, 250, 251, 252]))),
    (P.Notice(0, "Hi", "a\nb"),
     frame(0x9B, bytes([0, 2]) + b"Hi" + bytes([3, 0]) + b"a\nb")),
    (P.Contacts([P.Contact(0x0102, 2, -63, 10, 0, 3_000_000_000, 192, 100)]),
     frame(0x97, bytes([0x01, 0x02, 0x01, 0x02, 0xC1, 0x0A, 0x00])
           + struct.pack("<I", 3_000_000_000) + bytes([192, 100]))),
    (P.Power(120, 120, 95, 400, 400, [P.SystemPower(0, 10, 80, 100),
                                      P.SystemPower(6, 10, 10, 75)], 100, 499),
     frame(0x98, struct.pack("<HHHHHB", 120, 120, 95, 400, 400, 2)
           + bytes([0, 10, 80, 0, 100, 6, 10, 10, 0, 75, 100, 0, 0xF3, 0x01]))),
    (P.Parts([P.WirePart(5, "Laser", "LSR", 5, 1400, 6, -5, 0x3D, "Hot")], 12, 23),
     bytes([0x1A, 0x00, 0xA0, 23, 12, 0x01, 0x05, 0x05]) + b"Laser" + bytes([0x03]) + b"LSR"
     + bytes([5, 0x78, 0x05, 6, 0xFB, 0xFF, 0x3D, 0x03]) + b"Hot"),
    (P.DesignResult(0, 1, 7300, -150, 14850, 166, 120, 115, 89_937_737, 20, 27, 60, 8,
                    0, 400, (28, 8, 8, 28, 8, 8), "OK", 10_000),
     frame(0xA1, struct.pack("<BBIiIHHHIBBBBBHI", 0, 1, 7300, -150, 14850, 166, 120, 115,
                             89_937_737, 20, 27, 60, 8, 0, 400, 10_000)
           + bytes([28, 8, 8, 28, 8, 8, 2]) + b"OK")),
    (P.Frames(15000, [P.WireFrame(1, "Skiff", (2, 2, 2, 2, 1, 1), 40, 70, 60, 1000)]),
     frame(0xA2, struct.pack("<IB", 15000, 1) + bytes([1, 5]) + b"Skiff"
           + bytes([2, 2, 2, 2, 1, 1]) + struct.pack("<HHHH", 40, 70, 60, 1000))),
    (P.Templates([P.WireTemplate("A", "b", D)], None),
     bytes([0x14, 0x00, 0xA3, 0x01, 0x01]) + b"A" + bytes([0x01]) + b"b" + D_BYTES + b"\x00"),
    (P.Templates([], D), bytes([0x10, 0x00, 0xA3, 0x00, 0x01]) + D_BYTES),
    (P.AssetResult(4, 1, "ok"), bytes([0x06, 0x00, 0xA4, 0x04, 0x01, 0x02]) + b"ok"),
    (P.Market(2, 900, 10_000, 1_200, [P.MarketItem(1, "Rkt", 60, 50, 25, 20, 18, 3)], "Hi"),
     frame(0xA5, struct.pack("<BIIIB", 2, 900, 10_000, 1_200, 1) + bytes([1, 3]) + b"Rkt"
           + struct.pack("<HHHHHB", 60, 50, 25, 20, 18, 3) + bytes([2]) + b"Hi")),
    (P.Market(), frame(0xA5, struct.pack("<BIIIB", 0xFF, 0, 0, 0, 0) + b"\x00")),
    (P.Hint(8, 128, 127, 7, 0x0102, "Orbit Io: 3 ls"),
     frame(0xA9, bytes([8, 128, 127, 7, 2, 1, 14]) + b"Orbit Io: 3 ls")),
    (P.Panel(P.PanelId.STATION, 1, ["Buy", "Sell"], 2, P.PANEL_SEL, "Waypoint", "9 cr", "Cart",
             [40, 0], "Item|Qty|Cr", 3, 0,
             [P.PanelRow(P.PANEL_ROW_HEAD, "Ammo"), P.PanelRow(0, "Torpedo|4|800")],
             "A|B", "!No", "+/-"),
     frame(0xA8, bytes([1, 1, 2, 3]) + b"Buy" + bytes([4]) + b"Sell" + bytes([2, 1, 8]) + b"Waypoint"
           + bytes([4]) + b"9 cr" + bytes([4]) + b"Cart" + bytes([2, 40, 0, 11]) + b"Item|Qty|Cr"
           + bytes([3, 0, 2, 1, 4]) + b"Ammo" + bytes([0, 13]) + b"Torpedo|4|800"
           + bytes([3]) + b"A|B" + bytes([3]) + b"!No" + bytes([3]) + b"+/-")),
    (P.PanelOp(P.PanelId.STATION, 2, 5, P.PanelKey.TEXT, "Kestrel"),
     frame(0x1B, bytes([1, 2, 5, 8, 7]) + b"Kestrel")),
    (P.UiAck(P.UiClass.DOCK, P.UiSub.STATION, 2, 5, P.UiKey.TEXT, "Kestrel"),
     frame(0x1C, bytes([1, 2, 2, 5, 8, 7]) + b"Kestrel")),
    (P.Ui(P.UiClass.DOCK, P.UiSub.STATION, 1, ["Buy", "Sell"], 2, P.UI_F_SEL, 0xFF,
          "Waypoint", "9 cr", "Cart", [40, 0], "Item|Qty|Cr", 3, 0,
          [P.PanelRow(P.PANEL_ROW_HEAD, "Ammo"), P.PanelRow(0, "Torpedo|4|800")],
          "A|B", "!No", "+/-"),
     frame(0xAA, bytes([1, 2, 1, 2, 3]) + b"Buy" + bytes([4]) + b"Sell"
           + bytes([2, 1, 0xFF, 8]) + b"Waypoint"
           + bytes([4]) + b"9 cr" + bytes([4]) + b"Cart" + bytes([2, 40, 0, 11]) + b"Item|Qty|Cr"
           + bytes([3, 0, 2, 1, 4]) + b"Ammo" + bytes([0, 13]) + b"Torpedo|4|800"
           + bytes([3]) + b"A|B" + bytes([3]) + b"!No" + bytes([3]) + b"+/-")),
]


@pytest.mark.parametrize("msg,frame", VECTORS, ids=lambda v: type(v).__name__ if isinstance(v, P.Message) else "")
def test_encode_exact(msg, frame):
    assert P.encode(msg) == frame


@pytest.mark.parametrize("msg,frame", VECTORS, ids=lambda v: type(v).__name__ if isinstance(v, P.Message) else "")
def test_decode_exact(msg, frame):
    assert P.decode_frame(frame) == msg


def test_type_codes_match_spec():
    expect = {"HELLO": 1, "PING": 2, "BYE": 3, "PROOF": 4, "INPUT": 0x10, "SCAN": 0x12,
              "ACTION": 0x13, "VIEW_ACK": 0x14, "POWER_SET": 0x15, "COURSE": 0x16,
              "TRADE": 0x17, "TARGET": 0x18, "SYSTEMS_OP": 0x19, "CHAT_SEND": 0x1A,
              "PANEL_OP": 0x1B, "UI_ACK": 0x1C,
              "DESIGN": 0x20, "ASSET": 0x21, "ASSET_MANIFEST": 0x22,
              "WELCOME": 0x81, "REJECT": 0x82, "PONG": 0x83, "LOGIN": 0x84, "TOKENS": 0x85,
              "CHALLENGE": 0x86,
              "SECTOR": 0x90,
              "STATUS": 0x92, "EVENT": 0x93, "MESSAGE": 0x94, "LONGSCAN": 0x95,
              "VIEW": 0x96, "CONTACTS": 0x97, "POWER": 0x98, "SPRITE": 0x99, "PALETTE": 0x9A,
              "NOTICE": 0x9B, "CHAT": 0x9C, "PARTS": 0xA0,
              "DESIGN_RESULT": 0xA1, "FRAMES": 0xA2, "TEMPLATES": 0xA3,
              "ASSET_RESULT": 0xA4, "MARKET": 0xA5,
              "SYSTEMS": 0xA6, "PART": 0xA7, "PANEL": 0xA8, "HINT": 0xA9, "UI": 0xAA}
    assert {m.name: m.value for m in P.MsgType} == expect
    assert set(P.REGISTRY) == set(expect.values())


def test_all_registry_types_have_vectors():
    covered = {msg.TYPE for msg, _ in VECTORS}
    assert covered == set(P.REGISTRY)


@pytest.mark.parametrize("msg_type,payload", [
    (0x01, bytes([P.PROTO_MAJOR, P.PROTO_MINOR, 3]) + b"Kai" + bytes([5]) + bytes(5)),  # ID not 0/8
    (0x01, bytes([P.PROTO_MAJOR, P.PROTO_MINOR, 3]) + b"Kai" + bytes([8]) + bytes(7)),  # short ID
    (0x04, bytes(31)),                                        # short PROOF
    (0x85, bytes(39)),                                        # short TOKENS
    (0x86, bytes(15)),                                        # short CHALLENGE
])
def test_sign_in_messages_reject_bad_lengths(msg_type, payload):
    with pytest.raises(P.ProtocolError):
        P.decode(msg_type, payload)


def test_tokens_never_show_the_key():
    key = bytes(range(100, 132))
    m = P.Tokens(bytes(range(8)), key)
    assert key.hex() not in repr(m) and repr(key) not in repr(m)


def _hmac_sha256(key: bytes, msg: bytes) -> bytes:
    """RFC 2104 by hand, so the vector below does not just test hmac against itself."""
    import hashlib
    key = key.ljust(64, b"\0")
    inner = hashlib.sha256(bytes(b ^ 0x36 for b in key) + msg).digest()
    return hashlib.sha256(bytes(b ^ 0x5C for b in key) + inner).digest()


# The calculator's PROOF must match this (expance-client tools/hosttest has the same vector).
PROOF_VECTOR = (bytes(range(32)), bytes(range(0xA0, 0xB0)), bytes(range(0xC0, 0xC8)), "Kai",
                "f705224476ac2e34734eb3b5e6dc278e28eb41d984fcf9d6641518ef33e580d4")


def test_session_proof_vector():
    key, nonce, sid, name, _ = PROOF_VECTOR
    want = _hmac_sha256(key, b"EXPANCE-PROOF" + nonce + sid + bytes([len(name)]) + name.encode())
    assert P.session_proof(key, nonce, sid, name) == want
    assert want.hex() == PROOF_VECTOR[4]


def test_negative_i16_and_little_endian():
    w = P.Writer().i16(-2).u16(0x1234).u24(0x0A0B0C).i32(-2).u32(0x01020304)
    assert bytes(w.buf) == (b"\xfe\xff\x34\x12\x0c\x0b\x0a\xfe\xff\xff\xff"
                            b"\x04\x03\x02\x01")
    r = P.Reader(bytes(w.buf))
    assert (r.i16(), r.u16(), r.u24(), r.i32(), r.u32()) == (-2, 0x1234, 0x0A0B0C, -2,
                                                             0x01020304)
    with pytest.raises(ValueError):
        P.Writer().u32(-1)
    with pytest.raises(ValueError):
        P.Writer().i32(0x80000000)


def test_fix32():
    assert P.to_fix(1.0) == P.FIX_ONE
    assert P.to_fix(-32768.0) == -0x80000000
    assert P.to_fix(40000.0) == 0x7FFFFFFF           # clamped


# ---- framing -------------------------------------------------------------

def test_decoder_split_and_coalesced():
    stream = b"".join(f for _, f in VECTORS)
    dec = P.FrameDecoder()
    got = []
    for i in range(len(stream)):            # one byte at a time
        got += dec.feed(stream[i:i + 1])
    assert [P.decode(t, p) for t, p in got] == [m for m, _ in VECTORS]
    assert dec.pending == 0
    got2 = P.FrameDecoder().feed(stream)    # all at once
    assert len(got2) == len(VECTORS)


@pytest.mark.parametrize("hdr", [b"\x00\x00", b"\x01\x04", b"\xff\xff"])
def test_decoder_rejects_bad_length(hdr):
    with pytest.raises(P.ProtocolError):
        P.FrameDecoder().feed(hdr + b"\x01")


def test_decoder_accepts_max_length():
    frame = b"\x00\x04" + b"\x94" + b"\x00" * 1023
    out = P.FrameDecoder().feed(frame)
    assert len(out) == 1 and out[0][0] == 0x94 and len(out[0][1]) == 1023


def test_decoder_waits_for_partial():
    dec = P.FrameDecoder()
    assert dec.feed(b"\x03\x00\x02\xef") == []
    assert dec.feed(b"\xbe") == [(0x02, b"\xef\xbe")]


@pytest.mark.parametrize("t,payload", [
    (0x01, b""), (0x01, b"\x01\x01\x05ab"), (0x02, b"\x01"), (0x10, b"\x01\x00"),
    (0x13, b""), (0x14, b"\x01"), (0x15, b"\x01"), (0x16, b"\x01\x02"), (0x17, b"\x01\x02"),
    (0x20, b"\x00\x01\x01"), (0x21, b"\x00\x01\x02\x01"), (0x22, b"\x02\x00\x01\x01"),
    (0x81, b"\x01\x01\x00"), (0x90, b"\x00\x00\x00\x00\x01\x01" + b"\x00" * 15),
    (0x92, b"\x00" * 40), (0x93, b"\x01\x00\x00\x00"),
    (0x94, b"\x00\x03ab"), (0x95, b"\x01\x00\x00"),
    (0x96, b"\x00" * 7 + b"\x01\x01\x01"), (0x97, b"\x01" + b"\x00" * 11),
    (0x98, b"\x00" * 10 + b"\x01\x00"),
    (0xA0, b"\x01\x01"), (0xA1, b"\x00" * 20), (0xA2, b"\x78\x00\x00\x00\x01\x01\x00"),
    (0xA3, b"\x01\x00"), (0xA4, b"\x01\x01\x05ab"),
    (0xA5, b"\x00" * 13), (0xA5, b"\x00" * 13 + b"\x11"),
    (0xA5, b"\x00" * 13 + b"\x01\x01\x01R" + b"\x00" * 10),
])
def test_truncated_payloads(t, payload):
    with pytest.raises(P.ProtocolError):
        P.decode(t, payload)


def test_count_limits_on_decode():
    with pytest.raises(P.ProtocolError):
        P.decode(0x97, bytes([P.MAX_CONTACTS + 1]) + b"\x00" * 17 * 12)
    with pytest.raises(P.ProtocolError):
        P.decode(0x96, b"\x00" * 8 + bytes([P.MAX_PRIMS + 1]) + bytes([2, 0, 0, 0, 0, 0, 1]) * 121)
    with pytest.raises(P.ProtocolError):            # own-ship range past the prims
        P.decode(0x96, b"\x00" * 7 + bytes([1, 2]) + bytes([3, 0]) + bytes([2, 0, 0, 0, 0, 0, 1]) * 2)
    with pytest.raises(P.ProtocolError):
        P.decode(0x90, b"\x00\x00\x00\x00" + bytes([33]) + b"\x00" * 33 * 17)
    with pytest.raises(P.ProtocolError):
        P.decode(0x95, bytes([P.MAX_SCAN + 1]) + b"\x00" * 5 * 50)
    with pytest.raises(P.ProtocolError):
        P.decode(0x98, b"\x00" * 10 + bytes([P.MAX_SYSTEMS + 1]) + b"\x00" * 5 * 9)
    with pytest.raises(P.ProtocolError):
        P.decode(0x22, bytes([33]) + b"\x00" * 66)


def test_count_limits_on_encode():
    with pytest.raises(ValueError):
        P.encode(P.Contacts([P.Contact(i, 1, 0, 0, 0, 0, 0, 0)
                             for i in range(P.MAX_CONTACTS + 1)]))
    with pytest.raises(ValueError):
        P.encode(P.Sector(0, 0, 0, [P.Body(1, 0, 0, 0, 1)] * 33))
    P.encode(P.Contacts([P.Contact(i, 1, 0, 0, 0, 0, 0, 0) for i in range(P.MAX_CONTACTS)]))
    assert len(P.encode(P.Sector(0, 0, 0, [P.Body(1, 0, 0, 0, 1)] * 32))) <= P.MAX_FRAME + 2
    named = P.Body(1, 0, 0, 0, 1, "x" * P.BODY_NAME_MAX)
    assert len(P.encode(P.Sector(0, 0, 0, [named] * 32))) <= P.MAX_FRAME + 2


def test_sector_body_names_are_bounded():
    long = P.encode(P.Sector(0, 0, 0, [P.Body(1, 0, 0, 0, 1, "x" * 20)]))
    assert P.decode(0x90, long[3:]).bodies[0].name == "x" * P.BODY_NAME_MAX   # cut to fit
    bad = bytes([0, 0, 0, 0, 1]) + bytes(17) + bytes([P.BODY_NAME_MAX + 1]) + b"x" * 13
    with pytest.raises(P.ProtocolError):
        P.decode(0x90, bad)


def test_unknown_type():
    with pytest.raises(P.UnknownMessage) as ei:
        P.decode(0x7E, b"")
    assert ei.value.msg_type == 0x7E


def test_trailing_bytes_ignored():
    assert P.decode(0x02, b"\x01\x00\xff\xff") == P.Ping(1)


def test_string_validation():
    with pytest.raises(ValueError):
        P.encode(P.Msg(0, "tab\there"))
    with pytest.raises(ValueError):
        P.encode(P.Msg(0, "é"))
    with pytest.raises(ValueError):
        P.encode(P.Msg(0, "x" * 256))
    P.encode(P.Msg(0, "x" * 255))
    assert P.is_valid_text(" ~") and not P.is_valid_text("\x7f")


def test_frame_too_long():
    with pytest.raises(ValueError):
        P.encode_frame(0x94, b"\x00" * 1024)
    assert len(P.encode_frame(0x94, b"\x00" * 1023)) == 1026


# ---- 1.1+ specifics ---------------------------------------------------------

def test_version_constants():
    assert P.PROTO_VERSION == (P.PROTO_MAJOR, P.PROTO_MINOR) == (1, 42)
    assert (P.Hello(name="x").major, P.Hello(name="x").minor) == P.PROTO_VERSION


@pytest.mark.parametrize("payload", [
    b"\x00\x00\x00\x01\x63",                       # unknown op
    b"\x00" * 8 + b"\x01" + bytes([2, 20, 0, 0, 0, 0, 1]),  # colour out of range
    b"\x00" * 8 + b"\x01" + bytes([1, 0, 0, 0]),       # truncated LINE
    b"\x00" * 8 + b"\x01" + bytes([8, 64, 0, 0, 0, 0]),  # sprite slot out of range
    b"\x00" * 8 + b"\x01" + bytes([8, 1, 0, 0, 0]),     # truncated SPRITE
])
def test_view_rejects_bad_prims(payload):
    with pytest.raises(P.ProtocolError):
        P.decode(0x96, payload)


def test_op_sizes_match_formats():
    import struct
    for op, size in P.OP_SIZES.items():
        assert struct.calcsize("<" + P._PRIM_FMT[op]) == size, op


def test_design_slot_limit():
    with pytest.raises(P.ProtocolError):
        P.decode(0x20, bytes([0, 1, P.MAX_SLOTS + 1]) + b"\x00" * 10)
    with pytest.raises(ValueError):
        P.encode(P.DesignMsg(0, P.WireDesign(1, ((0,) * (P.MAX_SLOTS + 1),) + ((),) * 5)))


def test_sprite_slot_63_is_fine_and_colour_check_does_not_apply():
    v = P.decode(0x96, b"\x00" * 8 + b"\x01" + bytes([8, 63, 0, 0, 0, 0]))
    assert v.prims == [P.Prim(P.Op.SPRITE, (63, 0, 0))]
    with pytest.raises(P.ProtocolError, match="slot"):
        P.decode(0x96, b"\x00" * 8 + b"\x01" + bytes([8, 64, 0, 0, 0, 0]))


@pytest.mark.parametrize("hdr", [
    bytes([64, 0, 1, 1]) + struct.pack("<HHH", 0, 1, 0),             # slot
    bytes([0, 0x08, 1, 1]) + struct.pack("<HHH", 0, 1, 0),           # flags
    bytes([0, 0, 0, 1]) + struct.pack("<HHH", 0, 1, 0),              # w = 0
    bytes([0, 0, 1, 1]) + struct.pack("<HHH", 16380, 8, 0),          # past the pool
    bytes([0, 0, 1, 1]) + struct.pack("<HHH", 0, 4, 4),              # past the sprite
])
def test_sprite_header_limits(hdr):
    with pytest.raises(P.ProtocolError):
        P.decode(0x99, hdr + b"\x00")


def test_sprite_chunks_cover_the_data():
    data = bytes(range(256)) * 9
    ch = P.Sprite.chunks(7, P.SPRITE_CACHE, 40, 30, 1000, data)
    assert b"".join(c.data for c in ch) == data
    assert all(len(P.encode(c)) <= P.MAX_FRAME + 2 for c in ch)
    assert [c.at for c in ch] == [i * (P.MAX_FRAME - 1 - P.SPRITE_HDR) for i in range(len(ch))]


@pytest.mark.parametrize("payload,why", [
    (bytes([32]) + struct.pack("<HH", 4, 0) + b"\x01\x01\x01\x01", "bad tag"),
    (bytes([0]) + struct.pack("<HH", 0, 0) + b"\x01", "bad chunk"),
    (bytes([0]) + struct.pack("<HH", P.MAX_ASSET_LEN + 1, 0) + b"\x01", "bad chunk"),
    (bytes([0]) + struct.pack("<HH", 4, 3) + b"\x01\x01", "bad chunk"),
    (bytes([0]) + struct.pack("<HH", 4, 0), "bad chunk"),
])
def test_asset_decode_limits(payload, why):
    with pytest.raises(P.ProtocolError, match=why):
        P.decode(0x21, payload)


@pytest.mark.parametrize("edges,why", [
    (((0, 3, 0, 0),), "missing vertex"),
    (((0, 1, 6, 0),), "section"),
    (((0, 1, 0, 20),), "colour"),
])
def test_model_problems(edges, why):
    m = P.WireModel(((1, 0, 0), (0, 1, 0), (0, 0, 1)), edges)
    assert why in m.problem()
    assert MODEL.problem() is None
    assert P.WireModel(((0, 0, 0),), ((0, 0, 255, 0),)).problem() == "model has no size"


def test_biggest_model_fits_one_frame():
    m = P.WireModel(((1, 2, 3),) * P.MAX_MODEL_VERTS, ((0, 1, 0, 0),) * P.MAX_MODEL_EDGES)
    w = P.Writer()
    m.write(w)
    (chunk,) = P.Asset.chunks(0, bytes(w.buf) if hasattr(w, "buf") else w.getvalue())
    assert len(P.encode(chunk)) <= P.MAX_FRAME + 2


MESH = P.WireModel(((10, 0, 0), (-5, -4, 1), (-5, 4, -1), (-5, 0, 5)),
                   ((0, 3, 255, 9),),
                   ((0, 1, 2, 0, 0), (0, 2, 3, 1, P.FACE_TWO_SIDED | 4)))


def test_mesh_round_trip():
    w = P.Writer()
    MESH.write(w)
    b = w.getvalue() if hasattr(w, "getvalue") else bytes(w.buf)
    assert b[0] == P.AssetFormat.MESH and b[1:4] == bytes((4, 2, 1))
    back = P.WireModel.read(P.Reader(b))
    assert back == MESH and back.format == P.AssetFormat.MESH
    assert MESH.problem() is None


@pytest.mark.parametrize("faces, why", [
    (((0, 1, 9, 0, 0),), "index"),
    (((0, 1, 2, 7, 0),), "section"),
    (((0, 1, 2, 0, 25),), "colour"),
])
def test_mesh_problems(faces, why):
    m = P.WireModel(MESH.verts, (), faces)
    assert m.problem() is not None


@pytest.mark.parametrize("payload", [
    bytes([19, 1, 0, 0, 0]),              # below the art palette
    bytes([255, 2]) + bytes(6),           # past entry 255
    bytes([20, 0]),                       # empty
    bytes([20, 2]) + bytes(5),            # short
])
def test_palette_decode_limits(payload):
    with pytest.raises(P.ProtocolError):
        P.decode(P.MsgType.PALETTE, payload)


def test_notice_limits():
    with pytest.raises(ValueError):
        P.encode(P.Notice(0, "t", "x" * (P.MAX_NOTICE + 1)))
    with pytest.raises(ValueError):
        P.encode(P.Notice(0, "t", "tab\there"))
    with pytest.raises(P.ProtocolError):
        P.decode(P.MsgType.NOTICE, bytes([0, 0]) + bytes([1, 0]) + b"\x07")
