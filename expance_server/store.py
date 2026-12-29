"""Persistent per-pilot records: saved ship design and credits (JSON file,
stdlib only).

Keys: with sign-in (OIDC), ACCOUNT_PREFIX + the provider's subject (exact
case), and the record also holds the account's callsign, which binds it to
that account; without sign-in, the lower-cased callsign.

Record: {"design": {"frame": .., "slots": [..]} | null, "credits": int,
"cargo": {item: count}, "missions": int (patrols flown), "vault": {item:
count} (what they keep in it; before 1.35 "stored", one for each station), "unlocked": [part id] (blueprints
redeemed at the pilot's own station), "blueprints": [part id] (aboard, not redeemed yet),
"kept": [[part, alloy, [[stat, level]]]] (improved modules off the ship: ships.Kept),
"points": {"diplomacy" | "combat" | "stealth": int}, "feats": [str] (what gave a
point that can be earned once only), "treaties": {"x,y": {"boss": str, "back": unix
time}} (whom they have won over: treaty.py), "daily": "YYYY-MM-DD" (the last day they
had the daily pay), "reach": int (the furthest ring they have docked in: advanced.py),
"known": [item id] (goods not sold that they have had aboard: fabricator.py),
"errands": {"now": errands.Errand | null, "day", "had", "intel": the last day they took a mission that pays in intel},
"clues": [int] (the intel they have, by number: clues.py), "wins": {callsign: unix time}
(the pilots they have a point for beating, and since when: pvp.py), "prey": {callsign:
{"at": [unix time], "until": unix time}} (weaker pilots they have hunted: fairplay.py),
"peak": [tech level, unix time] (their strongest ship of late: fairplay.py),
"callsign": str (account records),
"last_pacify_date": "YYYY-MM-DD" (the last day the QTEL hidden pacify was used: transport.py),
"cloak_backtrace_stacks": {attacker_name_lower: stack_count} (QTEL backtrace hits: transport.py),
"offline": [[section, slot, part id]] (the modules they have switched off: workshop.py)}.
Pre-1.3 files stored the design itself as the record; those still load
(with the starting credits).
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from pathlib import Path

from .protocol import GALAXY_SIZE
from .ships import BLUEPRINTS, ITEMS, KEPT_MAX, PERSONAL, START_CREDITS, Kept, Design, DesignError, validate

log = logging.getLogger("expance.store")

ACCOUNT_PREFIX = "acct:"
POINTS = ("diplomacy", "combat", "stealth")      # what a pilot is known for


def account_key(subject: str) -> str:
    return ACCOUNT_PREFIX + subject


def _key(name: str) -> str:
    return name if name.startswith(ACCOUNT_PREFIX) else name.lower()


class PilotStore:
    def __init__(self, path: str | os.PathLike | None = None) -> None:
        self.path = Path(path) if path else None
        self.data: dict[str, dict] = {}
        if self.path and self.path.is_file():
            try:
                self.data = json.loads(self.path.read_text())
            except (OSError, ValueError) as e:
                log.warning("could not read %s: %s (starting empty)", self.path, e)

    def _record(self, name: str) -> dict:
        raw = self.data.get(_key(name))
        if not isinstance(raw, dict):
            return {"design": None, "credits": START_CREDITS}
        if "design" not in raw and "frame" in raw:          # pre-1.3 record
            return {"design": raw, "credits": START_CREDITS}
        return raw

    def get(self, name: str) -> Design | None:
        raw = self._record(name).get("design")
        if raw is None:
            return None
        try:
            d = Design.from_json(raw)
            validate(d)
            return d
        except (KeyError, TypeError, ValueError, DesignError):
            return None      # stale design (catalog changed): back to the shipyard

    def credits(self, name: str) -> int:
        try:
            return max(0, int(self._record(name).get("credits", START_CREDITS)))
        except (TypeError, ValueError):
            return START_CREDITS

    def errands(self, name: str) -> dict:
        """The pilot's planet mission and those they have had today (Sim.errands_saved)."""
        raw = self._record(name).get("errands")
        return raw if isinstance(raw, dict) else {}

    def daily(self, name: str) -> str:
        """The last day ("YYYY-MM-DD") the pilot had the daily pay, or ""."""
        raw = self._record(name).get("daily")
        return raw if isinstance(raw, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", raw) else ""

    def last_pacify_date(self, name: str) -> str:
        """The last day this pilot used the hidden QTEL pacify action, or ""."""
        raw = self._record(name).get("last_pacify_date")
        return raw if isinstance(raw, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", raw) else ""

    def cloak_backtrace_stacks(self, name: str) -> dict[str, int]:
        """Backtrace stack counts: {attacker_name_lower: stack_count (1-3)}."""
        raw = self._record(name).get("cloak_backtrace_stacks")
        if not isinstance(raw, dict):
            return {}
        return {k: min(3, max(1, int(v))) for k, v in raw.items()
                if isinstance(k, str) and isinstance(v, int)}

    def offline_slots(self, name: str) -> dict[tuple[int, int], int]:
        """The modules the pilot has switched off: {(section, slot): part}."""
        raw = self._record(name).get("offline")
        return {(e[0], e[1]): e[2] for e in raw if isinstance(e, list) and len(e) == 3
                and all(type(v) is int and 0 <= v <= 0xFF for v in e)} if isinstance(raw, list) else {}

    def cargo(self, name: str) -> dict[int, int]:
        """Items in the pilot's hold: {item id: count} (unknown items dropped)."""
        raw = self._record(name).get("cargo")
        out: dict[int, int] = {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                try:
                    item, n = int(k), int(v)
                except (TypeError, ValueError):
                    continue
                if item in ITEMS and 0 < n <= 0xFFFF:
                    out[item] = n
        return out

    def missions(self, name: str) -> int:
        """Patrols the pilot has flown."""
        try:
            return max(0, int(self._record(name).get("missions", 0)))
        except (TypeError, ValueError):
            return 0

    def vault(self, name: str) -> dict[int, int]:
        """What the pilot keeps in their vault: {item: count}. Before 1.35 every
        station had a storage of its own ("stored"): those are added up here."""
        rec = self._record(name)
        old = rec.get("stored")
        out: dict[int, int] = {}
        for items in [rec.get("vault"), *(old.values() if isinstance(old, dict) else ())]:
            for k, v in (items.items() if isinstance(items, dict) else ()):
                try:
                    item, n = int(k), int(v)
                except (TypeError, ValueError):
                    continue
                if item in ITEMS and n > 0:
                    out[item] = min(out.get(item, 0) + n, 1_000_000)
        return out

    def _parts(self, name: str, field: str) -> set[int]:
        raw = self._record(name).get(field)
        return {int(p) for p in raw if isinstance(p, int) and p in BLUEPRINTS} \
            if isinstance(raw, list) else set()

    def unlocked(self, name: str) -> set[int]:
        """Blueprint parts the pilot has redeemed for themself alone (those
        shared with everyone are in SharedBook)."""
        return self._parts(name, "unlocked")

    def blueprints(self, name: str) -> set[int]:
        """Blueprints aboard the pilot's ship, not brought home yet."""
        return self._parts(name, "blueprints")

    def points(self, name: str) -> dict[str, int]:
        """The pilot's points, by kind (POINTS)."""
        raw = self._record(name).get("points")
        raw = raw if isinstance(raw, dict) else {}
        return {k: v if isinstance(v := raw.get(k), int) and v > 0 else 0 for k in POINTS}

    def advanced(self, name: str) -> dict[str, int]:
        """Advanced Defense / Combat ranks unlocked (advanced.py)."""
        from .advanced import clean
        return clean(self._record(name).get("advanced"))

    def charted(self, name: str) -> set[tuple[int, int]]:
        """The sectors the pilot has been in (sensors.py)."""
        raw = self._record(name).get("charted")
        return {(c[0], c[1]) for c in raw if isinstance(c, list) and len(c) == 2
                and all(type(v) is int and 0 <= v < GALAXY_SIZE for v in c)} if isinstance(raw, list) else set()

    def kept(self, name: str) -> tuple[Kept, ...]:
        """Alloys and upgrades of the pilot's modules that are off the ship."""
        raw = self._record(name).get("kept")
        got = [Kept.from_json(k) for k in raw[:KEPT_MAX]] if isinstance(raw, list) else []
        return tuple(k for k in got if k is not None)

    def feats(self, name: str) -> set[str]:
        """What has given the pilot a point and never will again."""
        raw = self._record(name).get("feats")
        return {f for f in raw if isinstance(f, str)} if isinstance(raw, list) else set()

    def reach(self, name: str) -> int:
        """The furthest ring the pilot has docked in (advanced.reached)."""
        v = self._record(name).get("reach")
        return v if type(v) is int and 0 <= v < GALAXY_SIZE else 0

    def known(self, name: str) -> set[int]:
        """The goods no station sells that the pilot has had (fabricator.learn)."""
        raw = self._record(name).get("known")
        return {i for i in raw if type(i) is int and i in ITEMS} if isinstance(raw, list) else set()

    def clues(self, name: str) -> list[int]:
        """The intel the pilot has, by number, the oldest first (clues.py)."""
        from .clues import clean
        return clean(self._record(name).get("clues"))

    def wins(self, name: str) -> dict[str, float]:
        """The pilots this one has a point for beating, and when they got it (pvp.py)."""
        raw = self._record(name).get("wins")
        return {k: float(v) for k, v in raw.items() if type(v) in (int, float) and v == v} \
            if isinstance(raw, dict) else {}

    def prey(self, name: str) -> dict[str, dict]:
        """The weaker pilots this one has hunted (fairplay.py)."""
        from .fairplay import clean
        return clean(self._record(name).get("prey"))

    def peak(self, name: str) -> tuple[float, float]:
        """How strong the pilot's strongest ship of late is, and when they last flew it."""
        from .fairplay import clean_peak
        return clean_peak(self._record(name).get("peak"))

    def rename_beaten(self, old: str, new: str) -> None:
        """A pilot has a new callsign: it makes them nobody new to beat, or to hunt."""
        for rec in self.data.values():
            for had in (rec.get("wins"), rec.get("prey")) if isinstance(rec, dict) else ():
                if isinstance(had, dict) and old.lower() in had:
                    had[new.lower()] = had.pop(old.lower())
        self._save()

    def treaties(self, name: str) -> dict[str, dict]:
        """Whom the pilot has won over (treaty.py): {sector: {"boss", "back"}}."""
        raw = self._record(name).get("treaties")
        out: dict[str, dict] = {}
        for k, v in raw.items() if isinstance(raw, dict) else ():
            if re.fullmatch(r"\d{1,3},\d{1,3}", k) and isinstance(v, dict) \
                    and v.get("boss") in ("champion", "corona", "relic", "void", "magnetar", "singularity"):
                back = v.get("back", 0.0)
                out[k] = {"boss": v["boss"], "back": float(back) if isinstance(back, (int, float)) else 0.0}
        return out

    def put(self, name: str, design: Design | None = None, credits: int | None = None,
            cargo: dict[int, int] | None = None, missions: int | None = None,
            vault: dict[int, int] | None = None, unlocked=None,
            blueprints=None, points: dict[str, int] | None = None, feats=None,
            ship: dict | None | bool = False, kept=None, advanced=None, charted=None,
            treaties: dict[str, dict] | None = None, daily: str | None = None,
            errands: dict | None = None, reach: int | None = None, known=None, clues=None, wins=None,
            prey=None, peak=None, last_pacify_date: str | None = None,
            cloak_backtrace_stacks: dict[str, int] | None = None,
            offline_slots: dict[tuple[int, int], int] | None = None) -> None:
        """Save what is given, in one write. `ship`: as put_ship() (False:
        leave it as it is)."""
        rec = dict(self._record(name))
        if ship is None:
            rec.pop("ship", None)
        elif ship is not False:
            rec["ship"] = ship
        if daily is not None:
            rec["daily"] = daily
        if last_pacify_date is not None:
            rec["last_pacify_date"] = last_pacify_date
        if cloak_backtrace_stacks is not None:
            rec["cloak_backtrace_stacks"] = {k: min(3, max(1, int(v)))
                                              for k, v in cloak_backtrace_stacks.items() if v > 0}
        if offline_slots is not None:
            rec["offline"] = sorted([int(sec), int(slot), int(part)] for (sec, slot), part in offline_slots.items())
        if reach is not None:
            rec["reach"] = int(reach)
        if known is not None:
            rec["known"] = sorted(int(i) for i in known)
        if prey is not None:
            rec["prey"] = {k: {"at": [round(t) for t in v["at"]], "until": round(v["until"])} for k, v in prey.items()}
        if peak is not None:
            rec["peak"] = [round(peak[0], 3), round(peak[1])]
        if wins is not None:
            rec["wins"] = {k: round(v) for k, v in wins.items()}
        if clues is not None:
            rec["clues"] = [int(c) for c in clues]
        if errands is not None:
            rec["errands"] = errands
        if points is not None:
            rec["points"] = {k: int(points.get(k, 0)) for k in POINTS}
        if feats is not None:
            rec["feats"] = sorted(feats)
        if advanced is not None:
            rec["advanced"] = {k: int(v) for k, v in sorted(advanced.items())}
        if treaties is not None:
            rec["treaties"] = {k: dict(v) for k, v in sorted(treaties.items())}
        if charted is not None:
            rec["charted"] = sorted([sx, sy] for sx, sy in charted)
        if kept is not None:
            rec["kept"] = [k.to_json() for k in kept]
        for field, parts in (("unlocked", unlocked), ("blueprints", blueprints)):
            if parts is not None:
                rec[field] = sorted(int(p) for p in parts)
        if missions is not None:
            rec["missions"] = int(missions)
        if vault is not None:
            rec["vault"] = {str(i): int(n) for i, n in vault.items() if n > 0}
            rec.pop("stored", None)
        if design is not None:
            rec["design"] = design.to_json()
        if credits is not None:
            rec["credits"] = int(credits)
        if cargo is not None:
            rec["cargo"] = {str(k): int(v) for k, v in cargo.items() if v > 0}
        self.data[_key(name)] = rec
        self._save()

    def ship(self, name: str) -> dict | None:
        """The pilot's ship as they left it (Sim.ship_state), or None."""
        raw = self._record(name).get("ship")
        return raw if isinstance(raw, dict) else None

    def put_ship(self, name: str, state: dict | None) -> None:
        """Save (or, None, drop) the ship's state; no write if unchanged."""
        rec = dict(self._record(name))
        if rec.get("ship") == state:
            return
        if state is None:
            rec.pop("ship", None)
        else:
            rec["ship"] = state
        self.data[_key(name)] = rec
        self._save()

    def forget(self, name: str) -> None:
        """Drop a pilot's record (design, credits, cargo). An account keeps
        its callsign."""
        key = _key(name)
        rec = self.data.pop(key, None)
        if isinstance(rec, dict) and rec.get("callsign"):
            self.data[key] = {"callsign": rec["callsign"]}
        if rec is not None:
            self._save()

    # ---- callsigns bound to accounts
    def callsign(self, key: str) -> str | None:
        """The callsign an account plays as, if it has claimed one."""
        raw = self.data.get(_key(key))
        cs = raw.get("callsign") if isinstance(raw, dict) else None
        return cs if isinstance(cs, str) and cs else None

    def callsign_owner(self, name: str) -> str | None:
        """The account key that owns this callsign, if any."""
        low = name.lower()
        for key, raw in self.data.items():
            if (key.startswith(ACCOUNT_PREFIX) and isinstance(raw, dict)
                    and str(raw.get("callsign", "")).lower() == low):
                return key
        return None

    def claim(self, key: str, name: str) -> None:
        """Bind a callsign to an account (first come, first served)."""
        rec = dict(self._record(key))
        rec["callsign"] = name
        self.data[_key(key)] = rec
        self._save()

    def _save(self) -> None:
        if self.path:
            _write(self.path, json.dumps(self.data, indent=1, sort_keys=True), ".pilots")


def _write(path: Path, body: str, prefix: str) -> None:
    """Replace a file whole, or leave it as it was."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=prefix)
        with os.fdopen(fd, "w") as f:
            f.write(body)
        os.replace(tmp, path)
    except OSError as e:
        log.warning("could not save %s: %s", path, e)


class SharedBook:
    """What pilots have done for the whole server (shared.json; None: memory
    only): {"parts": {part id: callsign} (blueprints shared at a Waypoint, and
    by whom), "owed": {callsign: [feat]} (points earned while signed off)}."""

    def __init__(self, path: str | os.PathLike | None = None) -> None:
        self.path = Path(path) if path else None
        self.parts: dict[int, str] = {}
        self.owed: dict[str, list[str]] = {}
        if self.path and self.path.is_file():
            try:
                raw = json.loads(self.path.read_text())
                self.parts = {int(k): str(v) for k, v in raw.get("parts", {}).items()
                              if k.isdigit() and int(k) in BLUEPRINTS - PERSONAL}
                self.owed = {str(k): [f for f in v if isinstance(f, str)]
                             for k, v in raw.get("owed", {}).items() if isinstance(v, list)}
            except (OSError, ValueError, AttributeError) as e:
                log.warning("could not read %s: %s (nothing shared)", self.path, e)

    def share(self, part: int, who: str) -> None:
        self.parts[int(part)] = who
        self._save()

    def owe(self, name: str, feat: str) -> None:
        lst = self.owed.setdefault(name.lower(), [])
        if feat not in lst:
            lst.append(feat)
            self._save()

    def rename(self, old: str, new: str) -> None:
        """A pilot has a new callsign (GameServer.rename)."""
        low = old.lower()
        self.parts = {p: new if who.lower() == low else who for p, who in self.parts.items()}
        owed = self.owed.pop(low, None)
        self.owed.pop(new.lower(), None)             # (for whoever had it before)
        if owed:
            self.owed[new.lower()] = owed
        self._save()

    def take_owed(self, name: str) -> list[str]:
        lst = self.owed.pop(name.lower(), [])
        if lst:
            self._save()
        return lst

    def _save(self) -> None:
        if self.path:
            _write(self.path, json.dumps({"parts": self.parts, "owed": self.owed}), ".shared")


DesignStore = PilotStore      # pre-1.3 name
