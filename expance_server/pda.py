"""The pilot's PDA (/pda): the game's radio for a phone or a computer. A web app
(site/pda.html) that can be installed, and this API behind it.

Anyone may read the chat and the news (news.py), which are public anyway; the
news is an RSS feed too (/news.xml). A pilot who signs in, through the same
provider and device flow as a calculator (oidc.py), also has their private
messages and station alerts (mail.py), sees who is on, and writes under their
callsign. No ship is in space for it. An account gets its callsign in the game,
so it must have played once.

Signed in is a cookie: a random token, of which only the SHA-256 is kept
(pda_sessions.json). It is HttpOnly and SameSite=Strict, for /pda alone, and a
POST also needs the X-Expance-Chat header, which another site cannot send.

    GET  /pda/feed.json?chat=&news=&mail=&alerts=     what is newer than these ids
    POST /pda/login                 a sign-in begins: the code, and where to enter it
    POST /pda/login/check  id=      has the pilot entered it? If so, the cookie
    POST /pda/logout
    POST /pda/chat         text=    a line of chat, or a command ("/who"): its `reply` is theirs alone
    POST /pda/msg          to=, text=
    POST /pda/read         from=    the messages of that pilot are read
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import time
import urllib.parse
from email.utils import format_datetime
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING
from xml.sax.saxutils import escape

from . import chat as CH
from . import protocol as P
from .commands import Remote, network
from .mail import MAX_TEXT
from .oidc import LoginError, LoginPending
from .store import _write, account_key
from .web import CHAT_HEADER, HttpError, RateLimiter, Request, Response

if TYPE_CHECKING:                                   # pragma: no cover
    from .session import GameServer

log = logging.getLogger("expance.pda")

COOKIE = "expance_pda"
SESSION_DAYS = 30              # unused this long: sign in again
MAX_PER_ACCOUNT = 8
USED_WRITE_S = 3600.0
MAX_LOGINS = 16                # sign-ins under way
STARTS = (6, 600.0)            # begun from one address, in 10 minutes ...
STARTS_ALL = (60, 600.0)       # ... and from all of them
LOGIN_KEEP = 60.0              # s an ended sign-in is kept for its page to hear of it
MAX_BUCKETS = 4096
NO_PILOT = ("This account has no pilot yet. Play once on your calculator: that is where you "
            "choose your callsign.")
MAX_RSS = 100
RSS_TITLES = {"map": "The map", "boss": "Boss destroyed", "tech": "New blueprint", "invasion": "Invasion",
              "server": "Server notice", "join": "New pilot"}


class Sessions:
    """pda_sessions.json: {SHA-256 of the token: {"key", "created", "used"}}."""

    def __init__(self, path: str | None = None, clock=time.time) -> None:
        self.path = Path(path) if path else None
        self.clock = clock
        self.data: dict[str, dict] = {}
        if self.path and self.path.is_file():
            try:
                self.data = {str(h): {"key": str(r["key"]), "created": float(r["created"]),
                                      "used": float(r["used"])}
                             for h, r in json.loads(self.path.read_text()).items()}
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
                log.error("could not read %s: %s. PDAs sign in again", self.path, e)

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()

    def _alive(self, r: dict) -> bool:
        return self.clock() - r["used"] < SESSION_DAYS * 86400

    def issue(self, key: str) -> str:
        token, now = secrets.token_urlsafe(32), self.clock()
        mine = sorted((h for h, r in self.data.items() if r["key"] == key),
                      key=lambda h: self.data[h]["used"])
        for h in mine[:max(0, len(mine) - MAX_PER_ACCOUNT + 1)]:
            del self.data[h]
        self.data[self._hash(token)] = {"key": key, "created": now, "used": now}
        self._save()
        return token

    def account(self, token: str) -> str | None:
        r = self.data.get(self._hash(token)) if token else None
        if r is None or not self._alive(r):
            return None
        if self.clock() - r["used"] >= USED_WRITE_S:
            r["used"] = self.clock()
            self._save()
        return r["key"]

    def end(self, token: str) -> None:
        if self.data.pop(self._hash(token), None) is not None:
            self._save()

    def _save(self) -> None:
        self.data = {h: r for h, r in self.data.items() if self._alive(r)}
        if self.path:
            _write(self.path, json.dumps(self.data, indent=1), ".pda-")


class SignIn:
    """One sign-in under way. Its id is known to the page that began it alone."""

    def __init__(self, ip: str, ends: float) -> None:
        self.id = secrets.token_urlsafe(24)
        self.ip, self.ends = ip, ends
        self.key: str | None = None
        self.error = ""
        self.task: asyncio.Task | None = None


def answer(status: int, extra=(), **body) -> Response:
    return Response(status, json.dumps(body, separators=(",", ":")).encode(), "application/json", tuple(extra))


def no(status: int, why: str, extra=()) -> Response:
    return answer(status, extra, ok=False, error=why)


class Pda:
    def __init__(self, server: GameServer, data_dir: str | None = None, clock=time.monotonic) -> None:
        self.server, self.clock = server, clock
        self.sessions = Sessions(f"{data_dir}/pda_sessions.json" if data_dir else None)
        self.logins: dict[str, SignIn] = {}
        self.starts, self.starts_all = RateLimiter(*STARTS, clock), RateLimiter(*STARTS_ALL, clock)
        self.buckets: dict[str, CH.Bucket] = {}

    # ---- requests
    async def handle(self, req: Request) -> Response:
        path = req.path.rstrip("/")
        if path == "/pda/feed.json":
            if req.method == "POST":
                return Response(405, b"", "text/plain", (("Allow", "GET, HEAD"),))
            return self.feed(req)
        do = {"/pda/login": self.login, "/pda/login/check": self.check, "/pda/logout": self.logout,
              "/pda/chat": self.chat, "/pda/msg": self.msg, "/pda/read": self.read}.get(path)
        if do is None:
            raise HttpError(404)
        if req.method != "POST":
            return Response(405, b"", "text/plain", (("Allow", "POST"),))
        if req.headers.get(CHAT_HEADER) != "1":
            return no(403, "Use the PDA page for this.")
        if req.headers.get("content-type", "").split(";")[0].strip().lower() \
                != "application/x-www-form-urlencoded":
            raise HttpError(415)
        try:
            form = urllib.parse.parse_qs(req.body.decode("utf-8"), max_num_fields=4)
        except (UnicodeDecodeError, ValueError):
            raise HttpError(400, "bad form") from None
        return await do(req, {k: v[0] for k, v in form.items()})

    @staticmethod
    def _token(req: Request) -> str:
        for part in req.headers.get("cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                return v
        return ""

    def _cookie(self, req: Request, token: str) -> tuple[str, str]:
        secure = (self.server.site_url.startswith("https:")
                  or req.headers.get("x-forwarded-proto", "").lower() == "https")
        return ("Set-Cookie", f"{COOKIE}={token}; Path=/pda; HttpOnly; SameSite=Strict; "
                              f"Max-Age={SESSION_DAYS * 86400 if token else 0}{'; Secure' if secure else ''}")

    def account(self, req: Request) -> str | None:
        """The pilot who asks (their record's key), if they are signed in, have
        a callsign and may be here."""
        if self.server.oidc is None:
            return None
        key = self.sessions.account(self._token(req))
        if key is None or self.server.store.callsign(key) is None:
            return None
        blocks = self.server.blocks
        return None if blocks.refusal(key) or blocks.ip_refusal(req.ip) else key

    # ---- signing in
    async def login(self, req: Request, form: dict) -> Response:
        srv, now = self.server, self.clock()
        if srv.oidc is None:
            return no(409, "This server has no sign-in, so the PDA only listens here.")
        banned = srv.blocks.ip_refusal(req.ip)
        if banned:
            return no(403, banned)
        for i in [i for i, s in self.logins.items() if now > s.ends]:
            if (t := self.logins.pop(i).task) is not None:
                t.cancel()
        net = network(req.ip)            # (None: a proxy's address, perhaps everybody's)
        if net is not None and not self.starts.allow(net) or not self.starts_all.allow("*") \
                or len(self.logins) >= MAX_LOGINS:
            return no(429, "Too many sign-ins. Try again in a few minutes.")
        s = SignIn(req.ip, now + LOGIN_KEEP)
        self.logins[s.id] = s
        try:
            dc = await asyncio.to_thread(srv.oidc.start)
            urls = [u for u in (dc.verification_uri_complete, dc.verification_uri) if _web(u)]
            if not urls:
                raise LoginError("The login service sent an address a browser can't open.")
        except LoginError as e:
            self.logins.pop(s.id, None)
            return no(502, str(e))
        s.ends = self.clock() + dc.expires_in + LOGIN_KEEP
        s.task = asyncio.create_task(self._wait(s, dc))
        return answer(200, ok=True, id=s.id, code=dc.user_code, url=urls[0], expires=dc.expires_in)

    async def _wait(self, s: SignIn, dc) -> None:
        interval, until = dc.interval, self.clock() + dc.expires_in
        try:
            while self.clock() < until:
                await asyncio.sleep(interval)
                try:
                    who = await asyncio.to_thread(self.server.oidc.poll, dc.device_code)
                except LoginPending as p:
                    interval += 5 if p.slow_down else 0
                    continue
                key = account_key(who.subject)
                s.error = self.server.blocks.refusal(key) or \
                    ("" if self.server.store.callsign(key) else NO_PILOT)
                if not s.error:
                    s.key = key
                break
            else:
                s.error = "The sign-in code expired."
        except LoginError as e:
            s.error = str(e)
        except Exception:
            log.exception("PDA sign-in failed")
            s.error = "Sign-in failed. Try again later."
        s.ends = self.clock() + LOGIN_KEEP

    async def check(self, req: Request, form: dict) -> Response:
        s = self.logins.get(form.get("id", ""))
        if s is None or self.clock() > s.ends:
            return no(410, "That sign-in is over. Start again.")
        if s.key is None and not s.error:
            return answer(200, ok=True, waiting=True)
        del self.logins[s.id]
        if s.error:
            return no(403, s.error)
        name = self.server.store.callsign(s.key)
        log.info("%s signed in on a PDA (%s)", name, req.ip)
        return answer(200, (self._cookie(req, self.sessions.issue(s.key)),), ok=True, me=name)

    async def logout(self, req: Request, form: dict) -> Response:
        self.sessions.end(self._token(req))
        return answer(200, (self._cookie(req, ""),), ok=True)

    # ---- reading
    def feed(self, req: Request) -> Response:
        srv = self.server
        q = urllib.parse.parse_qs(req.query)

        def after(name: str) -> int:
            v = q.get(name, ["0"])[0]
            return int(v) if v.isascii() and v.isdigit() and len(v) < 12 else 0
        key = self.account(req)
        body = {"signin": srv.oidc is not None, "me": srv.store.callsign(key) if key else None,
                "now": round(time.time()), "online": srv.player_count(), "seats": srv.max_players,
                "endgame": srv.sim.endgame.info(), "closed": srv.closed_text,
                "chat": srv.chat_feed.since(after("chat")), "news": srv.news.since(after("news")),
                "last": {"chat": srv.chat_feed.next_id - 1, "news": srv.news.next_id - 1}}
        if key:
            name = srv.store.callsign
            body |= {"pilots": sorted((s.name for s in srv.playing()), key=str.lower),
                     "mail": [{"id": x["id"], "t": x["t"], "text": x["text"], "mine": x["a"] == key,
                               "with": name(x["b"] if x["a"] == key else x["a"]) or "(gone)"}
                              for x in srv.mail.of(key, after("mail"))],
                     "unread": sorted({name(x["a"]) or "(gone)" for x in srv.mail.unread(key)}),
                     "alerts": [{"id": x["id"], "t": x["t"], "text": x["text"]}
                                for x in srv.mail.alerts_of(key, after("alerts"))],
                     "muted": srv.blocks.get("mute", key) is not None}
            body["last"]["mail"] = body["last"]["alerts"] = srv.mail.next_id - 1
        return Response(200, json.dumps(body, separators=(",", ":")).encode(), "application/json")

    # ---- writing
    def _may_write(self, req: Request, form: dict) -> tuple[str, str] | Response:
        """(who, their cleaned text), or why not."""
        key = self.account(req)
        if key is None:
            return no(401, "Sign in first.")
        if self.server.closed_text:
            return no(503, self.server.closed_text)
        if self.server.blocks.get("mute", key):
            return no(403, "You are muted.")
        text = CH.clean(form.get("text", ""), MAX_TEXT)
        if not text:
            return no(400, "Plain letters, digits and punctuation only.")
        if key not in self.buckets and len(self.buckets) >= MAX_BUCKETS:
            self.buckets.clear()
        if not self.buckets.setdefault(key, CH.Bucket(CH.PILOT_BURST, CH.PILOT_RATE)).take():
            return no(429, "One line every 2 seconds, please.")
        return key, text

    async def chat(self, req: Request, form: dict) -> Response:
        got = self._may_write(req, form)
        if isinstance(got, Response):
            return got
        key, text = got
        if text.startswith("/"):
            who = Remote(key, self.server.store.callsign(key), req.ip)
            self.server.commands.run(who, text)
            return answer(200, ok=True, reply="\n".join(who.said) or "Done.")
        srv, name = self.server, self.server.store.callsign(key)
        log.info("chat %s (PDA): %s", name, text)
        there = next((s for s in srv.playing() if s.key == key), None)
        srv.chat(name, text, origin=there.pid if there else None)
        return answer(200, ok=True)

    async def msg(self, req: Request, form: dict) -> Response:
        got = self._may_write(req, form)
        if isinstance(got, Response):
            return got
        key, text = got
        if text.startswith("/"):                 # (a mistyped /ban is not for the other pilot to read)
            return no(400, "Commands go in Comms.")
        to = self.server.store.callsign_owner(form.get("to", "").strip())
        if to is None:
            return no(404, "No pilot has that callsign.")
        if to == key:
            return no(400, "That is you.")
        self.server.private(key, to, text)
        return answer(200, ok=True, to=self.server.store.callsign(to))

    async def read(self, req: Request, form: dict) -> Response:
        key = self.account(req)
        if key is None:
            return no(401, "Sign in first.")
        who = self.server.store.callsign_owner(form.get("from", "").strip())
        if who is not None:
            self.server.mail.mark(key, who)
        return answer(200, ok=True)

    async def stop(self) -> None:
        for s in self.logins.values():
            if s.task is not None:
                s.task.cancel()

    # ---- RSS
    def rss(self) -> bytes:
        """/news.xml: the news, newest first."""
        base = self.server.site_url.rstrip("/")
        out = ['<?xml version="1.0" encoding="UTF-8"?>',
               '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom"><channel>',
               "<title>ExpanCE: Command</title>", f"<link>{escape(base or 'https://localhost')}/pda</link>",
               "<description>What happens in the world of ExpanCE.</description><language>en</language><ttl>10</ttl>"]
        if base:
            out.append(f'<atom:link href="{escape(base, {chr(34): "&quot;"})}/news.xml" rel="self" '
                       'type="application/rss+xml"/>')
        for x in reversed(self.server.news.since()[-MAX_RSS:]):
            when = format_datetime(datetime.fromtimestamp(x["t"], timezone.utc), usegmt=True)
            out.append(f"<item><title>{escape(RSS_TITLES.get(x['kind'], 'News'))}: {escape(_short(x['text']))}</title>"
                       f"<description>{escape(x['text'])}</description>"
                       f"<category>{escape(x['kind'])}</category><pubDate>{when}</pubDate>"
                       f'<guid isPermaLink="false">expance-{x["id"]}-{int(x["t"])}</guid></item>')
        out.append("</channel></rss>")
        return "\n".join(out).encode("utf-8")


def _short(text: str, most: int = 80) -> str:
    return text if len(text) <= most else text[:most].rsplit(" ", 1)[0].rstrip(" ,.;:") + "..."


def _web(url: str) -> bool:
    """A link we may show: https (http to this machine, for tests)."""
    try:
        u = urllib.parse.urlsplit(url)
        return u.scheme == "https" or u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost")
    except ValueError:
        return False


__all__ = ["Pda", "Sessions"]
