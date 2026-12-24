"""The website's chat box (webchat.py): handles, limits, spam."""
import json

import pytest

from expance_server import protocol as P
from expance_server import web as W
from expance_server import webchat as WC
from expance_server.commands import Blocks

from .test_session import Client, run

IP, OTHER = "8.8.8.8", "9.9.9.9"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Server:
    """What WebChat needs of a GameServer."""

    def __init__(self, clock, path=None, pilots=("Ace",)):
        self.blocks, self.said, self.store = Blocks(path, clock), [], self
        self.pilots = {p.lower() for p in pilots}

    def callsign_owner(self, name):
        return name if name.lower() in self.pilots else None

    def playing(self):
        return []

    def post_web_chat(self, text, ip, name):
        self.said.append((name, text))
        return text


@pytest.fixture
def chat():
    clock = Clock()
    w = WC.WebChat(Server(clock), None, clock)
    w.handles.clock = clock
    return w, w.server, clock


def test_three_a_second_and_no_longer_wait(chat):
    w, server, clock = chat
    assert [w.post(f"line {i}", IP)[0] for i in range(4)] == [200, 200, 200, 429]
    assert w.post("me too", OTHER)[0] == 200
    clock.t += 1.1
    assert w.post("again", IP)[0] == 200


def test_a_lively_talker_is_never_blocked(chat):
    w, server, clock = chat
    for i in range(300):                      # a line every 3 s for a quarter of an hour
        clock.t += 3
        assert w.post(f"line {i}", IP)[0] == 200


def test_everybody_together_is_limited(chat):
    w, server, clock = chat
    got = [w.post("hi", f"8.8.4.{i}")[0] for i in range(1, WC.ALL[0] + 2)]
    assert got == [200] * WC.ALL[0] + [429]


@pytest.mark.parametrize("step,text", [(0.0, "{}"), (0.4, "{}"), (5.0, "BUY")])
def test_spam_is_blocked_longer_each_time(chat, step, text):
    """Hammering past the limit; a steady flood within it; the same line."""
    w, server, clock = chat
    for want in ("1 hour", "1 day", "7 days", "7 days"):
        for i in range(60):
            clock.t += step
            status, body = w.post(text.format(i), IP)
            if status == 403:
                break
        assert status == 403 and want in body["error"]
        assert w.post("please", IP)[0] == 403 and w.post("hello", OTHER)[0] == 200
        rec = server.blocks.get("web", IP)
        clock.t = rec["until"] - 60
        assert w.post("please", IP)[0] == 403
        clock.t += 61
        assert w.post("sorry", IP)[0] == 200


def test_an_admin_can_unblock(chat):
    w, server, clock = chat
    w.post("/handle Zed", IP)
    while w.post("x", IP)[0] != 403:
        clock.t += 1
    assert server.blocks.listing() == ["Zed web chat block (1 hour left)"]
    assert w.unblock("nobody") is None
    assert w.unblock("zed") == "Zed" and w.post("thanks", IP)[0] == 200


def test_an_ipv6_home_is_one_visitor(chat):
    w, server, clock = chat
    for i in range(3):
        assert w.post("a" * (i + 1), f"2606:4700::{i + 1}")[0] == 200
    assert w.post("b", "2606:4700::9")[0] == 429
    assert w.post("b", "2606:4700:0:1::9")[0] == 200


def test_a_shared_proxy_address_is_limited_but_never_blocked(chat):
    w, server, clock = chat
    got = {w.post("same", "172.18.0.2")[0] for _ in range(100)}
    assert got == {200, 429} and not server.blocks.data["web"]
    clock.t += 2
    status, body = w.post("/handle Zed", "172.18.0.2")
    assert status == 409 and "apart" in body["error"]


def test_a_handle_replaces_web(chat):
    w, server, clock = chat

    def say(text, ip=IP):
        clock.t += 1
        return w.post(text, ip)
    say("one")
    assert say("/handle Zed") == (200, {"ok": True, "as": "Zed", "note": "You are now Zed."})
    assert say("two")[1]["as"] == "Zed" and w.name(IP) == "Zed"
    assert say("/handle zed", OTHER)[0] == 409            # somebody's
    assert say("/handle ACE", OTHER)[0] == 409            # a pilot's
    for bad in ("server", "WEB", "two words", "x" * 17, "<b>"):
        assert say(f"/handle {bad}", OTHER)[0] == 400
    assert say("/ban Ace")[0] == 400
    assert "Zed" in say("/handle")[1]["note"]
    server.pilots.add("zed")                              # a pilot takes it: theirs
    say("three")
    server.pilots.discard("zed")
    say("/handle off")
    say("four")
    assert server.said == [("WEB", "one"), ("Zed", "two"), ("WEB", "three"), ("WEB", "four")]
    assert say("/handle Zed", OTHER)[0] == 200            # free again


def test_handles_outlast_a_restart_and_lapse(tmp_path):
    clock, path = Clock(), str(tmp_path / "web_handles.json")
    h = WC.Handles(path, clock)
    h.bind(IP, "Zed")
    h = WC.Handles(path, clock)
    clock.t += 60 * 86400
    assert h.get(IP) == "Zed"                             # (and used: kept on)
    clock.t += 60 * 86400
    assert h.get(IP) == "Zed"
    clock.t += WC.HANDLE_AGE + 1
    assert h.get(IP) is None and h.owner("zed") is None
    (tmp_path / "web_handles.json").write_text("[1]")
    assert WC.Handles(path, clock).data == {}


def test_a_long_line_reaches_calculators_in_pieces():
    async def t(server, port):
        a = await Client.connect(port)
        await a.play("ACE")
        text = " ".join(["word%02d" % i for i in range(30)])
        status, body = server.web_talk.post(text, IP)
        assert status == 200 and body["text"] == text[:WC.MAX_LINE].rstrip()
        got = []
        while sum(len(x) + 1 for x in got) <= len(body["text"]):
            m, _ = await a.until(lambda m: isinstance(m, P.Chat))
            assert m.flags == P.CHAT_WEB and len(m.text) <= P.MAX_CHAT
            got.append(m.text)
        assert " ".join(got) == body["text"] and len(got) > 1
        hist = json.loads(server.chat_json(0, history=True))["lines"]
        assert [x["text"] for x in hist] == [body["text"]]          # whole on the page
        assert (await a.until(lambda m: True)) is not None
        server.web_talk.post("/handle ace", IP)                     # playing now: refused
        assert server.web_talk.name(IP) == "WEB"
    run(t)


def test_an_ip_banned_address_and_a_closed_chat():
    async def t(server, port):
        server.blocks.add("ip", IP, 600, "Ace", "BOSS")
        assert server.web_talk.post("hi", IP)[0] == 403 and server.web_talk.post("hi", OTHER)[0] == 200
        server.web_chat = False
        assert server.web_talk.post("ho", OTHER)[0] == 403
    run(t)


def test_the_page_learns_its_name():
    site = W.Site(W.SiteInfo(), None, lambda: {}, chat_name=lambda ip: f"at {ip}",
                  chat_feed=lambda after, history=False: b"{}")
    r = site.handle(W.Request("GET", "/chat.json", "me=1", {}, b"", IP))
    assert json.loads(r.body) == {"as": f"at {IP}"}


def test_an_untrusted_proxy_is_noticed():
    assert W._unheard("172.18.0.2", {"x-real-ip": IP})
    assert not W._unheard("172.18.0.2", {}) and not W._unheard(OTHER, {"x-real-ip": IP})
