"""Custom-asset takedowns and the repeat-infringer policy.

Custom assets (a player's ship model or texture) are shown to the other
players in the same space while that player is connected. Rights holders
can file a notice through the server's website (see web.py); the operator
reviews it and records a *strike* against the callsign here:

* 1 or more strikes: that callsign's custom assets are no longer shown to
  anyone but the uploader (the takedown).
* REPEAT_INFRINGER strikes or more, or an explicit suspension: the server
  ignores the callsign's asset pack entirely (repeat-infringer policy).

Records live in ``{data_dir}/asset_policy.json`` (lower-cased callsign ->
{"strikes": int, "suspended": bool, "notes": [str]}). The file is re-read
when it changes on disk, so the operator CLI works on a running server:

    python -m expance_server.policy strike NAME --note "notice 2026-12-20/1"
    python -m expance_server.policy list
    python -m expance_server.policy clear NAME

A strike is on a callsign. On a server with sign-in that is one account's, and
its strikes come along when it changes its callsign (rename).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
import time
from pathlib import Path

log = logging.getLogger("expance.policy")

REPEAT_INFRINGER = 3          # strikes before a callsign's uploads are refused
MAX_NOTE = 200


class AssetPolicy:
    def __init__(self, path: str | os.PathLike | None = None) -> None:
        self.path = Path(path) if path else None
        self.data: dict[str, dict] = {}
        self._mtime: float | None = None
        self._checked = 0.0
        self.reload(force=True)

    # ---- file
    def reload(self, force: bool = False) -> None:
        """Re-read the file if it changed (at most once a second)."""
        if not self.path:
            return
        now = time.monotonic()
        if not force and now - self._checked < 1.0:
            return
        self._checked = now
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            if self._mtime is not None:
                self.data, self._mtime = {}, None
            return
        if mtime == self._mtime:
            return
        try:
            raw = json.loads(self.path.read_text())
            self.data = {str(k).lower(): v for k, v in raw.items() if isinstance(v, dict)} \
                if isinstance(raw, dict) else {}
            self._mtime = mtime
        except (OSError, ValueError) as e:
            log.warning("could not read %s: %s (keeping previous policy)", self.path, e)

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".policy")
        with os.fdopen(fd, "w") as f:
            json.dump(self.data, f, indent=1, sort_keys=True)
        os.replace(tmp, self.path)
        self._mtime = self.path.stat().st_mtime

    # ---- queries
    def record(self, name: str) -> dict:
        self.reload()
        rec = self.data.get(name.lower())
        return rec if isinstance(rec, dict) else {}

    def strikes(self, name: str) -> int:
        try:
            return max(0, int(self.record(name).get("strikes", 0)))
        except (TypeError, ValueError):
            return 0

    def suspended(self, name: str) -> bool:
        """Repeat infringer: custom assets refused for this callsign."""
        return bool(self.record(name).get("suspended")) or self.strikes(name) >= REPEAT_INFRINGER

    def shareable(self, name: str) -> bool:
        """May this callsign's custom assets be shown to other players?"""
        return self.strikes(name) == 0 and not self.suspended(name)

    # ---- operator actions
    def strike(self, name: str, note: str = "") -> int:
        rec = dict(self.record(name))
        rec["strikes"] = self.strikes(name) + 1
        if note:
            rec["notes"] = list(rec.get("notes", [])) + [
                f"{time.strftime('%Y-%m-%d')} strike: {note[:MAX_NOTE]}"]
        self.data[name.lower()] = rec
        self.save()
        return rec["strikes"]

    def suspend(self, name: str, note: str = "") -> None:
        rec = dict(self.record(name))
        rec["suspended"] = True
        if note:
            rec["notes"] = list(rec.get("notes", [])) + [
                f"{time.strftime('%Y-%m-%d')} suspended: {note[:MAX_NOTE]}"]
        self.data[name.lower()] = rec
        self.save()

    def rename(self, old: str, new: str) -> None:
        """A pilot has a new callsign: their strikes come along (and join any
        already on it), so that a new name does not shed them."""
        a, b = self.record(old), self.record(new)
        if not a:
            return
        self.data[new.lower()] = {
            "strikes": self.strikes(old) + self.strikes(new),
            "suspended": bool(a.get("suspended") or b.get("suspended")),
            "notes": [*b.get("notes", []), *a.get("notes", []),
                      f"{time.strftime('%Y-%m-%d')} callsign changed: {old} to {new}"]}
        del self.data[old.lower()]
        self.save()

    def clear(self, name: str) -> bool:
        """Remove a record (e.g. after a valid counter-notice)."""
        found = self.data.pop(name.lower(), None) is not None
        if found:
            self.save()
        return found


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m expance_server.policy",
                                description="Custom-asset takedown / repeat-infringer records")
    p.add_argument("--data-dir", default=os.environ.get("EXPANCE_DATA_DIR", "/data"))
    sub = p.add_subparsers(dest="cmd", required=True)
    for cmd in ("strike", "suspend", "clear", "show"):
        sp = sub.add_parser(cmd)
        sp.add_argument("name")
        if cmd in ("strike", "suspend"):
            sp.add_argument("--note", default="")
    sub.add_parser("list")
    a = p.parse_args(argv)
    pol = AssetPolicy(Path(a.data_dir) / "asset_policy.json")
    if a.cmd == "strike":
        n = pol.strike(a.name, a.note)
        state = "uploads refused (repeat infringer)" if pol.suspended(a.name) \
            else "custom assets hidden from other players"
        print(f"{a.name}: {n} strike(s); {state}")
    elif a.cmd == "suspend":
        pol.suspend(a.name, a.note)
        print(f"{a.name}: suspended; uploads refused")
    elif a.cmd == "clear":
        print(f"{a.name}: {'cleared' if pol.clear(a.name) else 'no record'}")
    elif a.cmd == "show":
        print(json.dumps(pol.record(a.name), indent=1))
    else:
        for name, rec in sorted(pol.data.items()):
            print(f"{name:16} strikes={rec.get('strikes', 0)} "
                  f"suspended={bool(rec.get('suspended'))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
