"""Persistent per-pilot records: saved ship design and credits (JSON file,
stdlib only).

Keys: with sign-in (OIDC), ACCOUNT_PREFIX + the provider's subject (exact
case), and the record also holds the account's callsign, which binds it to
that account; without sign-in, the lower-cased callsign.

Record: {"design": {"frame": .., "slots": [..]} | null, "credits": int,
"cargo": {item: count}, "missions": int (patrols flown), "stored": {station
key: {item: count}} (items left at stations), "callsign": str (account
records)}.
Pre-1.3 files stored the design itself as the record; those still load
(with the starting credits).
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path

from .ships import ITEMS, START_CREDITS, Design, DesignError, validate

log = logging.getLogger("expance.store")

ACCOUNT_PREFIX = "acct:"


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

    def stored(self, name: str) -> dict[str, dict[int, int]]:
        """Items the pilot keeps at stations: {station key: {item: count}}."""
        raw = self._record(name).get("stored")
        out: dict[str, dict[int, int]] = {}
        if isinstance(raw, dict):
            for key, items in raw.items():
                if not isinstance(key, str) or not isinstance(items, dict):
                    continue
                got = {}
                for k, v in items.items():
                    try:
                        item, n = int(k), int(v)
                    except (TypeError, ValueError):
                        continue
                    if item in ITEMS and n > 0:
                        got[item] = min(n, 1_000_000)
                if got:
                    out[key] = got
        return out

    def put(self, name: str, design: Design | None = None, credits: int | None = None,
            cargo: dict[int, int] | None = None, missions: int | None = None,
            stored: dict[str, dict[int, int]] | None = None) -> None:
        rec = dict(self._record(name))
        if missions is not None:
            rec["missions"] = int(missions)
        if stored is not None:
            rec["stored"] = {k: {str(i): int(n) for i, n in v.items() if n > 0}
                             for k, v in stored.items() if any(n > 0 for n in v.values())}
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
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".pilots")
            with os.fdopen(fd, "w") as f:
                f.write(json.dumps(self.data, indent=1, sort_keys=True))
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("could not save %s: %s", self.path, e)


DesignStore = PilotStore      # pre-1.3 name
