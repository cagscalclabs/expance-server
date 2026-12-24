"""Private messages between pilots, and what happened to a pilot's own station:
kept so that whoever is away can read them later, in the game or on the PDA
(pda.py). mail.json in the data dir; None: memory only.

By account key, never by callsign, so a rename changes nothing here. Only on a
server with sign-in: without it anyone could read anyone's.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from .store import _write

log = logging.getLogger("expance.mail")

MAX_TEXT = 128                 # characters of a message
KEEP_DAYS = 30
KEEP_PAIR = 100                # messages kept between two pilots ...
KEEP_PILOT = 400               # ... and of any one pilot
KEEP_ALERTS = 40               # a pilot's station alerts


class Mail:
    """`items`: {"id", "t", "a": sender, "b": recipient, "text", "read"}, oldest
    first. `alerts`: {pilot: [{"id", "t", "text", "tag"}]}. One count of ids
    for both."""

    def __init__(self, path: str | None = None, clock=time.time) -> None:
        self.path = Path(path) if path else None
        self.clock = clock
        self.items: list[dict] = []
        self.alerts: dict[str, list[dict]] = {}
        self.next_id = 1
        if self.path and self.path.is_file():
            try:
                raw = json.loads(self.path.read_text())
                self.items = [{"id": int(x["id"]), "t": float(x["t"]), "a": str(x["a"]), "b": str(x["b"]),
                               "text": str(x["text"]), "read": bool(x["read"])} for x in raw["items"]]
                self.alerts = {str(k): [{"id": int(x["id"]), "t": float(x["t"]), "text": str(x["text"]),
                                         "tag": str(x["tag"])} for x in v]
                               for k, v in raw["alerts"].items()}
                self.next_id = int(raw["next"])
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
                log.error("could not read %s: %s. The mail starts afresh", self.path, e)
                self.items, self.alerts = [], {}
        self._expire()

    def _expire(self) -> None:
        old = self.clock() - KEEP_DAYS * 86400
        self.items = [x for x in self.items if x["t"] > old]
        self.alerts = {k: kept for k, v in self.alerts.items() if (kept := [x for x in v if x["t"] > old])}

    def _save(self) -> None:
        self._expire()
        if self.path:
            _write(self.path, json.dumps({"v": 1, "next": self.next_id, "items": self.items,
                                          "alerts": self.alerts}), ".mail-")

    def _id(self) -> int:
        self.next_id += 1
        return self.next_id - 1

    def _trim(self, most: int, *who: str) -> None:
        """Drop the oldest messages between (or of) these pilots over `most`."""
        mine = [x for x in self.items if all(k in (x["a"], x["b"]) for k in who)]
        if len(mine) > most:
            gone = {x["id"] for x in mine[:-most]}
            self.items = [x for x in self.items if x["id"] not in gone]

    def send(self, a: str, b: str, text: str, read: bool = False) -> dict:
        item = {"id": self._id(), "t": round(self.clock(), 1), "a": a, "b": b,
                "text": text[:MAX_TEXT], "read": read}
        self.items.append(item)
        self._trim(KEEP_PAIR, a, b)
        self._trim(KEEP_PILOT, a)
        self._trim(KEEP_PILOT, b)
        self._save()
        return item

    def alert(self, key: str, text: str, tag: str = "") -> None:
        """About their station. One that starts with `tag` replaces the last
        that did (StationBook.notify)."""
        lst = self.alerts.setdefault(key, [])
        if tag and lst and lst[-1]["text"].startswith(tag):
            lst.pop()
        lst.append({"id": self._id(), "t": round(self.clock(), 1), "text": text, "tag": tag})
        del lst[:-KEEP_ALERTS]
        self._save()

    def of(self, key: str, after: int = 0) -> list[dict]:
        """A pilot's messages, sent and received, newer than id `after`."""
        old = self.clock() - KEEP_DAYS * 86400
        return [x for x in self.items if x["id"] > after and key in (x["a"], x["b"]) and x["t"] > old]

    def alerts_of(self, key: str, after: int = 0) -> list[dict]:
        return [x for x in self.alerts.get(key, ()) if x["id"] > after]

    def unread(self, key: str) -> list[dict]:
        return [x for x in self.of(key) if x["b"] == key and not x["read"]]

    def mark(self, key: str, sender: str | None = None) -> None:
        """The pilot has read what `sender` (None: anyone) wrote to them."""
        self.seen([x for x in self.unread(key) if sender in (None, x["a"])])

    def seen(self, got: list[dict]) -> None:
        for x in got:
            x["read"] = True
        if got:
            self._save()


__all__ = ["KEEP_DAYS", "MAX_TEXT", "Mail"]
