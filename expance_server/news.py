"""What happened in the world: the log the pilots' PDA and the RSS feed show
(news.json in the data dir; None: memory only).

Each entry: {"id", "t": unix time, "kind", "text"}. KINDS are what a reader may
sort by. Pilots in the game are told most of it as it happens (Sim.announce).
"""
from __future__ import annotations

import json
import logging
import textwrap
import time
from collections import deque
from pathlib import Path

from .store import _write

log = logging.getLogger("expance.news")

KEEP = 500
KINDS = ("map", "boss", "tech", "invasion", "server", "join")
LINE = 96                      # characters of a MSG that a calculator shows


def lines(text: str) -> list[str]:
    """A text as a calculator can show it."""
    return textwrap.wrap(text, LINE) or [text]


class News:
    def __init__(self, path: str | None = None, clock=time.time) -> None:
        self.path = Path(path) if path else None
        self.clock = clock
        self.items: deque[dict] = deque(maxlen=KEEP)
        self.next_id = 1
        if self.path and self.path.is_file():
            try:
                raw = json.loads(self.path.read_text())
                for x in raw["items"][-KEEP:]:
                    self.items.append({"id": int(x["id"]), "t": float(x["t"]), "kind": str(x["kind"]),
                                       "text": str(x["text"])})
                self.next_id = max([int(raw.get("next", 1))] + [x["id"] + 1 for x in self.items])
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
                log.error("could not read %s: %s. The news starts afresh", self.path, e)

    def post(self, text: str, kind: str) -> dict:
        item = {"id": self.next_id, "t": round(self.clock(), 1), "kind": kind, "text": text}
        self.next_id += 1
        self.items.append(item)
        if self.path:
            _write(self.path, json.dumps({"v": 1, "next": self.next_id, "items": list(self.items)}),
                   ".news-")
        return item

    def since(self, after: int = 0) -> list[dict]:
        """The entries newer than id `after`, oldest first."""
        return [x for x in self.items if x["id"] > after]


__all__ = ["KEEP", "KINDS", "News", "lines"]
