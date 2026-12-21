"""The server's public website: what ExpanCE is, the User-Generated Content
and Intellectual Property policy, and a form for copyright notices, counter-notices and questions.

A deliberately small HTTP/1.1 server on asyncio streams (stdlib only, no new
dependencies). It is exposed to the internet, so it is strict:

* GET/HEAD for pages, POST only to /contact; one request per connection
  (``Connection: close``), no keep-alive, no chunked bodies.
* Request line + headers at most MAX_HEAD bytes; a POST needs a
  Content-Length of at most MAX_BODY; the whole request must arrive within
  REQUEST_TIMEOUT; at most MAX_CONNECTIONS at once.
* Everything from the request that is echoed back is HTML-escaped; pages set
  a strict Content-Security-Policy and no cookies.
* Form posts are rate limited per IP, and the notices file is capped.

Submissions are appended to ``{data_dir}/notices.jsonl`` for the operator to
review (and act on with ``python -m expance_server.policy``).
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import secrets
import time
import urllib.parse
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import __version__
from . import protocol as P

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

SECURITY_HEADERS = (
    ("Content-Security-Policy",
     "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; "
     "base-uri 'none'; frame-ancestors 'none'"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Cache-Control", "no-store"),
)
REASONS = {200: "OK", 303: "See Other", 400: "Bad Request", 404: "Not Found",
           405: "Method Not Allowed", 408: "Request Timeout", 411: "Length Required",
           413: "Content Too Large", 415: "Unsupported Media Type",
           429: "Too Many Requests", 500: "Internal Server Error", 431: "Request Header Fields Too Large",
           501: "Not Implemented", 503: "Service Unavailable", 505: "HTTP Version Not Supported"}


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


@dataclass
class Response:
    status: int
    body: bytes = b""
    ctype: str = "text/html; charset=utf-8"
    extra: tuple[tuple[str, str], ...] = ()

    def encode(self, head_only: bool = False) -> bytes:
        lines = [f"HTTP/1.1 {self.status} {REASONS.get(self.status, 'OK')}",
                 f"Content-Type: {self.ctype}",
                 f"Content-Length: {len(self.body)}",
                 "Connection: close",
                 f"Server: expance/{__version__}"]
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
CSS = """
:root{color-scheme:dark}
body{margin:0;background:#05070d;color:#d8dee9;font:16px/1.55 system-ui,sans-serif}
header{background:#0b1020;border-bottom:2px solid #1e9bd7;padding:14px 0}
header .in,main{max-width:860px;margin:0 auto;padding:0 20px}
header a.brand{color:#5ad1ff;font-weight:700;font-size:22px;text-decoration:none;
  letter-spacing:2px}
nav{display:inline-block;margin-left:24px}
nav a{color:#9fb3c8;margin-right:16px;text-decoration:none}
nav a:hover,nav a.on{color:#fff}
main{padding-top:20px;padding-bottom:40px}
h1{color:#5ad1ff;font-size:28px}h2{color:#ffd166;font-size:20px;margin-top:32px}
h3{color:#9fe3b5;font-size:17px}
a{color:#5ad1ff}code,kbd{background:#141a2e;padding:1px 5px;border-radius:3px}
table{border-collapse:collapse;width:100%}td,th{border:1px solid #24304d;padding:6px 8px;
  text-align:left;vertical-align:top}th{background:#0f1528}
.note{background:#101830;border-left:4px solid #1e9bd7;padding:10px 14px}
.warn{background:#2a1414;border-left:4px solid #e05a5a;padding:10px 14px}
.ok{background:#102a1a;border-left:4px solid #4fd17a;padding:10px 14px}
form label{display:block;margin-top:12px;font-weight:600}
input[type=text],input[type=email],textarea,select{width:100%;box-sizing:border-box;
  background:#0b1020;color:#e8eef6;border:1px solid #2c3a5c;padding:7px;font:inherit}
textarea{min-height:90px}.check{font-weight:400;display:flex;gap:8px}
button{margin-top:18px;background:#1e9bd7;color:#fff;border:0;padding:10px 22px;
  font:inherit;font-weight:700;cursor:pointer}
footer{color:#6b7a90;font-size:13px;border-top:1px solid #1a2238;padding:14px 0;
  text-align:center}
small{color:#8a99b0}
"""


class Site:
    """Routing and page rendering (no sockets: easy to test)."""

    def __init__(self, info: SiteInfo, data_dir: str | None = None,
                 status: Callable[[], dict] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.info = info
        self.notices_path = Path(data_dir) / "notices.jsonl" if data_dir else None
        self.status = status or (lambda: {})
        self.limiter = RateLimiter(POSTS_PER_WINDOW, POST_WINDOW, clock)
        self.memory_notices: list[dict] = []          # without a data dir (tests, dev)

    # ---- routing
    def handle(self, req: Request) -> Response:
        path = req.path.rstrip("/") or "/"
        routes = {"/": self.home, "/assets": self.policy, "/dmca": self.policy,
                  "/contact": self.contact, "/style.css": self.css,
                  "/robots.txt": self.robots}
        page = routes.get(path)
        if page is None:
            return self.page(404, "Not found", "<h1>Not found</h1><p>No such page. "
                             "<a href=\"/\">Home</a></p>")
        if req.method == "POST" and path != "/contact":
            return Response(405, b"", "text/plain", (("Allow", "GET, HEAD"),))
        return page(req)

    # ---- layout
    def page(self, status: int, title: str, body: str, nav: str = "") -> Response:
        links = [("/", "Home"), ("/assets", "Content & IP"), ("/contact", "Contact")]
        navhtml = "".join(f'<a href="{h}"{" class=on" if h == nav else ""}>{t}</a>'
                          for h, t in links)
        op = f" Operated by {esc(self.info.operator)}." if self.info.operator else ""
        doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)} | ExpanCE</title><link rel="stylesheet" href="/style.css"></head>
<body><header><div class="in"><a class="brand" href="/">EXPANCE</a><nav>{navhtml}</nav>
</div></header><main>{body}</main>
<footer>ExpanCE server {esc(__version__)}, protocol {P.PROTO_MAJOR}.{P.PROTO_MINOR}.{op}
 Not affiliated with Texas Instruments.</footer></body></html>"""
        return Response(status, doc.encode("utf-8"))

    def css(self, req: Request) -> Response:
        return Response(200, CSS.encode(), "text/css; charset=utf-8")

    def robots(self, req: Request) -> Response:
        return Response(200, b"User-agent: *\nDisallow: /contact\n", "text/plain; charset=utf-8")

    # ---- home
    def home(self, req: Request) -> Response:
        st = self.status()
        online = ""
        if st:
            online = (f'<p class="note">Server online: <b>{int(st.get("players", 0))}</b> / '
                      f'{int(st.get("max_players", 0))} pilots in space.</p>')
        host = esc(self.info.game_host) if self.info.game_host else "this server's address"
        body = f"""
<h1>ExpanCE</h1>
<p><b>ExpanCE</b> is a multiplayer space game for the <b>TI-84 Plus CE</b> graphing
calculator. Design a ship in the shipyard, launch from a Waypoint station, explore a
procedurally generated galaxy of stars, planets, asteroid fields and nebulae, take
missions, and fight off raiders of the Vex, all with other pilots on the same server.</p>
{online}
<h2>How it works</h2>
<p>A calculator has a 48&nbsp;MHz eZ80 processor, about 150&nbsp;KB of free RAM, a
320&times;240 screen and no graphics or floating-point hardware: far too little to draw
a lit 3D scene at a playable frame rate. ExpanCE splits the work:</p>
<ul>
<li>The <b>server</b> runs the game world and renders each pilot's view: it lights and
rasterises the 3D ship and station models, planets and nebulae into small, compressed
16-colour sprites, and sends a compact list of what to draw.</li>
<li>The <b>calculator</b> blits those sprites (in hand-written eZ80 assembly), draws the
cockpit HUD and sends your controls back ten times a second.</li>
</ul>
<p>Sprites are cached per connection, so a scene costs only a few kilobytes once warmed
up.</p>
<h2>What you need</h2>
<ul>
<li>A TI-84 Plus CE (or the CEbox emulator) with the CE C libraries installed.</li>
<li>A USB Ethernet adapter supported by lwIP-CE, on a network with DHCP.</li>
<li>The ExpanCE client program, and optionally an asset pack (<code>EXPASSET</code>)
with your own ship and palette.</li>
</ul>
<h2>Connecting</h2>
<p>From the title screen choose <b>Servers</b>, add a new server, and enter
<code>{host}</code>, port <code>{self.info.game_port}</code>, and your callsign. The
calculator remembers the last five servers you joined.</p>
<h2>Controls (flight)</h2>
<table>
<tr><th>Key</th><th>Action</th></tr>
<tr><td>Arrows / 4, 6</td><td>Pitch and yaw / roll</td></tr>
<tr><td>+ / &minus;</td><td>Set speed (warp factor while in warp)</td></tr>
<tr><td>Window</td><td>Engage or drop warp</td></tr>
<tr><td>2nd / Mode</td><td>Fire / next weapon group</td></tr>
<tr><td>Alpha</td><td>Next target</td></tr>
<tr><td>Zoom</td><td>First or third person</td></tr>
<tr><td>Graph / Trace</td><td>Sector map / power management</td></tr>
<tr><td>Del / Clear</td><td>All stop / sign off</td></tr>
</table>
<h2>Custom assets</h2>
<p>Players may bring their own ship design and colours in an asset pack. Other pilots
near you see your chosen appearance during the session; submitted assets and the frames
rendered from them are discarded when the session no longer needs them. Public
recordings use only CagsCalcLabs' own art. See the
<a href="/assets">User-Generated Content and Intellectual Property</a> policy.</p>
"""
        return self.page(200, "Home", body, "/")

    # ---- the legal page
    def policy(self, req: Request) -> Response:
        agent = ""
        if self.info.dmca_agent:
            agent = ("<p>Designated agent for notices of claimed infringement:</p>"
                     f"<p class=\"note\">{esc(self.info.dmca_agent).replace('|', '<br>')}</p>")
        contact = (f"<p>General contact: {esc(self.info.contact_email)}</p>"
                   if self.info.contact_email else "")
        body = f"""
<h1>User-Generated Content and Intellectual Property</h1>

<h2>How player customization works</h2>
<p>CagsCalcLabs' space-combat game allows players to define their own spacecraft
appearances using independently supplied graphical assets and 3D models.</p>
<p>CagsCalcLabs does not provide, endorse, or distribute third-party franchise spacecraft
as part of the game's standard content.</p>
<p>Players are responsible for the assets they choose to submit and must have the
necessary rights or permissions to use and share them.</p>

<h2>Why the server processes player models</h2>
<p>The game runs on the TI-84 Plus CE graphing calculator, a device powered by a
48&nbsp;MHz eZ80 processor.</p>
<p>Although the calculator can execute gameplay logic and communicate with the
multiplayer server, rendering a complex 3D environment locally would place substantial
demands on its limited computing resources.</p>
<p>Consequently, the server performs graphical processing on behalf of connected
players.</p>
<p>User-submitted models are temporarily processed to generate the visual
representations displayed during multiplayer sessions. These assets and generated frames
are not retained as a permanent content library and are discarded when no longer
required by the session.</p>
<p>This processing supports the player's chosen visual identity; it does not represent
an official selection, endorsement, or distribution of the underlying design by
CagsCalcLabs.</p>

<h2>Public recordings</h2>
<p>The server may record gameplay events for replay or publication.</p>
<p>Public recordings are rendered using CagsCalcLabs' own assets or other assets
appropriately licensed for that purpose, rather than retaining players' custom graphical
submissions.</p>
<p>A player's chosen appearance therefore does not automatically become part of
publicly distributed promotional material.</p>

<h2>Relationship to other user-content platforms</h2>
<p>User-generated customization is a longstanding feature of multiplayer gaming,
including platforms such as Minecraft and Fortnite.</p>
<p>CagsCalcLabs follows a similar general principle: players choose the appearance of
their own in-game identities, while the game provides the technical means to display
those choices.</p>
<p>Our implementation requires additional server-side graphical processing because of
the calculator's limited hardware capabilities.</p>
<p>We recognize that the copyright implications of any particular use depend on the
facts and applicable law. We do not claim that all user submissions are necessarily
authorized or that transient processing automatically exempts a service from copyright
obligations.</p>
<p>We intend to operate in accordance with applicable intellectual-property law,
including relevant online-service-provider protections where their requirements are
satisfied.</p>

<h2>Copyright concerns and contact</h2>
<p>We welcome good-faith communications from intellectual-property rights holders.</p>
<p>If you believe user-submitted content infringes your rights, please
<a href="/contact">contact us</a> with sufficient information to identify the material
or relevant session.</p>
<p>Because player-supplied graphical assets are transient, a reported appearance may no
longer exist on the server when a complaint is received.</p>
<p>Nevertheless, we will investigate actionable complaints and take appropriate measures
within our technical capabilities, including disabling disputed appearances,
substituting default models, and addressing repeated violations.</p>
<p>We welcome information identifying any specific technical or legal concern arising
from our rendering process that differs materially from other services supporting
user-generated multiplayer content.</p>
<p>CagsCalcLabs is not affiliated with, sponsored by, or endorsed by any third-party
franchise represented through independently submitted player content.</p>

<h2>Reporting procedure</h2>
<p>The <a href="/contact">contact form</a> accepts copyright notices, counter-notices and
general questions. A notice should identify the work, the player's callsign and when
the appearance was seen, and include your contact details, a good-faith statement, a
statement of accuracy and authority made under penalty of perjury, and your signature
(the elements listed in 17 U.S.C. &sect;512(c)(3)).</p>
<p>When we act on a notice, the callsign's custom appearance is replaced with a default
model for every other player, effective within seconds if the player is online. A
callsign subject to repeated valid complaints loses the ability to use custom assets.
A player who believes an appearance was disabled by mistake may send a counter-notice
through the same form.</p>
{agent}{contact}
"""
        return self.page(200, "User-Generated Content and Intellectual Property", body, "/assets")

    # ---- contact
    def contact(self, req: Request) -> Response:
        if req.method == "POST":
            return self.submit(req)
        kind = urllib.parse.parse_qs(req.query).get("kind", ["takedown"])[0]
        return self.contact_page(200, {"kind": kind if kind in FORM_KINDS else "takedown"})

    def contact_page(self, status: int, form: dict[str, str], problems: list[str] = (),
                     done: str = "") -> Response:
        parts = ["<h1>Contact</h1>"]
        if done:
            parts.append(f'<p class="ok">Received. Your reference is <b>{esc(done)}</b>. '
                         "Keep it for any follow-up. We review every submission.</p>")
            return self.page(status, "Contact", "".join(parts), "/contact")
        parts.append(
            "<p>Use this form to send a copyright notice about a custom asset, a "
            "counter-notice, or any other question about assets. Read the "
            "<a href=\"/assets\">User-Generated Content and Intellectual Property</a> policy first. Fields "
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
        return self.page(status, "Contact", "".join(parts), "/contact")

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


class WebServer:
    def __init__(self, site: Site) -> None:
        self.site = site
        self.server: asyncio.base_events.Server | None = None
        self.active = 0

    async def start(self, host: str, port: int) -> int:
        self.server = await asyncio.start_server(self._handle, host, port, limit=MAX_HEAD)
        return self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()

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
                head_only = req.method == "HEAD"
                resp = self.site.handle(req)
            except HttpError as e:
                resp = Response(e.status, f"{e.status} {e}\n".encode(), "text/plain; charset=utf-8")
            except (asyncio.TimeoutError, TimeoutError):
                resp = Response(408, b"408 Request Timeout\n", "text/plain; charset=utf-8")
            except Exception:
                log.exception("web request from %s failed", ip)
                resp = Response(500, b"500 Internal Server Error\n", "text/plain; charset=utf-8")
            writer.write(resp.encode(head_only))
            await asyncio.wait_for(writer.drain(), REQUEST_TIMEOUT)
        except (ConnectionError, asyncio.TimeoutError, TimeoutError):
            pass
        finally:
            self.active -= 1
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), 2.0)
            except (ConnectionError, asyncio.TimeoutError, TimeoutError):
                pass
