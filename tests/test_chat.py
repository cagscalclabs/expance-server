"""Chat (chat.py): in game (CHAT 0x1A / 0x9C) and from the website (web.py)."""
import asyncio
import json
import urllib.parse

import pytest

from expance_server import chat as CH
from expance_server import protocol as P
from expance_server import web as W

from .test_session import Client, run


# ---------------------------------------------------------------- the line
def test_clean_keeps_what_a_calculator_shows():
    assert CH.clean("  hello   there  ") == "hello there"
    assert CH.clean("café “ok”\x07") == "caf ok"
    assert CH.clean("\t\n ") == ""
    assert CH.clean("x" * 100) == "x" * P.MAX_CHAT
    assert CH.clean("a" * 63 + " b") == "a" * 63      # cut, no trailing space


def test_wire_round_trip():
    m = P.decode_frame(P.encode(P.ChatSend("hi all")))
    assert m == P.ChatSend("hi all")
    m = P.decode_frame(P.encode(P.Chat(P.CHAT_WEB, "WEB", "hello pilots")))
    assert (m.flags, m.sender, m.text) == (P.CHAT_WEB, "WEB", "hello pilots")


def test_bucket():
    t = [0.0]
    b = CH.Bucket(3, 0.5, clock=lambda: t[0])
    assert [b.take() for _ in range(4)] == [True, True, True, False]
    t[0] = 2.0
    assert b.take() and not b.take()


def test_feed_newer_than_and_recent_only():
    t = [1000.0]
    f = CH.ChatFeed(clock=lambda: t[0])
    f.add("ACE", "one")
    t[0] += 10
    f.add("BOB", "two")
    body = json.loads(f.body(1))
    assert body["enabled"] and body["last"] == 2
    assert [x["text"] for x in body["lines"]] == ["two"]
    t[0] += CH.FEED_AGE - 5                    # ACE's line is too old now, BOB's is not
    assert [x["from"] for x in json.loads(f.body(0))["lines"]] == ["BOB"]


def test_history_keeps_everything_said_lately():
    t = [1000.0]
    f = CH.ChatFeed(clock=lambda: t[0])
    f.add("ACE", "one")
    f.add("WEB", "hi pilots", web=True)
    t[0] += CH.FEED_AGE + 10                   # gone from the bubbles' feed ...
    f.add("BOB", "two")
    assert [x["text"] for x in json.loads(f.body(0))["lines"]] == ["two"]
    h = json.loads(f.history_body())           # ... not from the history
    assert [(x["from"], x["text"], x["web"]) for x in h["lines"]] == [
        ("ACE", "one", False), ("WEB", "hi pilots", True), ("BOB", "two", False)]
    t[0] += CH.HISTORY_AGE
    assert json.loads(f.history_body())["lines"] == []
    for i in range(CH.HISTORY_KEEP + 5):
        f.add("ACE", str(i))
    assert len(json.loads(f.history_body())["lines"]) == CH.HISTORY_KEEP


# ---------------------------------------------------------------- in game
def test_a_pilots_line_reaches_everyone_and_the_feed():
    async def t(server, port):
        a, b = await Client.connect(port), await Client.connect(port)
        await a.play("ACE")
        await b.join("BOB")                       # in the shipyard: still hears it
        a.send(P.ChatSend("  hello   all "))
        mine, _ = await a.until(lambda m: isinstance(m, P.Chat))
        theirs, _ = await b.until(lambda m: isinstance(m, P.Chat))
        assert (mine.flags, mine.sender, mine.text) == (P.CHAT_OWN, "ACE", "hello all")
        assert (theirs.flags, theirs.sender, theirs.text) == (0, "ACE", "hello all")
        lines = json.loads(server.chat_json(0))["lines"]
        assert [(x["from"], x["text"]) for x in lines] == [("ACE", "hello all")]
    run(t)


def test_a_pilot_sending_too_fast_is_told_to_slow_down():
    async def t(server, port):
        a = await Client.connect(port)
        await a.play("ACE")
        for i in range(CH.PILOT_BURST + 1):
            a.send(P.ChatSend(f"line {i}"))
        m, seen = await a.until(lambda m: isinstance(m, P.Msg) and "Chat" in m.text)
        assert m.channel == P.Channel.SYSTEM
        assert sum(isinstance(x, P.Chat) for x in seen) == CH.PILOT_BURST
        assert len(json.loads(server.chat_json(0))["lines"]) == CH.PILOT_BURST
    run(t)


def test_an_empty_line_goes_nowhere():
    async def t(server, port):
        a = await Client.connect(port)
        await a.play("ACE")
        a.send(P.ChatSend("   "))
        a.send(P.Ping(9))
        _, seen = await a.until(lambda m: isinstance(m, P.Pong) and m.token == 9)
        assert not any(isinstance(x, P.Chat) for x in seen)
    run(t)


def test_a_web_line_reaches_pilots_as_web_and_stays_off_the_feed():
    async def t(server, port):
        a = await Client.connect(port)
        await a.play("ACE")
        assert server.post_web_chat("Hi from the “web”", "1.2.3.4") == "Hi from the web"
        m, _ = await a.until(lambda m: isinstance(m, P.Chat))
        assert (m.flags, m.sender, m.text) == (P.CHAT_WEB, "WEB", "Hi from the web")
        assert json.loads(server.chat_json(0))["lines"] == []
        hist = json.loads(server.chat_json(0, history=True))["lines"]
        assert [(x["from"], x["text"], x["web"]) for x in hist] == [("WEB", "Hi from the web", True)]
    run(t)


def test_web_chat_off():
    async def t(server, port):
        a = await Client.connect(port)
        await a.play("ACE")
        server.post_web_chat("anyone?", "1.2.3.4")
        a.send(P.Ping(5))
        _, seen = await a.until(lambda m: isinstance(m, P.Pong) and m.token == 5)
        assert not any(isinstance(x, P.Chat) for x in seen)
        assert json.loads(server.chat_json(0))["enabled"] is False
    run(t, web_chat=False)


# ---------------------------------------------------------------- website
class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def chat_site(clock=None):
    posted = []

    def post(text, ip, token=""):
        text = CH.clean(text)
        if text:
            posted.append((text, ip))
        return (200, {"ok": True, "text": text}, None) if text else (400, {"ok": False}, None)
    s = W.Site(W.SiteInfo(), None, lambda: {}, clock=clock or Clock(),
               chat_post=post, chat_feed=lambda after, history=False: json.dumps(
                   {"after": after, "history": history}).encode())
    return s, posted


def chat_post(s, text, ip="1.2.3.4", header=True):
    headers = {"content-type": "application/x-www-form-urlencoded"}
    if header:
        headers[W.CHAT_HEADER] = "1"
    body = urllib.parse.urlencode({"text": text}).encode()
    return s.handle(W.Request("POST", "/chat", "", headers, body, ip))


def test_web_post_sends_and_answers_with_the_line():
    s, posted = chat_site()
    r = chat_post(s, "  hello  pilots ")
    assert r.status == 200 and r.ctype == "application/json"
    assert json.loads(r.body) == {"ok": True, "text": "hello pilots"}
    assert posted == [("hello pilots", "1.2.3.4")]


def test_web_post_needs_the_page_header():
    s, posted = chat_site()
    assert chat_post(s, "spam", header=False).status == 403
    assert posted == []


def test_web_post_refuses_empty_and_unprintable():
    s, posted = chat_site()
    assert chat_post(s, "   ").status == 400
    assert chat_post(s, "☃☃", ip="2.2.2.2").status == 400
    assert posted == []


def test_web_chat_json_and_off():
    s, _ = chat_site()
    r = s.handle(W.Request("GET", "/chat.json", "after=7", {}, b"", "1.2.3.4"))
    assert r.status == 200 and json.loads(r.body) == {"after": 7, "history": False}
    r = s.handle(W.Request("GET", "/chat.json", "after=x", {}, b"", "1.2.3.4"))
    assert json.loads(r.body) == {"after": 0, "history": False}
    r = s.handle(W.Request("GET", "/chat.json", "history=1", {}, b"", "1.2.3.4"))
    assert json.loads(r.body) == {"after": 0, "history": True}
    off = W.Site(W.SiteInfo(), None, lambda: {})
    with pytest.raises(W.HttpError):
        chat_post(off, "hi")
    with pytest.raises(W.HttpError):
        off.handle(W.Request("GET", "/chat.json", "", {}, b"", "1.2.3.4"))
    assert s.handle(W.Request("POST", "/map", "", {}, b"", "1.2.3.4")).status == 405


# ---------------------------------------------------------------- who comes and goes
def test_signing_in_and_out_is_said_in_the_chat(monkeypatch):
    from expance_server import session as SS
    monkeypatch.setattr(SS, "AWAY_S", 0.4)

    async def t(server, port):
        a, b = await Client.connect(port), await Client.connect(port)
        await a.play("ACE")
        await b.play("BOB")                              # the first time: an ALERT, as ever
        m, _ = await a.until(lambda m: isinstance(m, P.Msg) and "joined" in m.text)
        assert m.text == "BOB has joined the server!"

        def notes():
            return [(x["from"], x["text"]) for x in json.loads(server.chat_json(0))["lines"] if x.get("note")]
        assert notes() == []
        b.send(P.Bye())
        m, _ = await a.until(lambda m: isinstance(m, P.Chat))
        assert (m.flags, m.sender, m.text) == (P.CHAT_NOTE, "BOB", "signed out")
        b = await Client.connect(port)
        await b.play("BOB")
        m, _ = await a.until(lambda m: isinstance(m, P.Chat))
        assert (m.flags, m.sender, m.text) == (P.CHAT_NOTE, "BOB", "signed in")
        assert notes() == [("BOB", "signed out"), ("BOB", "signed in")]
        assert [x.get("note") for x in server.chat_feed.since()] == [True, True]      # the PDA and the History too
        monkeypatch.setattr(SS, "AWAY_S", 60.0)
        b.send(P.Bye())                                  # a lost connection, back at once: not a word
        await asyncio.sleep(0.2)
        b = await Client.connect(port)
        await b.play("BOB")
        await asyncio.sleep(0.3)
        assert len(notes()) == 2 and not server.away
    run(t)
