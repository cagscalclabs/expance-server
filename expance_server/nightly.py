"""The nightly restart: once a day, at a set local time, the server warns its
pilots, saves and disconnects them, backs up its data (backup.py), renders the
battle films asked for since the last one (battles.FilmMaker.render_queue) and
starts again.

While it works the game port stays open (so a health check passes) and answers
every HELLO with a REJECT that says why, and the website stays up. A failed
backup or film is logged and never keeps the server down.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
import tarfile
import time
from typing import TYPE_CHECKING

from . import backup as BK
from . import protocol as P

if TYPE_CHECKING:                                   # pragma: no cover
    from .session import GameServer

log = logging.getLogger("expance.nightly")

WARNINGS = (10, 5, 1)            # minutes before: pilots are told
FILM_WINDOW = 60 * 60.0          # s of rendering a night; the rest wait for the next one
LOOK_EVERY = 20.0                # s between looks at the clock (it may be set, or DST change)
CLOSED_TEXT = "Nightly restart: back in a few minutes. All is saved."


def parse_at(text: str) -> tuple[int, int] | None:
    """"HH:MM", or "daily" (midnight, as cron's @daily); None for "off"."""
    text = text.strip().lower().lstrip("@")
    if text == "off":
        return None
    if text in ("daily", "midnight"):
        return 0, 0
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if m is None or int(m[1]) > 23 or int(m[2]) > 59:
        raise ValueError(f"{text!r} is not HH:MM, daily or off")
    return int(m[1]), int(m[2])


def next_time(at: tuple[int, int], now: float) -> float:
    """The first unix time after `now` that is `at` on the local clock."""
    day = dt.datetime.fromtimestamp(now).replace(hour=at[0], minute=at[1], second=0,
                                                 microsecond=0)
    while (t := day.timestamp()) <= now:
        day += dt.timedelta(days=1)
    return t


async def wait(server: GameServer, at: tuple[int, int], clock=time.time,
               sleep=asyncio.sleep) -> None:
    """Return when it is time, having warned the pilots on the way."""
    due = next_time(at, clock())
    log.info("nightly restart: next at %s",
             dt.datetime.fromtimestamp(due).astimezone().strftime("%Y-%m-%d %H:%M %Z"))
    left = [m for m in WARNINGS if due - clock() > m * 60]
    while (to_go := due - clock()) > 0:
        if to_go > 25 * 3600:                    # the clock was set back
            due = next_time(at, clock())
            continue
        if left and to_go <= left[0] * 60:
            m = left.pop(0)
            server.broadcast(P.Msg(P.Channel.ALERT, f"Nightly restart in {m} minute"
                                                    f"{'' if m == 1 else 's'}. Your ship is saved."))
        await sleep(min(LOOK_EVERY, to_go, *([to_go - left[0] * 60] if left else [])))


async def work(server: GameServer, backup_dir: str | None, keep: int,
               window: float = FILM_WINDOW) -> None:
    """Close the game, back up, render the films waiting. Never raises (but
    for its own cancellation): the server must come back whatever happens."""
    loop = asyncio.get_running_loop()
    t0 = time.monotonic()
    log.info("nightly restart: closing the game (%d players)", server.player_count())
    try:
        await server.close_game(CLOSED_TEXT)
    except Exception:
        log.exception("nightly restart: closing the game failed")
    if server.data_dir and backup_dir:
        try:
            made = await loop.run_in_executor(None, BK.create, server.data_dir, backup_dir, keep)
            log.info("nightly backup: %s (%d KiB; %d kept)", made, made.stat().st_size >> 10,
                     len(BK.backups(backup_dir)))
        except (OSError, tarfile.TarError) as e:
            log.error("nightly backup FAILED: %s", e)
        except Exception:
            log.exception("nightly backup FAILED")
    else:
        log.info("nightly restart: no backup of its own (no --data-dir or --backup-dir)")
    if server.films is not None:
        try:
            made, waiting = await loop.run_in_executor(None, server.films.render_queue, window)
            log.info("nightly films: %d made, %d left for next time", made, waiting)
        except Exception:
            log.exception("nightly films failed")
    log.info("nightly restart: done in %.0f s, starting again", time.monotonic() - t0)
