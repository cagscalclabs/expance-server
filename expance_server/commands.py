"""Chat commands: a pilot's chat line that starts with "/" is a command, and
never reaches the chat. Its answer goes to that pilot alone. They work from the
PDA too (pda.py), where Remote stands in for the pilot's game session.

Everyone has /help, /id, /who, /msg (/m), /r (/reply) and /spar. The rest are for admins: the accounts
listed in --admins (EXPANCE_ADMINS), by account id, which /id tells. A server
without sign-in has no admins, for there anyone can play under any callsign.
COMMANDS (below) is the list; README.md describes them.

What outlasts a restart (bans, IP bans, kicks with a time, mutes) is in
bans.json (Blocks). Every admin command is logged. A private message is logged
without its text.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from . import protocol as P
from .ships import BLUEPRINTS, ITEMS, PARTS, ItemCat, ItemId, cargo_kg
from .endgame import COUNTDOWN_ON, NONE, OPEN, WON
from .galaxy import FINAL_RING, MAX_RINGS
from .growth import size
from .store import ACCOUNT_PREFIX, POINTS, _write, account_key

if TYPE_CHECKING:                                   # pragma: no cover
    from .session import GameServer, Session

log = logging.getLogger("expance.commands")

SERVER_NAME = "SERVER"           # who /say speaks as (no pilot can have this callsign)
PM_MARK = "[PM] "                # before a private message's text
MAX_MINUTES = 10 * 365 * 1440    # the longest time a block takes (0 or none: for good)
MAX_CREDITS = 1_000_000_000      # one /grant
MAX_RESTART = 60                 # minutes
RESTART_WARNINGS = (30, 10, 5, 1)
RESTART_TEXT = "Server restart: back in a minute. All is saved."

# name: (usage, admins only)
COMMANDS: dict[str, tuple[str, bool]] = {
    "help": ("/help", False),
    "id": ("/id", False),
    "who": ("/who", False),
    "msg": ("/msg NAME TEXT", False),
    "m": ("/m NAME TEXT", False),
    "r": ("/r TEXT", False),
    "reply": ("/reply TEXT", False),
    "spar": ("/spar NAME|accept|reject", False),
    "say": ("/say TEXT", True),
    "kick": ("/kick NAME [TIME]", True),
    "ban": ("/ban NAME [TIME]", True),
    "ip-ban": ("/ip-ban NAME [TIME]", True),
    "mute": ("/mute NAME [TIME]", True),
    "unmute": ("/unmute NAME", True),
    "pardon": ("/pardon NAME", True),
    "bans": ("/bans", True),
    "grant": ("/grant NAME credits|material|points|tech ...", True),
    "webchat": ("/webchat on|off|unblock WHO", True),
    "expand": ("/expand [cancel]", True),
    "invasion": ("/invasion [start|open|cancel]", True),
    "vidgennow": ("/vidgennow", True),
    "restart": ("/restart [MINUTES|cancel]", True),
}


class CommandError(Exception):
    """The command was not carried out: why."""


class Target(NamedTuple):
    key: str             # the pilot's record: ACCOUNT_PREFIX + account id
    name: str            # their callsign
    rest: str            # what follows them in the line


# ------------------------------------------------------------------ blocks
def minutes(text: str) -> float | None:
    """A TIME in seconds: "30" or "30m" (minutes), "2h", "7d", "1w"; None
    (for good) if there is none."""
    text = text.strip().lower()
    if text in ("", "perm"):
        return None
    m = re.fullmatch(r"(\d{1,8})([mhdw]?)", text)
    n = int(m[1]) * {"": 1, "m": 1, "h": 60, "d": 1440, "w": 10080}[m[2]] if m else 0
    if not 0 < n <= MAX_MINUTES:
        raise CommandError("TIME is like 30m, 2h or 7d.")
    return n * 60.0


def span(seconds: float | None) -> str:
    if seconds is None:
        return "for good"
    n = max(1, round(seconds / 60))
    for size, unit in ((1440, "day"), (60, "hour")):
        if n >= size and n % size == 0 or n >= 2 * size:
            return f"for {round(n / size)} {unit}{'' if round(n / size) == 1 else 's'}"
    return f"for {n} minute{'' if n == 1 else 's'}"


def network(ip: str) -> str | None:
    """What an IP ban of this address blocks: an IPv4 address, or an IPv6
    /64 (one home has that many). None for an address that is not on the
    internet: that is a proxy or the container's own gateway, and everyone
    who came through it would be blocked."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return None
    a = getattr(a, "ipv4_mapped", None) or a
    if not a.is_global:
        return None
    return str(a) if a.version == 4 else str(ipaddress.ip_network((a, 64), strict=False))


KINDS = ("ban", "kick", "mute", "ip", "web")

LABELS = {"ip": "ip-ban", "web": "web chat block"}


class Blocks:
    """bans.json (None: memory only): {kind: {who: {"until": unix time or
    null (for good), "name", "by", "at"}}}. `who` is a pilot's key, and for
    "ip" a network(), whose record also has the pilot's "key"; for "web" (kept
    out of web chat, webchat.py) a network() too."""

    def __init__(self, path: str | os.PathLike | None = None, clock=time.time) -> None:
        self.path = Path(path) if path else None
        self.clock = clock
        self.data: dict[str, dict[str, dict]] = {k: {} for k in KINDS}
        if self.path and self.path.is_file():
            try:
                raw = json.loads(self.path.read_text())
                for kind in KINDS:
                    self.data[kind] = {str(who): r for who, r in raw.get(kind, {}).items()
                                       if isinstance(r, dict)
                                       and isinstance(r.get("until"), (int, float, type(None)))}
            except (OSError, ValueError, AttributeError) as e:
                # (kept aside: the next ban writes a new file)
                log.error("could not read %s: %s. NO BANS ARE IN FORCE; the file is kept as "
                          "bans.json.bad", self.path, e)
                try:
                    os.replace(self.path, self.path.with_name(self.path.name + ".bad"))
                except OSError:
                    pass

    def get(self, kind: str, who: str | None) -> dict | None:
        """The block in force on `who`, if any."""
        rec = self.data[kind].get(who) if who else None
        if rec is None or rec["until"] is not None and rec["until"] <= self.clock():
            return None
        return rec

    def add(self, kind: str, who: str, seconds: float | None, name: str, by: str,
            **more) -> None:
        now = self.clock()
        self.data[kind][who] = {"until": None if seconds is None else now + seconds,
                                "name": name, "by": by, "at": round(now), **more}
        self._save()

    def lift(self, key: str, kinds=KINDS) -> list[str]:
        """End every block on a pilot; the kinds that were in force."""
        found = []
        for kind in kinds:
            for who in [w for w, r in self.data[kind].items() if key in (w, r.get("key"))]:
                if self.get(kind, who) and kind not in found:
                    found.append(kind)
                del self.data[kind][who]
        self._save()
        return found

    def rename(self, key: str, name: str) -> None:
        """The pilot has a new callsign: /bans shows that."""
        for recs in self.data.values():
            for who, r in recs.items():
                if key in (who, r.get("key")):
                    r["name"] = name
        self._save()

    def refusal(self, key: str) -> str | None:
        """Why this account may not play now, or None."""
        for kind, what in (("ban", "You are banned from this server"), ("kick", "You were kicked")):
            rec = self.get(kind, key)
            if rec is not None:
                return f"{what}{self._left(rec)}."
        return None

    def ip_refusal(self, ip: str) -> str | None:
        rec = self.get("ip", network(ip))
        return None if rec is None else f"Your address is banned from this server{self._left(rec)}."

    def _left(self, rec: dict) -> str:
        return "" if rec["until"] is None else f" ({span(rec['until'] - self.clock())[4:]} left)"

    def listing(self) -> list[str]:
        """"NAME ban 3 days", newest first."""
        got = [(r.get("at", 0), f"{r.get('name', '?')} {LABELS.get(kind, kind)}"
                                f"{self._left(r)}")
               for kind in KINDS for who, r in self.data[kind].items() if self.get(kind, who)]
        return [t for _, t in sorted(got, reverse=True)]

    def _save(self) -> None:
        for kind in KINDS:
            self.data[kind] = {w: r for w, r in self.data[kind].items() if self.get(kind, w)}
        if self.path:
            _write(self.path, json.dumps(self.data, indent=1, sort_keys=True), ".bans")


# ---------------------------------------------------------------- settings
def parse_admins(text: str) -> frozenset[str]:
    """--admins: account ids, separated by commas or spaces, as pilot keys."""
    ids = (x.removeprefix(ACCOUNT_PREFIX) for x in re.split(r"[,\s]+", text))
    return frozenset(account_key(x) for x in ids if x)


# ---------------------------------------------------------------- commands
def _plain(name: str) -> str:
    return " ".join(name.split()).lower()


class Remote:
    """A signed-in pilot who gives a command on the PDA: what `run` needs of a
    Session. `said` is the answer."""

    def __init__(self, key: str, name: str, ip: str) -> None:
        self.key, self.name, self.ip = key, name, ip
        self.peer = f"{ip} (PDA)"
        self.said: list[str] = []

    def send(self, msg) -> None:
        if isinstance(msg, P.Msg):
            self.said.append(msg.text)


class Commands:
    def __init__(self, server: GameServer) -> None:
        self.server = server

    # ---- who
    def is_admin(self, key: str) -> bool:
        return self.server.oidc is not None and key in self.server.admins

    def online(self, key: str) -> Session | None:
        return next((s for s in self.server.playing() if s.key == key), None)

    def _named(self, text: str) -> list[tuple[str, str]]:
        """(key, callsign) of the pilots with this callsign or account id
        (every account that has played has a callsign in the store)."""
        low, store, got = text.lower(), self.server.store, []
        for key in store.data:
            name = store.callsign(key) if key.startswith(ACCOUNT_PREFIX) else None
            if name and (_plain(name) == low
                         or low in (key.lower(), key.removeprefix(ACCOUNT_PREFIX).lower())):
                got.append((key, name))
        return got

    def target(self, args: str, usage: str) -> Target:
        """The pilot an admin command starts with. A callsign may have spaces
        in it, so every way to read the line is tried, and only one may name
        anybody."""
        words = args.split()
        if not words:
            raise CommandError(f"Usage: {usage}")
        got = {Target(key, name, " ".join(words[n:])) for n in range(1, len(words) + 1)
               for key, name in self._named(" ".join(words[:n]))}
        if not got:
            raise CommandError("No pilot has that callsign or id.")
        if len(got) > 1:
            raise CommandError("That could be more than one pilot. Use the account id.")
        return got.pop()

    def _not_admin(self, t: Target) -> None:
        if self.is_admin(t.key):
            raise CommandError(f"{t.name} is an admin.")

    # ---- run
    def run(self, s: Session | Remote, line: str) -> None:
        """A line that starts with "/", from a pilot in the game or on the PDA."""
        verb, _, args = line[1:].partition(" ")
        verb = verb.lower()
        usage, admins = COMMANDS.get(verb, ("", False))
        admin = self.is_admin(s.key)
        if not usage or admins and not admin:
            if admins:
                log.warning("%s: %r tried /%s", s.peer, s.name, verb)
            self.tell(s, "No such command. Try /help.")
            return
        if admins:
            log.info("admin %s (%s): %s", s.name, s.key, line)
        try:
            text = getattr(self, "do_" + verb.replace("-", "_"))(s, args.strip(), usage)
        except CommandError as e:
            text = str(e)
        if admins and text:
            log.info("admin %s: %s", s.name, text)
        if text:
            self.tell(s, text)

    @staticmethod
    def tell(s: Session, text: str) -> None:
        s.send(P.Msg(P.Channel.SYSTEM, text[:P.MAX_STR]))

    # ---- everyone's
    def do_help(self, s: Session, args: str, usage: str) -> str:
        admin = self.is_admin(s.key)
        names = [u if not a else "/" + n for n, (u, a) in COMMANDS.items() if admin or not a]
        if args:                                 # /help kick
            use, admins = COMMANDS.get(args.lower().lstrip("/"), ("", False))
            return use if use and (admin or not admins) else "No such command. Try /help."
        return "  ".join(names)

    def do_id(self, s: Session, args: str, usage: str) -> str:
        if self.server.oidc is None:
            return "This server has no accounts."
        if not args:
            return f"Your account id: {s.key.removeprefix(ACCOUNT_PREFIX)}"
        if not self.is_admin(s.key):
            return "Only your own: /id"
        t = self.target(args, "/id NAME")
        if t.rest:
            raise CommandError("Usage: /id NAME")
        log.info("admin %s (%s): /id %s", s.name, s.key, t.name)
        return f"{t.name}: {t.key.removeprefix(ACCOUNT_PREFIX)}"

    def do_who(self, s: Session, args: str, usage: str) -> str:
        names = sorted((x.name for x in self.server.playing()), key=str.lower)
        text = f"{len(names)}/{self.server.max_players} online: {', '.join(names)}"
        return text if len(text) <= P.MAX_STR else text[:P.MAX_STR - 3] + "..."

    def do_msg(self, s: Session, args: str, usage: str) -> str:
        if self.server.blocks.get("mute", s.key):
            return "You are muted."
        low, srv = args.lower(), self.server
        # with sign-in also to who is away: it is kept for them (mail.py)
        names = {x.key: x.name for x in srv.playing()}
        if srv.oidc is not None:
            names |= {k: n for k in srv.store.data
                      if k.startswith(ACCOUNT_PREFIX) and k not in names and (n := srv.store.callsign(k))}
        # the longest callsign the line starts with ("ACE 2" before "ACE")
        for key, other in sorted(names.items(), key=lambda x: -len(_plain(x[1]))):
            name = _plain(other)
            if low == name or low.startswith(name + " "):
                text = args[len(name):].strip()
                if not text:
                    break
                if key == s.key:
                    return "That is you."
                if srv.oidc is not None:
                    there = srv.private(s.key, key, text)
                    return f"To {other}{'' if there else ' (away: kept for them)'}: {text}"
                recip = self.online(key)
                recip.send(P.Chat(0, s.name, (PM_MARK + text)[:P.MAX_CHAT]))
                recip.last_pm_from = s.name
                log.info("private message %s to %s", s.name, other)
                return f"To {other}: {text}"
        else:
            if args:
                return ("Nobody of that callsign is online." if srv.oidc is None
                        else "Nobody has that callsign.")
        return f"Usage: {usage}"

    def do_m(self, s: Session, args: str, usage: str) -> str:
        return self.do_msg(s, args, "/msg NAME TEXT")

    def do_r(self, s: Session, args: str, usage: str) -> str:
        return self.do_reply(s, args, usage)

    def do_reply(self, s: Session, args: str, usage: str) -> str:
        if not s.last_pm_from:
            return "No message to reply to."
        if not args:
            return f"Usage: {usage}"
        return self.do_msg(s, f"{s.last_pm_from} {args}", "/msg NAME TEXT")

    def do_spar(self, s: Session, args: str, usage: str) -> str:
        """A dogfight that costs nothing (spar.py)."""
        spars, low = self.server.sim.spars, _plain(args)
        me = self.online(s.key)
        if me is None or me.pid not in self.server.sim.ships:
            return "Launch your ship first."
        verb, _, name = low.partition(" ")
        if low in ("reject", "cancel"):
            return spars.reject(me.pid)
        if verb != "accept" and self.server.blocks.get("mute", s.key):
            return "You are muted."
        pilots = {_plain(x.name): x.pid for x in self.server.playing()}
        if low == "accept" or verb == "accept" and name in pilots:
            return spars.accept(me.pid, pilots.get(name))
        if not low:
            return f"Usage: {usage}"
        if low not in pilots:
            return "Nobody of that callsign is online."
        return spars.ask(me.pid, pilots[low])

    # ---- admins'
    def do_say(self, s: Session, args: str, usage: str) -> str:
        if not args:
            raise CommandError(f"Usage: {usage}")
        self.server.broadcast(P.Msg(P.Channel.ALERT, f"{SERVER_NAME}: {args}"))
        self.server.chat_feed.add(SERVER_NAME, args)
        self.server.news.post(args, "server")
        return ""

    def _out(self, who: Session, text: str) -> None:
        who.reject(P.RejectReason.REMOVED, text)
        who.close()

    def do_kick(self, s: Session, args: str, usage: str) -> str:
        t = self.target(args, usage)
        self._not_admin(t)
        who = self.online(t.key)
        if not t.rest:                           # they may come straight back
            if who is None:
                raise CommandError(f"{t.name} is not online.")
            self._out(who, "You were kicked.")
            return f"{t.name} kicked."
        return self._block("kick", s, t, "kicked")

    def do_ban(self, s: Session, args: str, usage: str) -> str:
        t = self.target(args, usage)
        self._not_admin(t)
        return self._block("ban", s, t, "banned")

    def _block(self, kind: str, s: Session, t: Target, done: str) -> str:
        seconds, who = minutes(t.rest), self.online(t.key)
        self.server.blocks.add(kind, t.key, seconds, t.name, s.name)
        if who is not None:
            self._out(who, self.server.blocks.refusal(t.key))
        return f"{t.name} {done} {span(seconds)}."

    def do_ip_ban(self, s: Session, args: str, usage: str) -> str:
        t = self.target(args, usage)
        self._not_admin(t)
        seconds = minutes(t.rest)
        ip = self.server.last_ip.get(t.key)
        if ip is None:
            raise CommandError(f"{t.name} has not been on since the server started: address "
                               "unknown. /ban works.")
        net = network(ip)
        if net is None:
            raise CommandError(f"{t.name} comes from a local address, which others may share. "
                               "/ban works.")
        there = [x for x in self.server.playing() if network(x.ip) == net]
        if network(s.ip) == net or any(self.is_admin(x.key) for x in there):
            raise CommandError(f"An admin is on from the same address as {t.name}. /ban works.")
        self.server.blocks.add("ip", net, seconds, t.name, s.name, key=t.key)
        for x in there:
            self._out(x, self.server.blocks.ip_refusal(x.ip))
        others = sorted(x.name for x in there if x.key != t.key)
        return (f"Address of {t.name} banned {span(seconds)}."
                + (f" Also there: {', '.join(others)}." if others else ""))

    def do_mute(self, s: Session, args: str, usage: str) -> str:
        t = self.target(args, usage)
        self._not_admin(t)
        seconds, who = minutes(t.rest), self.online(t.key)
        self.server.blocks.add("mute", t.key, seconds, t.name, s.name)
        if who is not None:
            self.tell(who, f"You are muted {span(seconds)}.")
        return f"{t.name} muted {span(seconds)}."

    def _lift(self, args: str, usage: str, kinds, none: str) -> str:
        t = self.target(args, usage)
        if t.rest:
            raise CommandError(f"Usage: {usage}")
        found = self.server.blocks.lift(t.key, kinds)
        if not found:
            return f"{t.name} {none}."
        who = self.online(t.key)
        if who is not None and "mute" in found:
            self.tell(who, "You can chat again.")
        return f"{t.name}: {', '.join('ip-ban' if k == 'ip' else k for k in found)} lifted."

    def do_unmute(self, s: Session, args: str, usage: str) -> str:
        return self._lift(args, usage, ("mute",), "is not muted")

    def do_pardon(self, s: Session, args: str, usage: str) -> str:
        return self._lift(args, usage, ("ban", "kick", "ip"), "is not banned")

    def do_bans(self, s: Session, args: str, usage: str) -> str:
        got = self.server.blocks.listing()
        text = ", ".join(got) or "Nobody is banned or muted."
        while len(text) > P.MAX_STR:             # the newest that fit
            got.pop()
            text = ", ".join(got) + ", ..."
        return text

    def do_webchat(self, s: Session, args: str, usage: str) -> str:
        verb, _, who = args.partition(" ")
        if verb.lower() == "unblock" and who.strip():    # a handle or an address, as in /bans
            name = self.server.web_talk.unblock(who.strip())
            if name is None:
                raise CommandError("Nobody like that is blocked. See /bans.")
            return f"{name} may use web chat again."
        if args.lower() not in ("on", "off"):
            raise CommandError(f"Web chat is {'on' if self.server.web_chat else 'off'}. "
                               f"Usage: {usage}")
        self.server.web_chat = args.lower() == "on"
        return f"Web chat is {args.lower()} until the next restart."

    # ---- /grant
    def do_grant(self, s: Session, args: str, usage: str) -> str:
        t = self.target(args, usage)
        kind, _, rest = t.rest.partition(" ")
        kind = kind.lower().rstrip("s")
        how = {"credit": self._credits, "material": self._material, "point": self._points,
               "tech": self._tech}.get(kind)
        if how is None:
            raise CommandError(f"Usage: {usage}")
        what = how(t, rest.split())
        who = self.online(t.key)
        if who is not None:
            who.save_dirty()
            if who is not s:
                self.tell(who, f"From an admin: {what}.")
        return f"{t.name}: {what}."

    @staticmethod
    def _amount(words: list[str], usage: str, most: int, least: int = 1) -> int:
        try:
            n = int(words[-1].replace(",", ""))
        except (IndexError, ValueError):
            raise CommandError(f"Usage: /grant NAME {usage}") from None
        if not least <= n <= most or n == 0:
            raise CommandError(f"AMOUNT is {least:,} to {most:,}, not 0.")
        return n

    def _player(self, t: Target):
        """The pilot in the simulation, or None if they are not online."""
        who = self.online(t.key)
        return self.server.sim.players.get(who.pid) if who is not None else None

    def _credits(self, t: Target, words: list[str]) -> str:
        if len(words) != 1:
            words = []
        n = self._amount(words, "credits AMOUNT", MAX_CREDITS, -MAX_CREDITS)
        st, store = self._player(t), self.server.store
        had = st.credits if st is not None else store.credits(t.key)
        now = min(0xFFFFFFFF, max(0, had + n))
        if st is not None:
            st.credits, st.credits_dirty = now, True
        else:
            store.put(t.key, credits=now)
        return f"{now - had:+,} cr, now {now:,}"

    def _points(self, t: Target, words: list[str]) -> str:
        usage = f"points {'|'.join(POINTS)} AMOUNT"
        kind = words[0].lower() if len(words) == 2 else ""
        if kind not in POINTS:
            raise CommandError(f"Usage: /grant NAME {usage}")
        n = self._amount(words, usage, 1000, -1000)
        st, store = self._player(t), self.server.store
        points = st.points if st is not None else store.points(t.key)
        had = points[kind]
        points[kind] = max(0, had + n)
        if st is not None:
            st.record_dirty = True
        else:
            store.put(t.key, points=points)
        return f"{points[kind] - had:+} {kind}, now {points[kind]}"

    def _material(self, t: Target, words: list[str]) -> str:
        goods = {i.name.lower(): i for i in ITEMS.values() if i.cat == ItemCat.MATERIALS and i.name.endswith(" plate")}
        short = "|".join([*(n.split()[0] for n in goods), "ore"])
        name = " ".join(words[:-1]).lower().removesuffix("s").removesuffix(" plate")
        item = ITEMS[ItemId.ELECTRUM] if name == "ore" else goods.get(name + " plate")
        if item is None:
            raise CommandError(f"Usage: /grant NAME material {short} AMOUNT")
        n = self._amount(words, f"material {short} AMOUNT", 10_000)
        who, sim = self.online(t.key), self.server.sim
        ship = sim.ships.get(who.pid) if who is not None and who.launched else None
        if ship is None or ship.destroyed:
            raise CommandError(f"{t.name} must be flying or docked: it goes in the hold.")
        room = max(0, sim.hold_capacity(ship) - cargo_kg(ship.cargo)) // item.mass_kg
        if n > room:
            raise CommandError(f"{t.name}'s hold has room for {room}.")
        ship.cargo[item.id] = ship.cargo.get(item.id, 0) + n
        sim._cargo_changed(ship)
        return f"+{n} {item.name.lower()}{'' if n == 1 else 's'}"

    def _tech(self, t: Target, words: list[str]) -> str:
        want = " ".join(words).lower()
        part = next((PARTS[p] for p in BLUEPRINTS
                     if want in (str(int(p)), PARTS[p].name.lower())), None)
        if part is None:
            known = ", ".join(f"{int(p)} {PARTS[p].name}" for p in sorted(BLUEPRINTS))
            raise CommandError(f"Usage: /grant NAME tech ID. {known}")
        st, store = self._player(t), self.server.store
        unlocked = st.unlocked if st is not None else store.unlocked(t.key)
        if part.id in unlocked or part.id in self.server.sim.shared.parts:
            raise CommandError(f"{t.name} can build the {part.name} already.")
        unlocked.add(int(part.id))
        if st is not None:
            st.record_dirty = st.catalog_dirty = True
        else:
            store.put(t.key, unlocked=unlocked)
        return f"{part.name} unlocked"

    # ---- /expand
    def do_expand(self, s: Session, args: str, usage: str) -> str:
        w = self.server.growth
        if not self.server.galaxy.single:
            raise CommandError("This world is as big as it gets.")
        if args.lower() == "cancel":
            w.unask()
            return f"The map stays {size(w.rings)} sectors."
        if args:
            raise CommandError(f"Usage: {usage}")
        if not w.ask():
            raise CommandError(f"The map is {size(w.rings)} sectors, the most there is.")
        return f"Ring {w.asked} opens at the next restart: {size(w.asked)} sectors."

    # ---- /invasion
    def do_invasion(self, s: Session, args: str, usage: str) -> str:
        """The end of the map (endgame.py), without its boss."""
        srv, args = self.server, args.lower()
        end = srv.sim.endgame
        if args == "cancel":
            if not end.cancel() and not end.keep(True):
                raise CommandError("No countdown is running.")
            return ""
        if args not in ("", "start", "open"):
            raise CommandError(f"Usage: {usage}")
        if args == "start" and end.keep(False):
            return ""
        if args:
            if end.phase in (OPEN, WON) or args == "start" and end.phase == COUNTDOWN_ON:
                raise CommandError("The invasion is on its way already." if end.phase == COUNTDOWN_ON
                                   else f"Ring {FINAL_RING} is open already.")
            if not srv.galaxy.single or srv.galaxy.rings < MAX_RINGS:
                raise CommandError(f"The map has to reach ring {MAX_RINGS} first.")
            if args == "start":
                end.start(s.name)
            else:
                end.open()
            return ""
        if end.phase == NONE:
            return "No invasion: it begins a week after the Relic's boss falls."
        if end.phase == WON:
            return end.greeting() or "The invasion is beaten. The white hole waits."
        return end.greeting()

    # ---- /vidgennow
    def do_vidgennow(self, s: Session, args: str, usage: str) -> str:
        """The battle films waiting for the nightly restart, now: in the
        background, with the game open."""
        srv, films = self.server, self.server.films
        if args:
            raise CommandError(f"Usage: {usage}")
        if films is None:
            raise CommandError("Battle films are off on this server.")
        n = films.waiting()
        if srv.film_task is not None and not srv.film_task.done():
            raise CommandError(f"Already at it: {n} film{'' if n == 1 else 's'} to go.")
        if not n:
            raise CommandError("No battle films are waiting.")
        if not films.nightly:
            raise CommandError(f"This server films at once: {n} to go.")
        srv.film_task = asyncio.get_running_loop().create_task(self._films(s.key))
        return f"Making {n} battle film{'' if n == 1 else 's'} now. The game stays open."

    async def _films(self, key: str) -> None:
        try:
            made, left = await asyncio.get_running_loop().run_in_executor(
                None, self.server.films.render_now)
        except Exception:
            log.exception("/vidgennow failed")
            return
        text = f"Battle films: {made} made" + (f", {left} still waiting." if left else ".")
        log.info("/vidgennow: %s", text)
        s = self.online(key)                     # (they may have left, or be on the PDA)
        if s is not None:
            self.tell(s, text)

    # ---- /restart
    def do_restart(self, s: Session, args: str, usage: str) -> str:
        srv, args = self.server, args.lower()
        waiting = srv.restart_task is not None and not srv.restart_task.done()
        if args == "cancel":
            if not waiting:
                raise CommandError("No restart is coming.")
            srv.restart_task.cancel()
            srv.broadcast(P.Msg(P.Channel.ALERT, "The restart is cancelled."))
            return ""
        if args and not (args.isdigit() and len(args) < 4 and int(args) <= MAX_RESTART):
            raise CommandError(f"Usage: {usage}, at most {MAX_RESTART}")
        if waiting:
            raise CommandError("A restart is coming already. /restart cancel stops it.")
        srv.restart_task = asyncio.get_running_loop().create_task(
            self._restart(int(args) if args else 1))
        return ""

    async def _restart(self, wait: int) -> None:
        """Warn the pilots, wait, and have __main__ start the server again."""
        for m in (wait, *(w for w in RESTART_WARNINGS if w < wait)):
            if m:
                self.server.broadcast(P.Msg(
                    P.Channel.ALERT, f"Server restart in {m} minute{'' if m == 1 else 's'}. "
                                     "Your ship is saved."))
            await asyncio.sleep((m - max((w for w in RESTART_WARNINGS if w < m), default=0)) * 60)
        self.server.restart_asked.set()
