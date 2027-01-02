"""The white hole's work: this reality ends and a new one begins.

A month after the Time-shifters are beaten (endgame.py) the server starts again
and calls renew() before it reads anything. The old files go to the archive
(ARCHIVE in the data dir, a folder for each reality), then the world is as on its
first day: the solar system alone, no stations, every pilot with nothing.

What is not of that world stays: who owns which callsign, sign-ins, bans, takedown
strikes, the chat, the messages, the news and the battle films.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import time
from pathlib import Path

from .endgame import WON
from .news import News
from .store import _write

log = logging.getLogger("expance.reality")

ARCHIVE = "realities"
PILOTS, END = "designs.json", "endgame.json"
GONE = ("world.json", "stations.json", "shared.json", "supernovae.json")     # these start afresh
BORN_TEXT = ("The white hole has overwritten reality. The solar system is all there is, and nobody remembers "
             "how it ended. Welcome, pilots. Again.")


def due(data_dir: str | os.PathLike, now: float) -> bool:
    """Has the white hole's time come?"""
    try:
        d = json.loads((Path(data_dir) / END).read_text())
        return d["phase"] == WON and 0 < float(d.get("until", 0.0)) <= now
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError):
        return False                       # (Endgame says what is wrong with it)


def renew(data_dir: str | os.PathLike, clock=time.time) -> bool:
    """Begin a new reality, if it is time. An error stops the start: nothing is
    removed before it is in the archive, and END goes last, so a start that was
    cut short is taken up by the next."""
    if not due(data_dir, clock()):
        return False
    root = Path(data_dir)
    files = [root / n for n in (PILOTS, *GONE, END) if (root / n).is_file()]
    stamp = time.strftime("%Y-%m-%d", time.gmtime(clock()))
    home, n = root / ARCHIVE / stamp, 1
    while home.exists():
        n += 1
        home = root / ARCHIVE / f"{stamp}-{n}"
    part = root / ARCHIVE / ".part"
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir(parents=True)
    for f in files:
        shutil.copy2(f, part / f.name)
    part.rename(home)
    pilots = root / PILOTS
    if pilots.is_file():                   # an account keeps its callsign, and that is all
        old = json.loads(pilots.read_text())
        kept = {k: {"callsign": r["callsign"]} for k, r in old.items() if isinstance(r, dict) and r.get("callsign")}
        _write(pilots, json.dumps(kept, indent=1, sort_keys=True), ".pilots")
        if json.loads(pilots.read_text()) != kept:
            raise OSError(f"could not write {pilots}")
    for name in GONE:
        (root / name).unlink(missing_ok=True)
    News(str(root / "news.json"), clock).post(BORN_TEXT, "map")
    (root / END).unlink()
    log.warning("a new reality: the old one is in %s", home)
    return True


__all__ = ["ARCHIVE", "BORN_TEXT", "due", "renew"]
