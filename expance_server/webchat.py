"""The World Map page's chat box: who a line is from, and how many are taken.

A visitor has no account. Their network address (an IPv6 home's /64) is who
they are: "/handle NAME" puts a name to it, which their lines then carry
instead of WEB. Nobody can take a pilot's callsign or somebody else's handle.
It proves nothing: whoever shares the address shares the handle.

Each address may send FAST lines a second. One that keeps pushing (SPAM_*) is
blocked from web chat, longer each time (BLOCKS); it can still play. Without
visitors' addresses (behind a proxy that is not in --trusted-proxies all of
them look like one) there are no handles, and nobody is blocked, for that would
be everybody. A private address that a trusted proxy names is somebody on the
server's own network: they have handles too, but are never blocked, for it may
be a gateway many come through.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import textwrap
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING

from . import chat as CH
from . import protocol as P
from .commands import SERVER_NAME, network, span
from .store import _write
from .web import MAX_TRACKED_IPS, RateLimiter

if TYPE_CHECKING:                                   # pragma: no cover
    from .session import GameServer

log = logging.getLogger("expance.webchat")

MAX_LINE = 128                # characters (a pilot's calculator gets it as lines of P.MAX_CHAT)
FAST = (3, 1.0)               # lines from an address: 3 a second
ALL = (12, 1.0)               # from all of them together
SPAM_WINDOW = 60.0            # s; in that time, any of these is spam:
SPAM_LINES = 30               # ... this many lines sent
SPAM_REFUSED = 10             # ... this many tried over the limit
SPAM_SAME = 6                 # ... the same line this many times in a row
BLOCKS = (3600.0, 86400.0, 7 * 86400.0)    # the first block, the second, every later one
HANDLE_AGE = 90 * 86400.0     # s: a handle not used for so long is free again
HANDLE_RECLAIM = 7 * 86400.0  # s: a binding idle this long may be reclaimed from any IP
MAX_HANDLES = 4096
RESERVED = {CH.WEB_NAME, SERVER_NAME, "SYSTEM", "ADMIN", "OFF"}


def visitor_key(ip: str, named: bool) -> str | None:
    """Whose handle it is: the network(), or a private address if a trusted
    proxy named it (web.visitor). None: nobody can tell."""
    net = network(ip)
    if net is None and named:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return None
        return str(getattr(a, "ipv4_mapped", None) or a)
    return net


class Handles:
    """web_handles.json (None: memory only): {network: {"handle", "at"}}."""

    def __init__(self, path: str | None = None, clock=time.time) -> None:
        self.path = Path(path) if path else None
        self.clock = clock
        self.data: dict[str, dict] = {}
        if self.path and self.path.is_file():
            try:
                self.data = {str(k): {"handle": str(r["handle"]), "at": float(r["at"])}
                             for k, r in json.loads(self.path.read_text()).items()}
            except (OSError, ValueError, AttributeError, KeyError, TypeError) as e:
                log.error("could not read %s: %s. Web handles start afresh", self.path, e)

    def get(self, net: str) -> str | None:
        rec = self.data.get(net)
        now = self.clock()
        if rec is None or now - rec["at"] > HANDLE_AGE:
            return None
        if now - rec["at"] > 86400.0:            # still in use
            rec["at"] = now
            self._save()
        return rec["handle"]

    def owner(self, handle: str) -> str | None:
        low, now = handle.lower(), self.clock()
        return next((n for n, r in self.data.items()
                     if r["handle"].lower() == low and now - r["at"] <= HANDLE_AGE), None)

    def bind(self, net: str, handle: str | None) -> None:
        self.data.pop(net, None)
        if handle is not None:
            self.data[net] = {"handle": handle, "at": self.clock()}
        self._save()

    def _save(self) -> None:
        now = self.clock()
        keep = sorted(((n, r) for n, r in self.data.items() if now - r["at"] <= HANDLE_AGE),
                      key=lambda x: x[1]["at"])[-MAX_HANDLES:]
        self.data = dict(keep)
        if self.path:
            _write(self.path, json.dumps(self.data, indent=1), ".handles")


class Habits:
    """What one address did lately."""

    def __init__(self) -> None:
        self.sent: deque[float] = deque()
        self.refused: deque[float] = deque()
        self.last, self.same, self.at = "", 0, 0.0

    def seen(self, text: str, taken: bool, now: float) -> bool:
        """Count a line; is this spam?"""
        for q in (self.sent, self.refused):
            while q and now - q[0] > SPAM_WINDOW:
                q.popleft()
        text = text.lower()
        fresh = text != self.last or now - self.at > SPAM_WINDOW
        self.same = 1 if fresh else self.same + 1
        self.last, self.at = text, now
        (self.sent if taken else self.refused).append(now)
        return (len(self.sent) >= SPAM_LINES or len(self.refused) >= SPAM_REFUSED
                or self.same >= SPAM_SAME)


class WebChat:
    def __init__(self, server: GameServer, data_dir: str | None = None,
                 clock=time.monotonic) -> None:
        self.server, self.clock = server, clock
        self.handles = Handles(f"{data_dir}/web_handles.json" if data_dir else None)
        self.limit = RateLimiter(*FAST, clock)
        self.total = RateLimiter(*ALL, clock)
        self.habits: dict[str, Habits] = {}
        self.blocked: dict[str, int] = {}        # network -> times, since the start

    # ---- names
    def _pilot(self, name: str) -> bool:
        low = name.lower()
        return (self.server.store.callsign_owner(name) is not None
                or any(s.name.lower() == low for s in self.server.playing()))

    def name(self, ip: str, named: bool = False) -> str:
        """Who a line from this address is from (a pilot who has since taken
        the name has the better claim)."""
        net = visitor_key(ip, named)
        got = self.handles.get(net) if net else None
        return got if got and not self._pilot(got) else CH.WEB_NAME

    def _handle(self, args: str, ip: str, named: bool) -> tuple[int, dict]:
        def no(why: str, status: int = 400) -> tuple[int, dict]:
            return status, {"ok": False, "error": why}
        net = visitor_key(ip, named)
        if net is None:
            log.warning("web chat: no handle for %s: no trusted proxy named that address", ip)
            return no("Handles are off: this server can't tell its visitors apart.", 409)
        now = self.name(ip, named)
        if not args:
            return 200, {"ok": True, "as": now, "note":
                         "You have no handle. Type /handle NAME." if now == CH.WEB_NAME
                         else f"You are {now}. /handle off drops it."}
        if args.lower() == "off":
            self.handles.bind(net, None)
            return 200, {"ok": True, "as": CH.WEB_NAME, "note": "You are WEB again."}
        if len(args) > P.MAX_NAME or not all(c.isalnum() or c in "-_." for c in args):
            return no(f"A handle is 1 to {P.MAX_NAME} letters, digits, or - _ . with no spaces.")
        if args.upper() in RESERVED:
            return no("That handle is reserved.")
        if self._pilot(args):
            return no("A pilot has that callsign.", 409)
        old_owner = self.handles.owner(args)
        if old_owner not in (None, net):
            old_at = self.handles.data.get(old_owner, {}).get("at", 0)
            if self.handles.clock() - old_at <= HANDLE_RECLAIM:
                return no("Somebody else has that handle.", 409)
            self.handles.bind(old_owner, None)   # stale binding (IP changed); release it
        self.handles.bind(net, args)
        log.info("web %s is now %s", ip, args)
        return 200, {"ok": True, "as": args, "note": f"You are now {args}."}

    # ---- spam
    def _spam(self, net: str | None, key: str, text: str, taken: bool) -> str | None:
        """Count a line; blocks a spammer, and returns what to tell them."""
        if net is None:                          # (perhaps everybody)
            return None
        now = self.clock()
        if key not in self.habits and len(self.habits) >= MAX_TRACKED_IPS:
            for k in sorted(self.habits, key=lambda k: self.habits[k].at)[:MAX_TRACKED_IPS // 4]:
                del self.habits[k]
        if not self.habits.setdefault(key, Habits()).seen(text, taken, now):
            return None
        del self.habits[key]
        n = self.blocked[net] = self.blocked.get(net, 0) + 1
        seconds = BLOCKS[min(n, len(BLOCKS)) - 1]
        name = self.handles.get(net) or CH.WEB_NAME
        self.server.blocks.add("web", net, seconds, net if name == CH.WEB_NAME else name, "spam")
        log.warning("web chat: %s (%s) blocked %s for spam", key, name, span(seconds))
        return f"Blocked from web chat {span(seconds)}: spam."

    # ---- a line
    def post(self, text: str, ip: str, named: bool = False) -> tuple[int, dict]:
        """POST /chat: the HTTP status and the answer."""
        def no(status: int, why: str) -> tuple[int, dict]:
            return status, {"ok": False, "error": why}
        net = network(ip)
        key = net or ip
        text = CH.clean(text, MAX_LINE)
        if not text:
            return no(400, "Plain letters, digits and punctuation only.")
        block = self.server.blocks.get("web", net)
        if block is not None:
            left = max(0.0, block["until"] - self.server.blocks.clock()) \
                if block["until"] is not None else None
            return no(403, f"You are blocked from web chat {span(left)}.")
        taken = self.limit.allow(key)
        spam = self._spam(net, key, text, taken)
        if spam:
            return no(403, spam)
        if not taken:
            return no(429, f"Easy there: {FAST[0]} messages a second at most.")
        if text.startswith("/"):
            verb, _, args = text[1:].partition(" ")
            if verb.lower() != "handle":
                return no(400, "The only command here is /handle NAME.")
            status, body = self._handle(args.strip(), ip, named)
            return status, body
        if not self.total.allow("*"):
            return no(429, "Chat is busy. Try again in a moment.")
        name = self.name(ip, named)
        sent = self.server.post_web_chat(text, ip, name)
        if sent is None:
            return no(403, "Web chat is closed to you right now.")
        return 200, {"ok": True, "text": sent, "as": name}

    def unblock(self, who: str) -> str | None:
        """End the block on a handle or an address; its name, or None."""
        recs, net = self.server.blocks.data["web"], network(who)
        for n in [n for n, r in recs.items() if n in (who, net) or r["name"].lower() == who.lower()]:
            if self.server.blocks.get("web", n):
                name = recs[n]["name"]
                self.server.blocks.lift(n, ("web",))
                self.blocked.pop(n, None)
                return name
        return None


def pieces(text: str, mark: str = "") -> list[str]:
    """A line as a calculator can take it: P.MAX_CHAT characters each, `mark`
    before every one."""
    return [mark + x for x in textwrap.wrap(text, P.MAX_CHAT - len(mark)) or [text]]


__all__ = ["Handles", "MAX_LINE", "WebChat", "pieces"]
