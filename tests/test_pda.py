"""The PDA (pda.py), the mail and the news behind it, and /invasion."""
import asyncio
import json
import urllib.parse
import xml.etree.ElementTree as ET

import pytest

from expance_server import chat as CH
from expance_server import endgame as EG
from expance_server import pda as PD
from expance_server import protocol as P
from expance_server import web as W
from expance_server.growth import World
from expance_server.mail import KEEP_PAIR, Mail
from expance_server.session import GameServer
from expance_server.store import account_key

from .test_commands import game, join, refused, say
from .test_login import provider                                  # noqa: F401 (fixture)
from .test_session import Client
from .test_session import run as run_open

FORM = "application/x-www-form-urlencoded"


class Browser:
    """One visitor of the website, with their cookie."""

    def __init__(self, server, ip="8.8.8.8"):
        self.site = W.Site(W.SiteInfo(), None, server.web_status, pda=server.pda)
        self.server, self.ip, self.cookie = server, ip, ""

    async def ask(self, method, path, form=None, **headers):
        path, _, query = path.partition("?")
        h = {"cookie": f"other=1; {self.cookie}"} if self.cookie else {}
        if method == "POST":
            h |= {"content-type": FORM, "x-expance-chat": "1"}
        h |= {k.replace("_", "-"): v for k, v in headers.items()}
        r = await self.site.handle(W.Request(method, path, query, h,
                                             urllib.parse.urlencode(form or {}).encode(), self.ip))
        self.last = r
        for k, v in r.extra:
            if k == "Set-Cookie":
                self.cookie = v.split(";")[0]
        return r

    async def post(self, path, **form):
        form = {k.rstrip("_"): v for k, v in form.items()}
        return json.loads((await self.ask("POST", path, form)).body)

    async def feed(self, **after):
        return json.loads((await self.ask("GET", "/pda/feed.json?" + urllib.parse.urlencode(after))).body)

    async def sign_in(self):
        j = await self.post("/pda/login")
        assert j["ok"], j
        for _ in range(400):
            got = await self.post("/pda/login/check", id=j["id"])
            if not got.get("waiting"):
                return got
            await asyncio.sleep(0.02)
        raise AssertionError("still waiting")


# ---------------------------------------------------------------- pieces
def test_sessions_are_kept_as_hashes_and_end(tmp_path):
    now, path = [1000.0], str(tmp_path / "s.json")
    s = PD.Sessions(path, clock=lambda: now[0])
    t = s.issue("acct:a")
    assert t not in (tmp_path / "s.json").read_text()
    s = PD.Sessions(path, clock=lambda: now[0])                   # a restart
    assert s.account(t) == "acct:a" and s.account("x") is None and s.account("") is None
    more = [s.issue("acct:a") for _ in range(PD.MAX_PER_ACCOUNT)]
    assert s.account(t) is None and all(s.account(x) for x in more)     # the oldest went
    s.end(more[0])
    assert s.account(more[0]) is None
    now[0] += PD.SESSION_DAYS * 86400
    assert s.account(more[1]) is None


def test_mail_is_kept_and_bounded(tmp_path):
    now, path = [1000.0], str(tmp_path / "m.json")
    m = Mail(path, clock=lambda: now[0])
    m.send("a", "b", "one")
    m.send("b", "a", "two", read=True)
    m.send("c", "d", "other")
    m = Mail(path, clock=lambda: now[0])
    assert [x["text"] for x in m.of("a")] == ["one", "two"] and len(m.of("c")) == 1
    assert [x["text"] for x in m.unread("b")] == ["one"] and not m.unread("a")
    m.mark("b", "a")
    assert not Mail(path, clock=lambda: now[0]).unread("b")
    for i in range(KEEP_PAIR + 5):
        m.send("a", "b", str(i))
    assert len(m.of("a")) == KEEP_PAIR and len(m.of("c")) == 1
    m.alert("a", "Fort: hull 75%", "Fort:")
    m.alert("a", "Fort: hull 50%", "Fort:")                       # one line for a siege
    assert [x["text"] for x in m.alerts_of("a")] == ["Fort: hull 50%"]
    now[0] += 31 * 86400
    assert m.of("a") == [] and Mail(path, clock=lambda: now[0]).items == []
    (tmp_path / "m.json").write_text("{oops")
    assert Mail(path).items == []


def test_chat_outlasts_a_restart(tmp_path):
    now, path = [1000.0], str(tmp_path / "chat.json")
    f = CH.ChatFeed(lambda: now[0], path)
    f.add("ACE", "hello")
    f.add("WEB", "hi", web=True)
    f.save()
    f = CH.ChatFeed(lambda: now[0], path)
    assert [(x["id"], x["text"]) for x in f.since()] == [(1, "hello"), (2, "hi")] and f.next_id == 3
    assert [x["id"] for x in f.since(1)] == [2]
    now[0] += CH.HISTORY_AGE
    assert len(f.since()) == 2 and json.loads(f.history_body())["lines"] == []
    now[0] += CH.LOG_AGE
    assert f.since() == []


# ---------------------------------------------------------------- signing in
def test_a_pilot_signs_in_and_talks_without_a_ship(provider, tmp_path):   # noqa: F811
    async def t(server, port):
        ace = await join(server, port, "Ace", "id-ace")
        server.store.claim(account_key("id-bee"), "Bee")
        provider.accounts, provider.plan = ["id-bee"], ["pending", "approve"]
        b = Browser(server)
        assert (await b.feed())["me"] is None
        got = await b.sign_in()
        assert got["me"] == "Bee"
        cookie = dict(b.last.extra)["Set-Cookie"]
        assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Path=/pda;" in cookie
        assert "Secure" not in cookie                             # (plain http here)
        j = await b.feed()
        assert j["me"] == "Bee" and j["pilots"] == ["Ace"] and j["online"] == 1
        # chat, as themselves, to the game and the log; and no ship for it
        assert (await b.post("/pda/chat", text="hello from my phone"))["ok"]
        m, _ = await ace.until(lambda m: isinstance(m, P.Chat))
        assert (m.sender, m.text, m.flags & P.CHAT_WEB) == ("Bee", "hello from my phone", 0)
        assert len(server.sim.players) == 1 and server.player_count() == 1
        line, = (await b.feed())["chat"]
        assert (line["from"], line["web"]) == ("Bee", False)
        assert (await b.feed(chat=line["id"]))["chat"] == []
        # and a long line reaches the calculator whole
        text = " ".join(["word"] * 25)
        assert (await b.post("/pda/chat", text=text))["ok"]
        got = [(await ace.until(lambda m: isinstance(m, P.Chat)))[0].text for _ in range(2)]
        assert " ".join(got) == text
        # signed out: only listening
        await b.post("/pda/logout")
        assert (await b.feed())["me"] is None
        assert "Sign in" in (await b.post("/pda/chat", text="hi"))["error"]
        saved = "".join(p.read_text() for p in tmp_path.glob("pda_sessions.json"))
        assert cookie.split("=")[1].split(";")[0] not in saved
    game(provider, t, data_dir=str(tmp_path))


def test_sign_in_that_fails(provider):                            # noqa: F811
    async def t(server, port):
        provider.accounts = ["id-new", "id-bad", "id-no"]
        b = Browser(server)
        assert "no pilot yet" in (await b.sign_in())["error"]
        server.store.claim(account_key("id-bad"), "Bad")
        server.blocks.add("ban", account_key("id-bad"), None, "Bad", "BOSS")
        assert "banned" in (await b.sign_in())["error"]
        provider.plan = ["deny"]
        assert "denied" in (await b.sign_in())["error"]
        assert not b.cookie and "over" in (await b.post("/pda/login/check", id="nonsense"))["error"]
        provider.down, server.oidc.device_endpoint = True, ""
        assert (await b.post("/pda/login"))["ok"] is False and not server.pda.logins
    game(provider, t)


def test_sign_ins_are_limited_by_address(provider):               # noqa: F811
    async def t(server, port):
        provider.plan = ["pending"]
        a, b = Browser(server), Browser(server, "9.9.9.9")
        for _ in range(PD.STARTS[0]):
            assert (await a.post("/pda/login"))["ok"]
        assert a.last.status == 200
        await a.post("/pda/login")
        assert a.last.status == 429
        assert (await b.post("/pda/login"))["ok"]
        await server.pda.stop()
    game(provider, t)


def test_other_sites_cannot_post(provider):                       # noqa: F811
    async def t(server, port):
        server.store.claim(account_key("id-bee"), "Bee")
        provider.accounts = ["id-bee"]
        b = Browser(server)
        await b.sign_in()
        assert (await b.ask("POST", "/pda/chat", {"text": "x"}, x_expance_chat="")).status == 403
        with pytest.raises(W.HttpError):
            await b.ask("POST", "/pda/chat", {"text": "x"}, content_type="text/plain")
        assert (await b.ask("GET", "/pda/chat")).status == 405
        with pytest.raises(W.HttpError):
            await b.ask("GET", "/pda/other")
        assert server.chat_feed.since() == []
        r = await b.ask("POST", "/pda/logout", x_forwarded_proto="https")
        assert "Secure" in dict(r.extra)["Set-Cookie"] and "Max-Age=0" in dict(r.extra)["Set-Cookie"]
    game(provider, t)


def test_commands_work_on_the_pda(provider, monkeypatch):           # noqa: F811
    async def t(server, port):
        ace = await join(server, port, "Ace", "id-ace")
        for sub, name in (("id-bee", "Bee"), ("id-admin", "Boss")):
            server.store.claim(account_key(sub), name)
        provider.accounts = ["id-bee", "id-admin"]
        b, boss = Browser(server), Browser(server, "9.9.9.9")
        assert "Sign in" in (await b.post("/pda/chat", text="/who"))["error"]
        await b.sign_in()
        await boss.sign_in()

        async def cmd(who, text):
            server.pda.buckets.clear()                             # (not the rate limit)
            j = await who.post("/pda/chat", text=text)
            assert j["ok"], j
            return j["reply"]
        # a pilot has a pilot's commands
        assert "Ace" in await cmd(b, "/who") and "id-bee" in await cmd(b, "/id")
        assert "/ban" not in await cmd(b, "/help") and "/ban" in await cmd(boss, "/help")
        for line in ("/kick Ace", "/grant Bee credits 5", "/say hi", "/restart"):
            assert "No such command" in await cmd(b, line)
        # /msg reaches the pilot, and nothing of all this the chat
        assert await cmd(b, "/msg Ace hi there") == "To Ace: hi there"
        m, _ = await ace.until(lambda m: isinstance(m, P.Chat))
        assert (m.sender, m.text) == ("Bee", "[PM] hi there")
        assert (await b.feed())["chat"] == []
        # an admin has all of them, with no ship in space
        had = server.store.credits(account_key("id-bee"))
        assert "+500 cr" in await cmd(boss, "/grant Bee credits 500")
        assert server.store.credits(account_key("id-bee")) == had + 500
        assert await cmd(boss, "/say welcome") == "Done."
        assert [x["text"] for x in (await b.feed())["chat"]] == ["welcome"]
        assert "muted" in await cmd(boss, "/mute Ace 10m") and server.blocks.get("mute", account_key("id-ace"))
        assert "is an admin" in await cmd(boss, "/ban Boss")
        # not their own address
        server.last_ip[account_key("id-bee")] = "9.9.9.9"
        assert "/ban works" in await cmd(boss, "/ip-ban Bee")
        assert "kicked" in await cmd(boss, "/kick Ace")
        await ace.until(lambda m: isinstance(m, P.Reject))
        # taken off the list: at once a pilot like any other
        monkeypatch.setattr(server, "admins", frozenset())
        assert "No such command" in await cmd(boss, "/bans")
        # and a command is never sent as a private message
        server.pda.buckets.clear()
        assert "Comms" in (await boss.post("/pda/msg", to="Bee", text="/ban Bee"))["error"]
        assert not server.mail.of(account_key("id-bee"))[1:]       # (only the one to Ace)
    game(provider, t)


def test_blocks_and_limits_hold_on_the_pda(provider):             # noqa: F811
    async def t(server, port):
        key = account_key("id-bee")
        server.store.claim(key, "Bee")
        provider.accounts = ["id-bee"]
        b = Browser(server)
        await b.sign_in()
        server.blocks.add("mute", key, 600, "Bee", "BOSS")
        assert "muted" in (await b.post("/pda/chat", text="hi"))["error"] and (await b.feed())["muted"]
        assert "muted" in (await b.post("/pda/msg", to="Bee", text="hi"))["error"]
        server.blocks.lift(key)
        assert "No such command" in (await b.post("/pda/chat", text="/ban Ace"))["reply"]
        sent = [(await b.post("/pda/chat", text=f"n{i}"))["ok"] for i in range(6)]
        assert True in sent and sent[-1] is False and b.last.status == 429
        server.blocks.add("ban", key, None, "Bee", "BOSS")
        assert (await b.feed())["me"] is None
        assert "Sign in" in (await b.post("/pda/chat", text="hi"))["error"]
    game(provider, t)


def test_without_sign_in_the_pda_only_listens():
    async def t(server, port):
        a = await Client.connect(port)
        await a.play("ACE")
        a.send(P.ChatSend("anyone there"))
        await a.until(lambda m: isinstance(m, P.Chat))
        b = Browser(server)
        j = await b.feed()
        assert j["signin"] is False and j["chat"][0]["text"] == "anyone there" and "mail" not in j
        await b.post("/pda/login")
        assert b.last.status == 409
    run_open(t)


# ---------------------------------------------------------------- private messages
def test_private_messages_both_ways(provider):                    # noqa: F811
    async def t(server, port):
        ace = await join(server, port, "Ace", "id-ace")
        server.store.claim(account_key("id-bee"), "Bee")
        server.store.claim(account_key("id-cid"), "Cid")
        provider.accounts = ["id-bee", "id-cid"]
        b, c = Browser(server), Browser(server)
        await b.sign_in()
        await c.sign_in()
        # game -> PDA
        assert await say(ace, "/msg bee meet me at Mars") == "To Bee (away: kept for them): meet me at Mars"
        j = await b.feed()
        assert [(x["with"], x["text"], x["mine"]) for x in j["mail"]] == [("Ace", "meet me at Mars", False)]
        assert j["unread"] == ["Ace"]
        await b.post("/pda/read", from_="ace")
        assert (await b.feed())["unread"] == []
        # PDA -> game
        assert (await b.post("/pda/msg", to="ACE", text="on my way"))["to"] == "Ace"
        m, _ = await ace.until(lambda m: isinstance(m, P.Chat))
        assert (m.sender, m.text) == ("Bee", "[PM] on my way")
        assert not server.mail.unread(account_key("id-ace"))
        # nobody else has any of it
        j = await c.feed()
        assert j["mail"] == [] and j["chat"] == [] and "Mars" not in json.dumps(j)
        assert (await Browser(server).feed()).get("mail") is None
        assert "No pilot" in (await b.post("/pda/msg", to="Zed", text="x"))["error"]
        assert "you" in (await b.post("/pda/msg", to="Bee", text="x"))["error"]
        # a new callsign changes nothing
        server.rename(account_key("id-bee"), "Bee", "Queen")
        assert (await b.feed())["me"] == "Queen" and len((await b.feed())["mail"]) == 2
    game(provider, t)


def test_messages_wait_for_the_launch(provider):                  # noqa: F811
    async def t(server, port):
        a, b = account_key("id-ace"), account_key("id-bee")
        server.store.claim(a, "Ace")
        server.store.claim(b, "Bee")
        for i in range(7):
            assert server.private(b, a, f"note {i}") is False
        c = await join(server, port, "Ace", "id-ace")
        server.deliver_mail(c.sess)
        await say(c, "/id")
        assert "Bee: [PM] note 2" in c.said and "Bee: [PM] note 6" in c.said and "note 1" not in c.said
        assert "2 older messages" in c.said
        assert len(server.mail.unread(a)) == 2
    game(provider, t)


def test_station_news_reach_the_pda(provider):                    # noqa: F811
    async def t(server, port):
        server.store.claim(account_key("id-bee"), "Bee")
        provider.accounts = ["id-bee"]
        server.stations.notify("BEE", "Fort is under attack!", "Fort")
        server.stations.notify("Nobody", "x")
        b = Browser(server)
        await b.sign_in()
        assert [x["text"] for x in (await b.feed())["alerts"]] == ["Fort is under attack!"]
        assert server.stations.take_notices("bee") == ["Fort is under attack!"]     # and at launch
    game(provider, t)


# ---------------------------------------------------------------- the news
def test_the_feed_and_the_rss(provider):                          # noqa: F811
    async def t(server, port):
        a = await join(server, port, "BOSS", "id-admin")
        await say(a, "/say Party <b>at</b> Mars & beyond")
        server.sim.announce(EG.FELL_TEXT, "invasion")
        b = Browser(server)
        j = await b.feed()
        assert [x["kind"] for x in j["news"]] == ["join", "server", "invasion"]
        assert (await b.feed(news=j["last"]["news"]))["news"] == []
        r = b.site.handle(W.Request("GET", "/news.xml", "", {}, b"", "8.8.8.8"))
        assert r.status == 200 and r.ctype.startswith("application/rss+xml")
        items = ET.fromstring(r.body).findall("channel/item")
        assert [i.findtext("description") for i in items] == [EG.FELL_TEXT, "Party <b>at</b> Mars & beyond", "BOSS has joined the server!"]
        assert items[0].findtext("title").startswith("Invasion: As the relic falls")
        assert len({i.findtext("guid") for i in items}) == 3 and items[0].findtext("pubDate").endswith("GMT")
    game(provider, t)


def test_a_grown_map_is_news(tmp_path):
    World(str(tmp_path / "world.json")).ask()
    s = GameServer(data_dir=str(tmp_path), world="alpha")
    assert "the 3 x 3 map is now available" in s.news.since()[0]["text"]
    assert len(GameServer(data_dir=str(tmp_path), world="alpha").news.since()) == 1


def test_the_page_and_its_files():
    s = W.Site(W.SiteInfo())
    for path, ctype in (("/pda", "text/html"), ("/pda.js", "text/javascript"), ("/pda-sw.js", "text/javascript"),
                        ("/pda.webmanifest", "application/manifest+json"), ("/assets/pda-512.png", "image/png")):
        r = s.handle(W.Request("GET", path, "", {}, b"", "1.2.3.4"))
        assert r.status == 200 and r.ctype.startswith(ctype), path
    page = s.files["/pda"][0].decode()
    assert "<style" not in page and " style=" not in page and " onclick" not in page
    man = json.loads(s.files["/pda.webmanifest"][0])
    assert man["scope"] == man["start_url"] == "/pda" and all(i["src"] in s.files for i in man["icons"])
    for f in json.loads(s.files["/pda-sw.js"][0].decode().split("SHELL = ")[1].split(";")[0].replace("'", '"')):
        assert f in s.files


def test_over_the_wire(provider):                                 # noqa: F811
    async def t(server, port):
        web = W.WebServer(W.Site(W.SiteInfo(), None, server.web_status, pda=server.pda))
        port = await web.start("127.0.0.1", 0)

        async def raw(text):
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(text.encode())
            got = await r.read()
            w.close()
            return got.decode()
        got = await raw("GET /pda/feed.json HTTP/1.1\r\n\r\n")
        assert got.startswith("HTTP/1.1 200 OK") and '"signin":true' in got and "no-store" in got
        assert "404" in (await raw("GET /pda/x HTTP/1.1\r\n\r\n")).split("\r\n")[0]
        got = await raw("POST /pda/chat HTTP/1.1\r\nX-Expance-Chat: 1\r\nContent-Type: "
                        f"{FORM}\r\nContent-Length: 6\r\n\r\ntext=x")
        assert got.startswith("HTTP/1.1 401 Unauthorized")
        await web.stop()
    game(provider, t)


# ---------------------------------------------------------------- /invasion
def test_invasion_command(provider, tmp_path):                    # noqa: F811
    async def t(server, port):
        a = await join(server, port, "BOSS", "id-admin")
        assert "No invasion" in await say(a, "/invasion")
        assert "ring 9 first" in await say(a, "/invasion start")
        assert "No countdown" in await say(a, "/invasion cancel")
        assert "Usage" in await say(a, "/invasion now")
    game(provider, t)

    w = World(str(tmp_path / "world.json"))
    while w.ask():
        w = World(str(tmp_path / "world.json"))

    async def t9(server, port):
        a = await join(server, port, "BOSS", "id-admin")
        await say(a, "/invasion start")
        await say(a, "/id")
        assert server.endgame.phase == EG.COUNTDOWN_ON
        assert "begins in 7 days" in await say(a, "/invasion")
        assert "on its way" in await say(a, "/invasion start")
        await say(a, "/invasion cancel")
        assert server.endgame.phase == EG.NONE
        await say(a, "/invasion open")
        assert server.endgame.phase == EG.OPEN and server.galaxy.rings == 10
        assert "former enemies" in await say(a, "/invasion")
        assert "open already" in await say(a, "/invasion open")
        assert server.pda.rss().count(b"<item>") >= 3
    game(provider, t9, data_dir=str(tmp_path), world="alpha")
    s = GameServer(data_dir=str(tmp_path), world="alpha")                        # and after a restart
    assert s.galaxy.rings == 10 and s.world_cfg.final == s.endgame.seed is not None
    assert len(s.endgame.bases()) == 5


def test_the_time_shifters_name_is_theirs(provider):              # noqa: F811
    async def t(server, port):
        c = await Client.connect(port)
        c.send(P.Hello(P.PROTO_MAJOR, P.PROTO_MINOR, "time-shifters"))
        r, _ = await c.until(lambda m: isinstance(m, P.Reject))
        assert r.reason == P.RejectReason.BAD_NAME
    run_open(t)
