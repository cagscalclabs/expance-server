"""Chat commands (commands.py): who may, what they do, and what lasts."""
import asyncio
import json
import signal
import subprocess
import sys
import threading
import time
import types

import pytest

from expance_server import commands as C
from expance_server import nightly as N
from expance_server import protocol as P
from expance_server import ships as SH
from expance_server import web as W
from expance_server.__main__ import parse_args
from expance_server.store import account_key

from .test_login import provider, run, sign_in, welcomed          # noqa: F401 (fixture)
from .test_session import WARDEN, Client
from .test_session import run as run_open

ADMIN = frozenset({account_key("id-admin")})


async def join(server, port, name, sub, launch=False):
    """In the game as `name`, through a saved sign-in (no provider needed)."""
    c = await Client.connect(port)
    # A cancelled login's thread still finishes its request, and would take
    # an account a test meant for the next sign-in: so it asks nobody.
    real, done = server.oidc, threading.Event()
    server.oidc = types.SimpleNamespace(start=lambda: done.wait(10))
    c.send(P.Hello(P.PROTO_MAJOR, P.PROTO_MINOR, name))
    c.sess = None
    for _ in range(200):
        await asyncio.sleep(0.005)
        c.sess = next((s for s in server.sessions if s.name == name
                       and s.state == s.LOGIN), None)
        if c.sess:
            break
    await asyncio.sleep(0)                                        # (the task has begun)
    c.sess.login_task.cancel()
    done.set()
    server.oidc = real
    c.sess.finish_login(account_key(sub), name)
    c.sess.chat_bucket.cap = c.sess.chat_bucket.tokens = 1000
    if launch:
        c.send(P.DesignMsg(1, WARDEN))
        await c.until(lambda m: isinstance(m, P.Status))
    return c


async def say(c, line):
    """The answer to a command: the lines the pilot got before the PONG."""
    c.send(P.ChatSend(line))
    c.send(P.Ping(77))
    _, seen = await c.until(lambda m: isinstance(m, P.Pong) and m.token == 77)
    c.said = " / ".join(f"{m.sender}: {m.text}" if isinstance(m, P.Chat) else m.text
                        for m in seen if isinstance(m, (P.Chat, P.Msg)))
    return c.said


async def drain(c):
    """Discard any messages already queued at this client (e.g. join alerts)."""
    c.send(P.Ping(76))
    await c.until(lambda m: isinstance(m, P.Pong) and m.token == 76)


async def rejected(c):
    r, _ = await c.until(lambda m: isinstance(m, P.Reject))
    assert await c.closed()
    return r


async def refused(server, port, name, sub):
    c = await Client.connect(port)
    c.send(P.Hello(P.PROTO_MAJOR, P.PROTO_MINOR, name))
    for _ in range(200):
        await asyncio.sleep(0.005)
        s = next((s for s in server.sessions if s.name == name and s.state == s.LOGIN), None)
        if s:
            s.login_task.cancel()
            s.finish_login(account_key(sub), name)
            break
    return await rejected(c)


def game(provider, body, **kw):                                    # noqa: F811
    provider.accounts = [f"unused-{i}" for i in range(20)]
    kw.setdefault("admins", ADMIN)
    kw.setdefault("max_logins", 50)
    run(provider, body, **kw)


# ---------------------------------------------------------------- pieces
def test_times():
    assert [C.minutes(t) for t in ("", "perm", "30", "30m", "2h", "7d", "1W")] == [
        None, None, 1800, 1800, 7200, 604800, 604800]
    for bad in ("7 days", "0", "-3", "soon", "1y", "99999999w", "1.5h"):
        with pytest.raises(C.CommandError):
            C.minutes(bad)
    assert [C.span(s) for s in (None, 60, 5400, 7200, 86400, 604800)] == [
        "for good", "for 1 minute", "for 90 minutes", "for 2 hours", "for 1 day", "for 7 days"]


def test_what_an_ip_ban_covers():
    assert C.network("8.8.8.8") == C.network("::ffff:8.8.8.8") == "8.8.8.8"
    assert C.network("2606:4700:1:2:3::1") == C.network("2606:4700:1:2::9") == "2606:4700:1:2::/64"
    for local in ("127.0.0.1", "172.18.0.1", "192.168.2.3", "fe80::1", "", "?"):
        assert C.network(local) is None


def test_blocks_last_and_end(tmp_path):
    now, path = [1000.0], tmp_path / "bans.json"
    b = C.Blocks(path, clock=lambda: now[0])
    b.add("ban", "acct:a", None, "ACE", "BOSS")
    b.add("mute", "acct:b", 600, "BOB", "BOSS")
    b.add("ip", "8.8.8.8", 86400, "ACE", "BOSS", key="acct:a")
    b = C.Blocks(path, clock=lambda: now[0])                  # another start of the server
    assert "banned" in b.refusal("acct:a") and b.refusal("acct:b") is None
    assert b.get("mute", "acct:b") and "1 day left" in b.ip_refusal("8.8.8.8")
    now[0] += 600
    assert b.get("mute", "acct:b") is None and len(b.listing()) == 2
    assert b.lift("acct:a", ("ban", "kick", "ip")) == ["ban", "ip"]
    assert C.Blocks(path, clock=lambda: now[0]).data == {k: {} for k in C.KINDS}


def test_an_unreadable_ban_file_is_kept(tmp_path, caplog):
    path = tmp_path / "bans.json"
    path.write_text("{oops")
    b = C.Blocks(path)
    assert "NO BANS" in caplog.text and b.listing() == []
    b.add("ban", "acct:a", None, "ACE", "BOSS")
    assert (tmp_path / "bans.json.bad").read_text() == "{oops"


def test_settings():
    a = parse_args(["--admins", "one, acct:two  three"], environ={})
    assert a.admin_keys == {"acct:one", "acct:two", "acct:three"}
    assert parse_args([], environ={}).admin_keys == frozenset()
    assert parse_args([], environ={"EXPANCE_ADMINS": "x"}).admin_keys == {"acct:x"}
    with pytest.raises(SystemExit):
        parse_args(["--trusted-proxies", "caddy"], environ={})
    assert parse_args([], environ={}).proxies == ()
    assert parse_args([], environ={"CCL_APP_ID": "7"}).proxies == ("private",)     # its own proxy, always
    assert parse_args([], environ={"CCL_APP_ID": "7", "EXPANCE_TRUSTED_PROXIES": "10.0.0.1"}).proxies \
        == W.parse_proxies("10.0.0.1")


# ---------------------------------------------------------------- who may
def test_admin_commands_are_for_admins(provider):                  # noqa: F811
    async def t(server, port):
        a = await join(server, port, "BOSS", "id-admin")
        b = await join(server, port, "Ace", "id-ace")
        await drain(a)
        for verb, (_, admins) in C.COMMANDS.items():
            if admins:
                assert await say(b, f"/{verb} BOSS") == "No such command. Try /help."
        assert await say(b, "/nonsense") == "No such command. Try /help."
        assert server.player_count() == 2 and not server.blocks.listing()
        assert await say(b, "/id") == "Your account id: id-ace"
        assert await say(b, "/id BOSS") == "Only your own: /id"
        assert await say(a, "/id ace") == "Ace: id-ace"
        assert await say(a, "/id id-ace") == "Ace: id-ace"
        assert "/ban" in await say(a, "/help") and "/ban" not in await say(b, "/help")
        assert await say(a, "/help kick") == "/kick NAME [TIME]"
        assert "No such" in await say(b, "/help kick")
        assert await say(b, "/who") == "2/16 online: Ace, BOSS"
        # and nothing of it was chat
        assert json.loads(server.chat_json(0, history=True))["lines"] == []
    game(provider, t)


def test_every_command_exists_and_the_help_fits(provider):         # noqa: F811
    async def t(server, port):
        a = await join(server, port, "BOSS", "id-admin")
        for verb in C.COMMANDS:
            assert hasattr(server.commands, "do_" + verb.replace("-", "_"))
        text = await say(a, "/help")
        assert len(text) <= 240 and all(f"/{v}" in text for v in C.COMMANDS)   # 6 lines of 40
    game(provider, t)


def test_without_sign_in_nobody_is_an_admin():
    async def t(server, port):
        server.admins = frozenset({"ACE", "ace", "acct:ace"})
        a = await Client.connect(port)
        await a.play("ACE")
        assert "No such command" in await say(a, "/say hi")
        assert await say(a, "/id") == "This server has no accounts."
    run_open(t)


def test_the_servers_name_is_taken():
    async def t(server, port):
        c = await Client.connect(port)
        c.send(P.Hello(P.PROTO_MAJOR, P.PROTO_MINOR, "Server"))
        assert (await rejected(c)).reason == P.RejectReason.BAD_NAME
    run_open(t)


# ---------------------------------------------------------------- talk
def test_private_messages(provider, caplog):                       # noqa: F811
    caplog.set_level("INFO")

    async def t(server, port):
        a = await join(server, port, "Ace", "a")
        b = await join(server, port, "Ace 2", "b")
        c = await join(server, port, "Cid", "c")
        await drain(a); await drain(b)
        assert await say(a, "/msg ace 2 the Secret plan") == "To Ace 2: the Secret plan"
        m, _ = await b.until(lambda m: isinstance(m, P.Chat))
        assert (m.sender, m.text) == ("Ace", "[PM] the Secret plan")
        assert await say(c, "/who") == "3/16 online: Ace, Ace 2, Cid"      # and no more
        assert "Nobody" in await say(a, "/msg Zed hi")
        assert "Usage" in await say(a, "/msg Cid") and "Usage" in await say(a, "/msg")
        assert await say(a, "/msg Ace hi") == "That is you."
        assert json.loads(server.chat_json(0, history=True))["lines"] == []
        await say(a, "/msg Cid " + "x" * 55)
        m, _ = await c.until(lambda m: isinstance(m, P.Chat))
        assert m.text == "[PM] " + "x" * 55
        # /m shorthand
        assert await say(a, "/m Cid hello") == "To Cid: hello"
        # /r with no prior message
        assert await say(a, "/r hi") == "No message to reply to."
        # /reply after receiving a PM — Ace 2 sends to Ace, Ace replies with /r
        assert await say(b, "/msg Ace ping") == "To Ace: ping"
        _, _ = await a.until(lambda m: isinstance(m, P.Chat))   # consume the PM
        assert await say(a, "/r pong") == "To Ace 2: pong"
        assert await say(a, "/reply pong again") == "To Ace 2: pong again"
    game(provider, t)
    assert "private message Ace to Ace 2" in caplog.text and "Secret" not in caplog.text


def test_say_reaches_everyone_and_the_website(provider):           # noqa: F811
    async def t(server, port):
        a = await join(server, port, "BOSS", "id-admin")
        b = await join(server, port, "Ace", "a")
        await drain(a)
        assert await say(a, "/say Party at Mars") == "SERVER: Party at Mars"
        assert "SERVER: Party at Mars" in await say(b, "/id")
        line, = json.loads(server.chat_json(0))["lines"]
        assert (line["from"], line["text"]) == ("SERVER", "Party at Mars")
    game(provider, t)


def test_mute_covers_chat_and_messages(provider):                  # noqa: F811
    async def t(server, port):
        a = await join(server, port, "BOSS", "id-admin")
        b = await join(server, port, "Ace", "a")
        await drain(a)
        assert await say(a, "/mute Ace 10m") == "Ace muted for 10 minutes."
        assert "You are muted" in await say(b, "hello")
        assert await say(b, "/msg BOSS hello") == "You are muted."
        assert json.loads(server.chat_json(0))["lines"] == []
        assert "mute" in await say(a, "/bans")
        assert await say(a, "/pardon Ace") == "Ace is not banned."
        assert await say(a, "/unmute Ace") == "Ace: mute lifted."
        assert "Ace: hello" in await say(b, "hello")
    game(provider, t)


def test_web_chat_switch(provider):                                # noqa: F811
    async def t(server, port):
        a = await join(server, port, "BOSS", "id-admin")
        assert "off until" in await say(a, "/webchat off")
        assert server.post_web_chat("hi", "8.8.8.8") is None
        assert json.loads(server.chat_json(0))["enabled"] is False
        await say(a, "/webchat on")
        assert server.post_web_chat("hi", "8.8.8.8") == "hi"
    game(provider, t)


# ---------------------------------------------------------------- out
def test_kick_and_ban(provider, tmp_path):                         # noqa: F811
    async def t(server, port):
        a = await join(server, port, "BOSS", "id-admin")
        b = await join(server, port, "Ace", "id-ace")
        await drain(a)
        assert await say(a, "/kick ace") == "Ace kicked."
        assert (await rejected(b)).reason == P.RejectReason.REMOVED
        b = await join(server, port, "Ace", "id-ace")               # straight back
        assert "for 5 minutes" in await say(a, "/kick Ace 5")
        await rejected(b)
        assert "minutes left" in (await refused(server, port, "Ace", "id-ace")).text
        assert "kick lifted" in await say(a, "/pardon id-ace")      # offline, by id
        b = await join(server, port, "Ace", "id-ace")
        assert await say(a, "/ban Ace 7 days") == "TIME is like 30m, 2h or 7d."
        assert server.player_count() == 2                           # a typo bans nobody
        assert await say(a, "/ban Ace") == "Ace banned for good."
        await rejected(b)
        # not under another callsign either
        assert "banned" in (await refused(server, port, "Newname", "id-ace")).text
        assert "Ace" in (tmp_path / "bans.json").read_text()
        assert await say(a, "/ban BOSS") == "BOSS is an admin."
        assert "No pilot" in await say(a, "/ban Nobody")
        assert "Usage" in await say(a, "/ban")
        assert "not online" in await say(a, "/kick Ace")
    game(provider, t, data_dir=str(tmp_path))


def test_a_line_that_could_mean_two_pilots_is_refused(provider):   # noqa: F811
    async def t(server, port):
        a = await join(server, port, "BOSS", "id-admin")
        server.store.claim("acct:one", "Ace")
        server.store.claim("acct:two", "Ace 10")
        assert "more than one" in await say(a, "/ban Ace 10")
        assert await say(a, "/ban one 10") == "Ace banned for 10 minutes."
        assert "more than one" in await say(a, "/ban Ace 10 2h")
        assert server.blocks.refusal("acct:two") is None
        assert await say(a, "/ban acct:two") == "Ace 10 banned for good."
    game(provider, t)


def test_ip_ban(provider, monkeypatch):                            # noqa: F811
    async def t(server, port):
        a = await join(server, port, "BOSS", "id-admin")
        b = await join(server, port, "Ace", "a")
        c = await join(server, port, "Bee", "b")
        await drain(a); await drain(b)
        assert "local address" in await say(a, "/ip-ban Ace")
        server.last_ip[account_key("a")] = b.sess.ip = c.sess.ip = "8.8.8.8"
        a.sess.ip = "8.8.8.8"
        assert "An admin is on" in await say(a, "/ip-ban Ace")
        a.sess.ip = "9.9.9.9"
        assert await say(a, "/ip-ban Ace 2h") == "Address of Ace banned for 2 hours. Also there: Bee."
        await rejected(b)
        await rejected(c)
        assert server.post_web_chat("hi", "8.8.8.8") is None
        assert server.post_web_chat("hi", "8.8.4.4") == "hi"
        monkeypatch.setattr(C, "network", lambda ip: "8.8.8.8")     # from there again
        d = await Client.connect(port)
        d.send(P.Hello(P.PROTO_MAJOR, P.PROTO_MINOR, "Dee"))        # whoever it is
        r = await rejected(d)
        assert r.reason == P.RejectReason.REMOVED and "address" in r.text
        assert (await say(a, "/pardon Ace")).endswith("Ace: ip-ban lifted.")
        await join(server, port, "Ace", "a")
        server.store.claim("acct:z", "Zed")
        assert "address unknown" in await say(a, "/ip-ban Zed")
    game(provider, t)


# ---------------------------------------------------------------- grants
def test_grants_to_a_pilot_in_the_game(provider, tmp_path):        # noqa: F811
    async def t(server, port):
        a = await join(server, port, "BOSS", "id-admin")
        b = await join(server, port, "Ace", "a", launch=True)
        st, key = server.sim.players[b.sess.pid], account_key("a")
        ship = server.sim.ships[b.sess.pid]
        while not st.daily or st.credits_dirty:          # the day's pay is in, and saved
            await asyncio.sleep(0.01)
        had, steel = st.credits, ship.cargo.get(SH.ItemId.STEEL, 0)
        assert f"+1,000 cr, now {had + 1000:,}" in await say(a, "/grant Ace credits 1000")
        assert "From an admin: +1,000 cr" in await say(b, "/id")
        await say(a, "/grant Ace credits -1000")
        assert st.credits == had == server.store.credits(key)
        await say(a, "/grant Ace points diplomacy 2")
        assert server.store.points(key)["diplomacy"] == 2
        server.sim.hold_capacity = lambda s: 98 * 3 + SH.cargo_kg(s.cargo)
        assert "room for 3" in await say(a, "/grant Ace material steel 5")
        assert "+3 steel plates" in await say(a, "/grant Ace material steel 3")
        assert ship.cargo[SH.ItemId.STEEL] == steel + 3
        assert server.store.cargo(key)[SH.ItemId.STEEL] == steel + 3
        assert "unlocked" in await say(a, "/grant Ace tech solar pulse")
        assert SH.PartId.SOLAR_PULSE in server.sim.builds(b.sess.pid)
        assert "already" in await say(a, "/grant Ace tech 26")
        await b.until(lambda m: isinstance(m, P.Parts) and any(
            p.name == "Solar pulse" for p in m.parts))               # the shipyard has it
        for bad in ("", " credits", " credits x", " credits 0", " credits 1 2", " fish 3",
                    " points luck 1", " material gold 1", " tech 1", " points combat"):
            before = (tmp_path / "designs.json").read_text()
            assert await say(a, "/grant Ace" + bad)
            assert st.credits == had and (tmp_path / "designs.json").read_text() == before, bad
    game(provider, t, data_dir=str(tmp_path))


def test_grants_to_a_pilot_who_is_away(provider):                  # noqa: F811
    async def t(server, port):
        a = await join(server, port, "BOSS", "id-admin")
        server.store.claim("acct:a", "Ace")
        had = server.store.credits("acct:a")
        await say(a, "/grant Ace credits 500")
        await say(a, "/grant Ace points combat 1")
        await say(a, "/grant Ace tech 24")
        assert "must be flying" in await say(a, "/grant Ace material steel 1")
        b = await join(server, port, "Ace", "a")
        st = server.sim.players[b.sess.pid]
        assert st.credits == had + 500 and st.points["combat"] == 1 and 24 in st.unlocked
    game(provider, t)


# ---------------------------------------------------------------- restart
def test_restart_counts_down_and_can_be_cancelled(provider, monkeypatch):   # noqa: F811
    async def t(server, port):
        a = await join(server, port, "BOSS", "id-admin")
        await say(a, "/restart 5")
        assert "restart in 5 minutes" in a.said + await say(a, "/who")
        assert "coming already" in await say(a, "/restart")
        assert "cancelled" in await say(a, "/restart cancel")
        assert "No restart" in await say(a, "/restart cancel")
        assert "Usage" in await say(a, "/restart 500")
        assert not server.restart_asked.is_set()
        await say(a, "/restart 0")
        await asyncio.wait_for(server.restart_asked.wait(), 2)
    game(provider, t)

    class Told:
        said, asked = [], []

        def broadcast(self, m):
            self.said.append(m.text)
    slept = []

    async def nap(s):
        slept.append(s / 60)
    srv = Told()
    srv.restart_asked = type("E", (), {"set": lambda self: Told.asked.append(1)})()
    monkeypatch.setattr(C.asyncio, "sleep", nap)
    loop = asyncio.new_event_loop()
    loop.run_until_complete(C.Commands(srv)._restart(20))
    loop.close()
    assert slept == [10, 5, 4, 1] and len(Told.said) == 4 and Told.asked


def test_the_process_restarts_when_asked(tmp_path):
    once = tmp_path / "once"
    code = ("import asyncio, pathlib\n"
            "from expance_server.session import GameServer as G\n"
            f"once, start = pathlib.Path({str(once)!r}), G.start\n"
            "async def go(self, *a):\n"
            "    if not once.exists():\n"
            "        once.touch()\n"
            "        self.commands.do_restart(None, '0', '')\n"
            "    return await start(self, *a)\n"
            "G.start = go\n"
            "from expance_server.__main__ import main; main()")
    p = subprocess.Popen([sys.executable, "-c", code, "--host", "127.0.0.1", "--port", "0",
                          "--no-http", "--render-workers", "0", "--raster", "numpy",
                          "--battle-films", "off", "--nightly-at", "off"],
                         stderr=subprocess.PIPE, text=True)
    lines = []
    try:
        for line in p.stderr:
            lines.append(line)
            if sum("listening on" in x for x in lines) == 2:
                break
        assert p.poll() is None                                # the same process
        time.sleep(1.0)
        p.send_signal(signal.SIGTERM)
        assert p.wait(15) == 0
    finally:
        p.kill()
    assert "restart: done" in "".join(lines)


def test_an_asked_restart_makes_no_films(provider):                # noqa: F811
    class Films:
        def render_queue(self, window):
            raise AssertionError("no")

        def close(self):
            pass

    async def t(server, port):
        a = await join(server, port, "Ace", "a")
        server.films = Films()
        await N.work(server, 0, C.RESTART_TEXT)
        assert (await rejected(a)).text == C.RESTART_TEXT
    game(provider, t)


def test_an_admin_has_the_films_made_now(provider):               # noqa: F811
    go = threading.Event()

    class Films:
        nightly, n = True, 2

        def waiting(self):
            return self.n

        def render_now(self):
            go.wait(10)
            self.n = 0
            return 2, 0

        def close(self):
            pass

    async def t(server, port):
        a = await join(server, port, "BOSS", "id-admin")
        b = await join(server, port, "Bee", "b")
        assert "off on this server" in await say(a, "/vidgennow")
        server.films = Films()
        assert "No such" in await say(b, "/vidgennow")
        assert "Making 2 battle films now" in await say(a, "/vidgennow")
        assert "Already at it: 2" in await say(a, "/vidgennow")
        go.set()
        m, _ = await a.until(lambda m: isinstance(m, P.Msg))
        assert m.text == "Battle films: 2 made."
        assert "No battle films" in await say(a, "/vidgennow")
        server.films.nightly, server.films.n = False, 1
        assert "films at once" in await say(a, "/vidgennow")
    game(provider, t)


# ---------------------------------------------------------------- website
def test_whose_address_a_proxy_may_name():
    real = {"x-real-ip": "8.8.8.8"}
    private = W.parse_proxies("private")
    assert W.visitor("172.18.0.2", real, private) == "8.8.8.8"
    assert W.visitor("::ffff:172.18.0.2", real, private) == "8.8.8.8"
    assert W.visitor("9.9.9.9", real, private) == "9.9.9.9"          # only a claim
    assert W.visitor("172.18.0.2", real, ()) == "172.18.0.2"
    assert W.visitor("172.18.0.2", {}, private) == "172.18.0.2"
    assert W.visitor("172.18.0.2", {"x-real-ip": "x"}, private) == "172.18.0.2"
    nets = W.parse_proxies("10.0.0.0/8, 172.18.0.2")
    assert W.visitor("172.18.0.2", real, nets) == "8.8.8.8"
    assert W.visitor("172.18.0.3", real, nets) == "172.18.0.3"
