"""PROTOCOL.md must be byte-identical in the server and client repos."""
from pathlib import Path

import pytest

SERVER_COPY = Path(__file__).resolve().parent.parent / "PROTOCOL.md"
CLIENT_COPY = Path("/Users/acagliano/CEdev/source/expance-client/PROTOCOL.md")


def test_server_protocol_present():
    assert SERVER_COPY.is_file()
    from expance_server import protocol as P
    head = f"ExpanCE wire protocol, version {P.PROTO_MAJOR}.{P.PROTO_MINOR}\n"
    assert head.encode() in SERVER_COPY.read_bytes()


def test_client_protocol_identical():
    if not CLIENT_COPY.is_file():
        pytest.skip(f"client repo copy not found at {CLIENT_COPY}")
    assert CLIENT_COPY.read_bytes() == SERVER_COPY.read_bytes(), \
        "PROTOCOL.md differs between expance-server and expance-client"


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
