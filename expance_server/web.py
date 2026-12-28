"""The server's public website: the home page, the live world map
(``/map``, fed by ``/map.json``, see webmap.py), the user's guide (``/help``),
the legal page (terms, privacy, and the User-Generated Content and
Intellectual Property policy) and a form for copyright notices,
counter-notices and questions.

The pages, styles and scripts are files in ``site/``, read once at start-up
and served from a fixed table (no path from a request ever reaches the file
system). ``{{name}}`` in a page is replaced with an escaped operator setting,
and ``{{table:name}}`` with a stat table built from the game data
(helptables.py), so the guide always matches the server.

A deliberately small HTTP/1.1 server on asyncio streams (stdlib only, no new
dependencies). It is exposed to the internet, so it is strict:

* GET/HEAD for pages, POST only to /contact, /chat and /pda/...; one request per connection
  (``Connection: close``), no keep-alive, no chunked bodies.
* Request line + headers at most MAX_HEAD bytes; a POST needs a
  Content-Length of at most MAX_BODY; the whole request must arrive within
  REQUEST_TIMEOUT; at most MAX_CONNECTIONS at once.
* Everything from the request that is echoed back is HTML-escaped; pages set
  a strict Content-Security-Policy (scripts, styles and fetches from this
  site only, no inline code). The one cookie is the PDA's (pda.py), for /pda
  alone.
* Form posts are rate limited per IP, and the notices file is capped.
* Chat posts (the World Map page's chat box, see chat.py) need the
  X-Expance-Chat header, which a page on another site cannot send without
  a CORS preflight this server never answers; webchat.py limits them.

Submissions are appended to ``{data_dir}/notices.jsonl`` for the operator to
review (and act on with ``python -m expance_server.policy``).
"""
from __future__ import annotations

import asyncio
import html
import inspect
import ipaddress
import json
import logging
import secrets
import time
import urllib.parse
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from . import __version__
from . import protocol as P
from .helptables import TABLES

log = logging.getLogger("expance.web")

MAX_HEAD = 8 * 1024
MAX_BODY = 16 * 1024
MAX_HEADERS = 50
REQUEST_TIMEOUT = 10.0
MAX_CONNECTIONS = 64
POSTS_PER_WINDOW = 5          # form submissions per IP ...
POST_WINDOW = 3600.0          # ... per hour
MAX_TRACKED_IPS = 4096
MAX_NOTICES_BYTES = 8 * 1024 * 1024
MAX_FIELD = 4000
MAX_SHORT = 200
CHAT_HEADER = "x-expance-chat"
CHAT_COOKIE = "wch"           # browser cookie name for web chat identity

MEDIA = "https://cagscalclabs.net"   # gameplay recordings shown on the home page
GALLERY_URL = MEDIA + "/projects/content/expance/demo/imgs.json"   # the home page's gallery
GALLERY_START, GALLERY_END = "<!--gallery:", "<!--/gallery-->"
SECURITY_HEADERS = (
    ("Content-Security-Policy",
     "default-src 'none'; script-src 'self'; style-src 'self'; "
     f"img-src 'self' {MEDIA}; media-src 'self'; connect-src 'self'; form-action 'self'; "
     "manifest-src 'self'; worker-src 'self'; "
     "base-uri 'none'; frame-ancestors 'none'"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
)
SITE_DIR = Path(__file__).resolve().parent / "site"
DEFAULT_CONTACT = "info@cagscalclabs.net"
STATIC_CACHE = "public, max-age=3600"
PAGES_TYPE = "text/html; charset=utf-8"
TYPES = {".html": PAGES_TYPE, ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".webp": "image/webp", ".png": "image/png",
         ".webmanifest": "application/manifest+json"}
# URL -> file in SITE_DIR
PAGES = {"/": "index.html", "/map": "map.html", "/help": "help.html", "/legal": "legal.html",
         "/pda": "pda.html"}
FILES = {"/index.css": "index.css", "/map.css": "map.css", "/doc.css": "doc.css",
         "/site.js": "site.js", "/map.js": "map.js", "/films.js": "films.js",
         "/keypad.js": "keypad.js",
         "/assets/sky-wide.webp": "assets/sky-wide.webp",
         "/assets/sky-tall.webp": "assets/sky-tall.webp",
         "/pda.css": "pda.css", "/pda.js": "pda.js", "/pda-sw.js": "pda-sw.js",
         "/pda.webmanifest": "pda.webmanifest", "/assets/pda-180.png": "assets/pda-180.png",
         "/assets/pda-192.png": "assets/pda-192.png", "/assets/pda-512.png": "assets/pda-512.png"}
# the guide's pictures: screens of the calculator
FILES |= {f"/assets/help/{p.name}": f"assets/help/{p.name}" for p in sorted((SITE_DIR / "assets/help").glob("*.png"))}
# old addresses -> where that content lives now
MOVED = {"/assets": "/legal#content", "/dmca": "/legal#content", "/policy": "/legal#content",
         "/privacy": "/legal#privacy", "/terms": "/legal#terms"}
REASONS = {200: "OK", 206: "Partial Content", 301: "Moved Permanently", 303: "See Other", 400: "Bad Request", 404: "Not Found",
           405: "Method Not Allowed", 408: "Request Timeout", 411: "Length Required",
           410: "Gone", 401: "Unauthorized", 403: "Forbidden", 409: "Conflict", 502: "Bad Gateway",
           413: "Content Too Large", 415: "Unsupported Media Type",
           416: "Range Not Satisfiable",
           429: "Too Many Requests", 500: "Internal Server Error", 431: "Request Header Fields Too Large",
           501: "Not Implemented", 503: "Service Unavailable", 505: "HTTP Version Not Supported"}


MAX_FILMS_LISTED = 60
FILM_CACHE = "public, max-age=86400, immutable"   # a film never changes under its id
FILE_CHUNK = 64 * 1024


def parse_range(value: str, size: int) -> tuple[int, int] | tuple[()] | None:
    """A single `bytes=` range -> (first, last) byte; () if it can't be
    satisfied; None for no range (or one we don't do: the whole file)."""
    value = value.strip()
    if not value.startswith("bytes=") or "," in value or size <= 0:
        return None
    a, sep, b = value[6:].strip().partition("-")
    if not sep or (a and not a.isdigit()) or (b and not b.isdigit()) or len(a) > 15 or len(b) > 15:
        return None
    if not a:                                  # the last b bytes
        if not b or int(b) == 0:
            return ()
        return max(0, size - int(b)), size - 1
    first = int(a)
    last = min(int(b), size - 1) if b else size - 1
    if first >= size or last < first:
        return ()
    return first, last


def esc(s: object) -> str:
    return html.escape(str(s), quote=True)


@dataclass
class SiteInfo:
    """Operator-supplied details shown on the site (all optional)."""
    operator: str = ""            # who runs this server
    contact_email: str = ""       # general contact, shown as text
    dmca_agent: str = ""          # designated agent: name / address / phone / email
    game_port: int = P.DEFAULT_PORT
    game_host: str = ""           # public host name players connect to


class HttpError(Exception):
    def __init__(self, status: int, detail: str = "") -> None:
        super().__init__(detail or REASONS.get(status, ""))
        self.status = status


@dataclass
class Request:
    method: str
    path: str
    query: str
    headers: dict[str, str]
    body: bytes
    ip: str
    named: bool = False           # a trusted proxy said `ip` (it isn't the proxy's own)


@dataclass
class Response:
    status: int
    body: bytes = b""
    ctype: str = "text/html; charset=utf-8"
    extra: tuple[tuple[str, str], ...] = ()
    cache: str = "no-store"
    # a file sent in chunks instead of `body` (battle films): bytes
    # [start, start + length) of it
    file: Path | None = None
    start: int = 0
    length: int = 0

    def encode(self, head_only: bool = False) -> bytes:
        size = self.length if self.file is not None else len(self.body)
        lines = [f"HTTP/1.1 {self.status} {REASONS.get(self.status, 'OK')}",
                 f"Content-Type: {self.ctype}",
                 f"Content-Length: {size}",
                 "Connection: close",
                 f"Server: expance/{__version__}",
                 f"Cache-Control: {self.cache}"]
        lines += [f"{k}: {v}" for k, v in SECURITY_HEADERS + self.extra]
        out = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
        return out if head_only else out + self.body


# --------------------------------------------------------------------- forms
FORM_KINDS = {
    "takedown": "Copyright notice (takedown), 17 U.S.C. §512(c)(3)",
    "counter": "Counter-notice, 17 U.S.C. §512(g)(3)",
    "other": "Other question about assets or this policy",
}
# field -> (label, max length, required for kinds, multi-line)
FIELDS = {
    "name": ("Your full legal name", MAX_SHORT, ("takedown", "counter", "other"), False),
    "organization": ("Organization / rights holder you act for (if any)", MAX_SHORT, (), False),
    "email": ("Email", MAX_SHORT, ("takedown", "counter", "other"), False),
    "phone": ("Phone", MAX_SHORT, ("takedown", "counter"), False),
    "address": ("Postal address", 600, ("takedown", "counter"), True),
    "work": ("The copyrighted work you say is infringed (title, owner, registration or "
             "a link to it)", MAX_FIELD, ("takedown",), True),
    "callsign": ("Callsign (in-game name) of the player whose custom asset it is, or your "
                 "own callsign for a counter-notice", MAX_SHORT, ("takedown", "counter"), False),
    "material": ("Describe the asset and where/when you saw it (date, time and time zone, "
                 "server address), enough for us to identify it", MAX_FIELD,
                 ("takedown", "counter"), True),
    "message": ("Anything else", MAX_FIELD, ("other",), True),
    "signature": ("Electronic signature: type your full legal name", MAX_SHORT,
                  ("takedown", "counter"), False),
}
STATEMENTS = {
    "good_faith": ("takedown", "I have a good faith belief that use of the material in the "
                   "manner complained of is not authorized by the copyright owner, its agent, "
                   "or the law."),
    "accurate": ("takedown", "The information in this notice is accurate, and under penalty "
                 "of perjury, I am the owner, or authorized to act on behalf of the owner, of "
                 "an exclusive right that is allegedly infringed."),
    "mistake": ("counter", "Under penalty of perjury, I have a good faith belief that the "
                "material was removed or disabled as a result of mistake or misidentification "
                "of the material to be removed or disabled."),
    "jurisdiction": ("counter", "I consent to the jurisdiction of the Federal District Court "
                     "for the judicial district in which my address is located (or, if outside "
                     "the United States, any judicial district in which the service provider "
                     "may be found), and I will accept service of process from the person who "
                     "provided the original notice or an agent of that person."),
}


def clean(value: str, limit: int, multiline: bool) -> str:
    """Trim, cap and strip control characters (keeping newlines if asked)."""
    keep = "\n" if multiline else ""
    value = value.replace("\r\n", "\n")
    out = "".join(ch for ch in value if ch.isprintable() or ch in keep)
    return out.strip()[:limit]


def validate_form(form: dict[str, str]) -> tuple[dict | None, list[str]]:
    """Returns (record, problems)."""
    kind = form.get("kind", "")
    if kind not in FORM_KINDS:
        return None, ["Choose what kind of message this is."]
    problems = []
    rec: dict = {"kind": kind}
    for key, (label, limit, required, multi) in FIELDS.items():
        v = clean(form.get(key, ""), limit, multi)
        if kind in required and not v:
            problems.append(f"Required: {label}.")
        if v:
            rec[key] = v
    email = rec.get("email", "")
    if email and ("@" not in email or " " in email or len(email) < 3):
        problems.append("Enter a valid email address.")
    for key, (k, text) in STATEMENTS.items():
        if k == kind:
            if form.get(key) != "yes":
                problems.append(f"Required statement: “{text}”")
            else:
                rec[key] = text
    if kind in ("takedown", "counter") and rec.get("signature") and rec.get("name") \
            and rec["signature"].casefold() != rec["name"].casefold():
        problems.append("The signature must match your full legal name.")
    return (rec if not problems else None), problems


class RateLimiter:
    def __init__(self, count: int, window: float, clock: Callable[[], float] = time.monotonic):
        self.count, self.window, self.clock = count, window, clock
        self.hits: dict[str, deque[float]] = {}

    def allow(self, key: str) -> bool:
        now = self.clock()
        q = self.hits.get(key)
        if q is None:
            if len(self.hits) >= MAX_TRACKED_IPS:      # forget the stalest entries
                for k in sorted(self.hits, key=lambda k: self.hits[k][-1])[:MAX_TRACKED_IPS // 4]:
                    del self.hits[k]
            q = self.hits[key] = deque()
        while q and now - q[0] > self.window:
            q.popleft()
        if len(q) >= self.count:
            return False
        q.append(now)
        return True


# --------------------------------------------------------------------- pages
def load_site(info: SiteInfo, root: Path = SITE_DIR) -> dict[str, tuple[bytes, str]]:
    """URL -> (body, content type) for every page and file, with the operator's
    settings filled in."""
    contact = info.contact_email or DEFAULT_CONTACT
    values = {"contact": esc(contact),
              "agent": esc(info.dmca_agent or contact).replace("|", "<br>"),
              "game_host": esc(info.game_host or "the server's address"),
              "game_port": str(int(info.game_port))}
    out = {}
    for url, name in (PAGES | FILES).items():
        path = root / name
        ctype = TYPES[path.suffix]
        if ctype.startswith("text/html"):
            text = path.read_text("utf-8")
            for k, v in values.items():
                text = text.replace("{{" + k + "}}", v)
            for k, table in TABLES.items():            # the guide's stat tables
                if "{{table:" + k + "}}" in text:
                    text = text.replace("{{table:" + k + "}}", table())
            out[url] = (text.encode("utf-8"), ctype)
        else:
            out[url] = (path.read_bytes(), ctype)
    return out


NAV = (("/map", "World Map"), ("/pda", "PDA"), ("/help", "Help"), ("/legal", "Legal"))


def _chat_token(req: Request) -> str:
    """The web chat identity token from the request cookie, or ''."""
    for part in req.headers.get("cookie", "").split(";"):
        k, _, v = part.strip().partition("=")
        if k.strip() == CHAT_COOKIE:
            return v.strip()
    return ""


def _chat_cookie(req: Request, token: str) -> tuple[str, str]:
    """Set-Cookie header for the web chat token (empty token = expire)."""
    secure = req.headers.get("x-forwarded-proto", "").lower() == "https"
    age = 365 * 86400 if token else 0
    return ("Set-Cookie",
            f"{CHAT_COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; "
            f"Max-Age={age}{'; Secure' if secure else ''}")


class Site:
    """Routing and page rendering (no sockets: easy to test)."""

    def __init__(self, info: SiteInfo, data_dir: str | None = None,
                 status: Callable[[], dict] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 world_map: Callable[[], bytes] | None = None,
                 films=None,
                 chat_post: Callable[[str, str, str], tuple[int, dict, str | None]] | None = None,
                 chat_name: Callable[[str], str] | None = None,
                 chat_feed: Callable[[int], bytes] | None = None,
                 gallery: Callable[[], list[tuple[str, str]]] | None = None, pda=None) -> None:
        self.info = info
        self.films = films            # battles.FilmLibrary, or None
        self.notices_path = Path(data_dir) / "notices.jsonl" if data_dir else None
        self.status = status or (lambda: {})
        self.world_map = world_map
        self.limiter = RateLimiter(POSTS_PER_WINDOW, POST_WINDOW, clock)
        self.chat_post, self.chat_feed, self.chat_name = chat_post, chat_feed, chat_name
        self.pda = pda                # pda.Pda: the pilots' web app, and the RSS feed
        self.gallery = gallery        # -> [(image URL, title)] from imgs.json (gallery.py)
        self._home: tuple[list, bytes] | None = None     # the last home page built from it
        self.memory_notices: list[dict] = []          # without a data dir (tests, dev)
        self.files = load_site(info)

    # ---- routing
    def handle(self, req: Request) -> Response | Awaitable[Response]:
        path = req.path.rstrip("/") or "/"
        if self.pda is not None and path.startswith("/pda/"):
            return self.pda.handle(req)
        if req.method == "POST" and path not in ("/contact", "/chat"):
            return Response(405, b"", "text/plain", (("Allow", "GET, HEAD"),))
        if path in MOVED:
            return Response(301, b"", "text/plain", (("Location", MOVED[path]),))
        if path in self.files:
            body, ctype = self.files[path] if path != "/" else (self.home(), PAGES_TYPE)
            return Response(200, body, ctype,
                            cache="no-cache" if path in PAGES or path == "/pda-sw.js" else STATIC_CACHE)
        if path == "/news.xml" and self.pda is not None:
            return Response(200, self.pda.rss(), "application/rss+xml; charset=utf-8",
                            cache="public, max-age=60")
        if path.startswith("/battles/"):
            return self.film_file(req, path[len("/battles/"):])
        page = {"/contact": self.contact, "/map.json": self.map_json,
                "/status.json": self.status_json, "/robots.txt": self.robots,
                "/battles.json": self.battles_json, "/chat": self.chat,
                "/chat.json": self.chat_json}.get(path)
        if page is None:
            return self.page(404, "Not found", "<h2>Not found</h2><p>No such page. "
                             "<a href=\"/\">Back to the home page</a>.</p>")
        return page(req)

    def home(self) -> bytes:
        """index.html with the gallery's reel built from imgs.json (until it
        has loaded, the page's own default image)."""
        body = self.files["/"][0]
        images = self.gallery() if self.gallery is not None else []
        if not images:
            return body
        if self._home is None or self._home[0] != images:
            text = body.decode("utf-8")
            a, b = text.find(GALLERY_START), text.find(GALLERY_END)
            if a < 0 or b < a:
                return body
            items = "".join(
                f'<button type="button" class="reel-item" data-img="{esc(u)}" data-title="{esc(t)}">'
                f'<img src="{esc(u)}" width="320" height="240" alt="{esc(t)}" loading="lazy">'
                f'<span class="reel-cap">{esc(t)}</span></button>\n      ' for u, t in images)
            self._home = (list(images), (text[:a] + items + text[b + len(GALLERY_END):]).encode())
        return self._home[1]

    # ---- layout (server-rendered pages share the legal page's look)
    def page(self, status: int, title: str, body: str, nav: str = "") -> Response:
        links = "".join(f'<a href="{h}"{" aria-current=page" if h == nav else ""}>{t}</a>'
                        for h, t in NAV)
        op = f" Operated by {esc(self.info.operator)}." if self.info.operator else ""
        doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} — ExpanCE</title><link rel="stylesheet" href="/doc.css"></head>
<body><div class="universe" aria-hidden="true"></div>
<header class="topbar"><nav class="shell nav" aria-label="Main navigation">
<a class="brand" href="/" aria-label="ExpanCE home"><span class="brand-icon" aria-hidden="true"></span><span><span class="brand-name">EXPAN<span>CE</span></span><span class="brand-sub">DEEP SPACE COMBAT &amp; EXPLORATION</span></span></a>
<div class="navlinks">{links}</div></nav></header>
<main class="shell page" id="top"><div class="doc"><section class="part">{body}
<p><small>ExpanCE server {esc(__version__)}, protocol {P.PROTO_MAJOR}.{P.PROTO_MINOR}.{op}
Not affiliated with Texas Instruments.</small></p></section></div></main></body></html>"""
        return Response(status, doc.encode("utf-8"))

    def robots(self, req: Request) -> Response:
        return Response(200, b"User-agent: *\nDisallow: /contact\nDisallow: /map.json\n"
                        b"Disallow: /battles\nDisallow: /chat\nDisallow: /pda/\n", "text/plain; charset=utf-8")

    def map_json(self, req: Request) -> Response:
        if self.world_map is None:
            raise HttpError(404, "no world map on this server")
        return Response(200, self.world_map(), "application/json")

    # ---- chat (chat.py)
    def chat_json(self, req: Request) -> Response:
        """The pilots' latest lines: ?after=<the last id seen>; or
        ?history=1, everything said lately (pilots' and the website's); or
        ?me=1, the name this visitor's lines carry."""
        if self.chat_feed is None:
            raise HttpError(404, "no chat on this server")
        q = urllib.parse.parse_qs(req.query)
        if q.get("history", ["0"])[0] == "1":
            return Response(200, self.chat_feed(0, True), "application/json")
        if q.get("me", ["0"])[0] == "1" and self.chat_name is not None:
            token = _chat_token(req)
            return Response(200, json.dumps({"as": self.chat_name(token)}).encode(),
                            "application/json")
        after = q.get("after", ["0"])[0]
        after = int(after) if after.isdigit() and len(after) < 10 else 0
        return Response(200, self.chat_feed(after), "application/json")

    def chat(self, req: Request) -> Response:
        """POST text=...: a line from the website to every pilot, or a command
        (webchat.py)."""
        def answer(status: int, **body) -> Response:
            return Response(status, json.dumps(body).encode(), "application/json")
        if self.chat_post is None:
            raise HttpError(404, "no chat on this server")
        if req.method != "POST":
            return Response(405, b"", "text/plain", (("Allow", "POST"),))
        if req.headers.get(CHAT_HEADER) != "1":
            return answer(403, ok=False, error="Send it from the World Map page.")
        ctype = req.headers.get("content-type", "").split(";")[0].strip().lower()
        if ctype != "application/x-www-form-urlencoded":
            raise HttpError(415)
        try:
            form = urllib.parse.parse_qs(req.body.decode("utf-8"), max_num_fields=4)
        except (UnicodeDecodeError, ValueError):
            raise HttpError(400, "bad form")
        text = form.get("text", [""])[0][:MAX_SHORT]
        if not text.strip():
            return answer(400, ok=False, error="Type a message first.")
        token = _chat_token(req)
        status, body, new_token = self.chat_post(text, req.ip, token)
        resp = answer(status, **body)
        if new_token is not None:
            resp = Response(resp.status, resp.body, resp.ctype,
                            resp.extra + (_chat_cookie(req, new_token),),
                            resp.cache)
        return resp

    # ---- battle films (battles.py)
    def battles_json(self, req: Request) -> Response:
        """The newest films, for the World Map page: only these fields."""
        films = self.films.films()[:MAX_FILMS_LISTED] if self.films is not None else []
        keep = ("id", "time", "title", "subtitle", "seconds", "pilots", "vex", "kills",
                "losses", "width", "height")
        out = [{k: f[k] for k in keep if k in f} for f in films]
        return Response(200, json.dumps({"films": out}).encode(), "application/json")

    def film_file(self, req: Request, name: str) -> Response:
        """/battles/<id>.mp4 or .jpg, with byte ranges (video seeking)."""
        if self.films is None or req.method == "POST" or name.count(".") != 1:
            raise HttpError(404)
        fid, ext = name.split(".")
        path = self.films.path(fid, ext)          # validated: a film id, mp4/jpg, exists
        if path is None:
            raise HttpError(404)
        try:
            size = path.stat().st_size
        except OSError:
            raise HttpError(404)
        ctype = "video/mp4" if ext == "mp4" else "image/jpeg"
        extra = (("Accept-Ranges", "bytes"),)
        rng = parse_range(req.headers.get("range", ""), size)
        if rng is None:
            return Response(200, b"", ctype, extra, FILM_CACHE, file=path, start=0, length=size)
        if rng == ():
            return Response(416, b"", "text/plain",
                            extra + (("Content-Range", f"bytes */{size}"),))
        a, b = rng
        return Response(206, b"", ctype, extra + (("Content-Range", f"bytes {a}-{b}/{size}"),),
                        FILM_CACHE, file=path, start=a, length=b - a + 1)

    def status_json(self, req: Request) -> Response:
        st = self.status()
        body = {"players": int(st.get("players", 0)), "max_players": int(st.get("max_players", 0)),
                "version": __version__, "protocol": f"{P.PROTO_MAJOR}.{P.PROTO_MINOR}"}
        return Response(200, json.dumps(body).encode(), "application/json")

    # ---- contact
    def contact(self, req: Request) -> Response:
        if req.method == "POST":
            return self.submit(req)
        kind = urllib.parse.parse_qs(req.query).get("kind", ["takedown"])[0]
        return self.contact_page(200, {"kind": kind if kind in FORM_KINDS else "takedown"})

    def contact_page(self, status: int, form: dict[str, str], problems: list[str] = (),
                     done: str = "") -> Response:
        parts = ["<header><h2>Contact</h2><span>NOTICES &amp; QUESTIONS</span></header>"]
        if done:
            parts.append(f'<p class="ok">Received. Your reference is <b>{esc(done)}</b>. '
                         "Keep it for any follow-up. We review every submission.</p>")
            return self.page(status, "Contact", "".join(parts))
        parts.append(
            "<p>Use this form to send a copyright notice about a custom asset, a "
            "counter-notice, or any other question about assets. Read the "
            "<a href=\"/legal#content\">User-Generated Content and Intellectual Property</a> policy first. Fields "
            "required for a notice are marked *.</p>"
            "<p><small>We store what you submit, with your network address and the time, "
            "so that we can review it and prevent abuse. To act on a notice or "
            "counter-notice, we may share it with the other party.</small></p>")
        if problems:
            parts.append('<div class="warn"><b>Please fix:</b><ul>' +
                         "".join(f"<li>{esc(p)}</li>" for p in problems) + "</ul></div>")
        parts.append('<form method="post" action="/contact">')
        parts.append('<label for="kind">What is this?</label><select id="kind" name="kind">')
        for k, label in FORM_KINDS.items():
            sel = " selected" if form.get("kind") == k else ""
            parts.append(f'<option value="{k}"{sel}>{esc(label)}</option>')
        parts.append("</select>")
        for key, (label, limit, required, multi) in FIELDS.items():
            star = " *" if required else ""
            v = esc(form.get(key, ""))
            parts.append(f'<label for="{key}">{esc(label)}{star}</label>')
            if multi:
                parts.append(f'<textarea id="{key}" name="{key}" maxlength="{limit}">{v}'
                             "</textarea>")
            else:
                parts.append(f'<input type="text" id="{key}" name="{key}" maxlength="{limit}" '
                             f'value="{v}">')
        for kind in ("takedown", "counter"):
            parts.append(f"<h3>Statements for a {esc(FORM_KINDS[kind].split(',')[0].lower())}"
                         "</h3>")
            for key, (k, text) in STATEMENTS.items():
                if k == kind:
                    chk = " checked" if form.get(key) == "yes" else ""
                    parts.append(f'<label class="check"><input type="checkbox" name="{key}" '
                                 f'value="yes"{chk}><span>{esc(text)}</span></label>')
        parts.append("<button type=\"submit\">Send</button></form>")
        return self.page(status, "Contact", "".join(parts))

    def submit(self, req: Request) -> Response:
        ctype = req.headers.get("content-type", "").split(";")[0].strip().lower()
        if ctype != "application/x-www-form-urlencoded":
            raise HttpError(415)
        try:
            raw = urllib.parse.parse_qs(req.body.decode("utf-8"), keep_blank_values=True,
                                        max_num_fields=40, strict_parsing=False)
        except (UnicodeDecodeError, ValueError):
            raise HttpError(400, "bad form")
        form = {k: v[0] for k, v in raw.items() if k in FIELDS or k in STATEMENTS or k == "kind"}
        rec, problems = validate_form(form)
        if rec is None:
            return self.contact_page(400, form, problems)
        if not self.limiter.allow(req.ip):
            return self.contact_page(429, form, ["Too many submissions from your network. "
                                                 "Please try again in an hour."])
        ref = time.strftime("N%Y%m%d-") + secrets.token_hex(4).upper()
        rec = {"ref": ref, "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "ip": req.ip, **rec}
        if not self.store(rec):
            return self.contact_page(503, form, ["We cannot accept submissions right now. "
                                                 "Please try again later."])
        log.warning("asset notice %s (%s) received about %r", ref, rec["kind"],
                    rec.get("callsign", ""))
        return self.contact_page(200, {}, done=ref)

    def store(self, rec: dict) -> bool:
        line = json.dumps(rec, ensure_ascii=True) + "\n"
        if self.notices_path is None:
            self.memory_notices.append(rec)
            return len(self.memory_notices) <= 1000
        try:
            p = self.notices_path
            if p.exists() and p.stat().st_size + len(line) > MAX_NOTICES_BYTES:
                log.error("%s is full; refusing new notices", p)
                return False
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "a", encoding="ascii") as f:
                f.write(line)
            return True
        except OSError as e:
            log.error("could not store notice: %s", e)
            return False


# --------------------------------------------------------------------- server
async def read_request(reader: asyncio.StreamReader, ip: str) -> Request:
    try:
        head = await reader.readuntil(b"\r\n\r\n")
    except asyncio.LimitOverrunError:
        raise HttpError(431)
    except asyncio.IncompleteReadError:
        raise HttpError(400, "incomplete request")
    try:
        text = head.decode("ascii")
    except UnicodeDecodeError:
        raise HttpError(400, "non-ASCII header")
    lines = text.split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) != 3:
        raise HttpError(400, "bad request line")
    method, target, version = parts
    if version not in ("HTTP/1.1", "HTTP/1.0"):
        raise HttpError(505)
    if method not in ("GET", "HEAD", "POST"):
        raise HttpError(501)
    if not target.startswith("/") or len(target) > 1024:
        raise HttpError(400, "bad target")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if not line:
            continue
        if len(headers) >= MAX_HEADERS:
            raise HttpError(431)
        if ":" not in line or line[0] in " \t":
            raise HttpError(400, "bad header")
        k, v = line.split(":", 1)
        k = k.strip().lower()
        if k in ("content-length", "transfer-encoding", "host") and k in headers:
            raise HttpError(400, "duplicate header")
        headers[k] = v.strip()
    if "transfer-encoding" in headers:
        raise HttpError(501, "chunked bodies are not supported")
    body = b""
    if method == "POST":
        cl = headers.get("content-length")
        if cl is None:
            raise HttpError(411)
        if not cl.isdigit() or len(cl) > 9:
            raise HttpError(400, "bad Content-Length")
        n = int(cl)
        if n > MAX_BODY:
            raise HttpError(413)
        try:
            body = await reader.readexactly(n)
        except asyncio.IncompleteReadError:
            raise HttpError(400, "short body")
    split = urllib.parse.urlsplit(target)
    path = urllib.parse.unquote(split.path)
    return Request(method, path, split.query, headers, body, ip)


def parse_proxies(text: str) -> tuple:
    """--trusted-proxies: networks, and "private" as itself."""
    return tuple(x if x == "private" else ipaddress.ip_network(x, strict=False)
                 for x in text.replace(",", " ").split())


def _address(text: str):
    try:
        a = ipaddress.ip_address(text)
    except ValueError:
        return None
    return getattr(a, "ipv4_mapped", None) or a


def visitor(peer: str, headers: dict[str, str], proxies: tuple) -> str:
    """The visitor's address: the peer's, or what a trusted proxy says in
    X-Real-IP (from anyone else that header is only a claim)."""
    a, real = _address(peer), _address(headers.get("x-real-ip", ""))
    if a is None or real is None:
        return peer
    return str(real) if any(a.is_private if p == "private" else a in p for p in proxies) else peer



def _unheard(peer: str, headers: dict[str, str]) -> bool:
    """Does what looks like our own proxy name a visitor nobody listens to?"""
    a, real = _address(peer), _address(headers.get("x-real-ip", ""))
    return a is not None and a.is_private and real is not None and real != a


class WebServer:
    def __init__(self, site: Site, proxies: tuple = ()) -> None:
        self.site = site
        self.proxies = proxies               # whose X-Real-IP is believed (visitor)
        self.told = False                    # logged that a proxy is not trusted
        self.server: asyncio.base_events.Server | None = None
        self.active = 0

    async def start(self, host: str, port: int) -> int:
        self.server = await asyncio.start_server(self._handle, host, port, limit=MAX_HEAD)
        return self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    async def _send_file(self, writer: asyncio.StreamWriter, resp: Response) -> None:
        """The file's range in chunks; each must drain within REQUEST_TIMEOUT
        (a stalled reader is dropped)."""
        loop = asyncio.get_running_loop()
        try:
            f = open(resp.file, "rb")
        except OSError:
            return                    # (rotated out meanwhile: the client sees a short body)
        with f:
            f.seek(resp.start)
            left = resp.length
            while left > 0:
                chunk = await loop.run_in_executor(None, f.read, min(FILE_CHUNK, left))
                if not chunk:
                    break
                writer.write(chunk)
                left -= len(chunk)
                await asyncio.wait_for(writer.drain(), REQUEST_TIMEOUT)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.active >= MAX_CONNECTIONS:
            writer.transport.abort()
            return
        self.active += 1
        peer = writer.get_extra_info("peername")
        ip = peer[0] if peer else "?"
        head_only = False
        try:
            try:
                req = await asyncio.wait_for(read_request(reader, ip), REQUEST_TIMEOUT)
                req.ip = visitor(ip, req.headers, self.proxies)
                req.named = req.ip != ip
                if not self.told and req.ip == ip and _unheard(ip, req.headers):
                    self.told = True
                    log.warning("a proxy at %s names its visitors (X-Real-IP) but is not trusted, "
                                "so they all count as one: set EXPANCE_TRUSTED_PROXIES=private "
                                "(or its address)", ip)
                head_only = req.method == "HEAD"
                resp = self.site.handle(req)
                if inspect.isawaitable(resp):
                    resp = await resp
            except HttpError as e:
                resp = Response(e.status, f"{e.status} {e}\n".encode(), "text/plain; charset=utf-8")
            except (asyncio.TimeoutError, TimeoutError):
                resp = Response(408, b"408 Request Timeout\n", "text/plain; charset=utf-8")
            except Exception:
                log.exception("web request from %s failed", ip)
                resp = Response(500, b"500 Internal Server Error\n", "text/plain; charset=utf-8")
            writer.write(resp.encode(head_only))
            await asyncio.wait_for(writer.drain(), REQUEST_TIMEOUT)
            if resp.file is not None and not head_only:
                await self._send_file(writer, resp)
        except (ConnectionError, asyncio.TimeoutError, TimeoutError):
            pass
        finally:
            self.active -= 1
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), 2.0)
            except (ConnectionError, asyncio.TimeoutError, TimeoutError):
                pass
