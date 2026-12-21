"""PROTOCOL.md is the source of truth: it must name the protocol version and
the limits in protocol.py. (The client keeps a byte-identical copy; it checks
that on its side.)"""
from pathlib import Path

SERVER_COPY = Path(__file__).resolve().parent.parent / "PROTOCOL.md"


def test_server_protocol_present():
    assert SERVER_COPY.is_file()
    from expance_server import protocol as P
    head = f"ExpanCE wire protocol, version {P.PROTO_MAJOR}.{P.PROTO_MINOR}\n"
    assert head.encode() in SERVER_COPY.read_bytes()


def test_constants_match_spec_text():
    from expance_server import protocol as P
    text = SERVER_COPY.read_text()
    assert f"port **{P.DEFAULT_PORT}**" in text
    assert f"1..{P.MAX_FRAME}" in text
    assert f"at most {P.MAX_BODIES}" in text
    assert f"at most {P.MAX_WEAPONS}" in text
    assert f"at most {P.MAX_PRIMS}; the frame stays within {P.MAX_FRAME} bytes" in text
    assert f"at most {P.MAX_CONTACTS}, nearest first" in text
    assert f"**{P.TICK_RATE} ticks/s**" in text
