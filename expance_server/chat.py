"""Chat: pilots in game and visitors to the website's World Map page.

A pilot's line (CHAT 0x1A) goes to everyone on the server as CHAT 0x9C
under their callsign, and to the website's chat feed (GET /chat.json), where
the World Map page shows it as a bubble beside the pilot's marker. A
website visitor's line (POST /chat, webchat.py) goes to every pilot as WEB, or
under the handle the visitor gave their address.

Everything is cleaned to what a calculator can show (printable ASCII,
MAX_CHAT characters, single spaces) and rate limited: per pilot here, per
network address and in total on the website (webchat.py). Every line is logged
(the server log is where an operator reviews chat).

The website only ever sees pilots' lines, never where they are: a bubble
is drawn at the pilot's marker on the map, which runs DELAY seconds behind
the game (webmap.py).
"""
from __future__ import annotations

import json
import time
from collections import deque

from . import protocol as P

PILOT_BURST = 3           # a pilot's chat: lines at once ...
PILOT_RATE = 0.5          # ... then one every 2 s
FEED_KEEP = 40            # lines the website's feed holds
FEED_AGE = 120.0          # s a line stays in the feed
HISTORY_KEEP = 200        # lines the history holds (pilots' and the website's)
HISTORY_AGE = 6 * 3600.0  # s a line stays in it (and it starts empty with the server)
WEB_NAME = "WEB"


def clean(text: str, most: int = P.MAX_CHAT) -> str:
    """Printable ASCII only, runs of spaces made one, trimmed and capped
    at `most`. Empty if nothing is left."""
    kept = "".join(ch if " " <= ch <= "~" else " " for ch in text)
    return " ".join(kept.split())[:most].rstrip()


class Bucket:
    """Token bucket: `burst` at once, refilled at `rate` a second."""

    def __init__(self, burst: float, rate: float, clock=time.monotonic) -> None:
        self.cap, self.rate, self.clock = burst, rate, clock
        self.tokens, self.last = float(burst), clock()

    def take(self) -> bool:
        now = self.clock()
        self.tokens = min(self.cap, self.tokens + (now - self.last) * self.rate)
        self.last = now
        if self.tokens < 1.0:
            return False
        self.tokens -= 1.0
        return True


class ChatFeed:
    """The pilots' latest lines, for the World Map page (bubbles at their
    markers), and the history of everything said (the page's History)."""

    def __init__(self, clock=time.time) -> None:
        self.clock = clock
        self.lines: deque[dict] = deque(maxlen=FEED_KEEP)
        self.history: deque[dict] = deque(maxlen=HISTORY_KEEP)
        self.next_id = 1

    def add(self, sender: str, text: str, web: bool = False) -> None:
        """A line said: a pilot's goes to the feed too, the website's
        (web) only to the history."""
        line = {"id": self.next_id, "t": round(self.clock(), 1), "from": sender, "text": text}
        self.next_id += 1
        self.history.append({**line, "web": web})
        if not web:
            self.lines.append(line)

    def history_body(self, enabled: bool = True) -> bytes:
        """The history (HISTORY_AGE), oldest first."""
        now = self.clock()
        lines = [x for x in self.history if now - x["t"] < HISTORY_AGE]
        return json.dumps({"enabled": enabled, "last": self.next_id - 1, "lines": lines},
                          separators=(",", ":")).encode()

    def body(self, after: int = 0, enabled: bool = True) -> bytes:
        """Lines newer than id `after` (and FEED_AGE), oldest first. `last`
        is the newest id, for the next ?after=."""
        now = self.clock()
        lines = [x for x in self.lines if x["id"] > after and now - x["t"] < FEED_AGE]
        return json.dumps({"enabled": enabled, "last": self.next_id - 1, "lines": lines},
                          separators=(",", ":")).encode()
