"""Persistent per-pilot records: saved ship design and credits (JSON file,
stdlib only).

Keyed by lower-cased callsign for now. Once players log in through the
cagscalclabs.net OIDC provider, the key becomes the OIDC subject.

Record: {"design": {"frame": .., "slots": [..]} | null, "credits": int}.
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
        raw = self.data.get(name.lower())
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

    def put(self, name: str, design: Design | None = None, credits: int | None = None,
            cargo: dict[int, int] | None = None) -> None:
        rec = dict(self._record(name))
        if design is not None:
            rec["design"] = design.to_json()
        if credits is not None:
            rec["credits"] = int(credits)
        if cargo is not None:
            rec["cargo"] = {str(k): int(v) for k, v in cargo.items() if v > 0}
        self.data[name.lower()] = rec
        self._save()

    def forget(self, name: str) -> None:
        """Drop a pilot's record (design, credits, cargo)."""
        if self.data.pop(name.lower(), None) is not None:
            self._save()

    def _save(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".pilots")
            with os.fdopen(fd, "w") as f:
                json.dump(self.data, f, indent=1, sort_keys=True)
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("could not save %s: %s", self.path, e)


DesignStore = PilotStore      # pre-1.3 name
