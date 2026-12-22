"""Session tokens: what signs a calculator in again at once (HELLO), without
the code or a round trip to the provider, also after a server restart (JSON
file in the data dir, stdlib only).

Only SHA-256 hashes of the tokens are stored (a token is 32 random bytes,
so a plain hash is enough): the file alone does not sign anyone in.

Record: {sha256 hex: {"key": account key, "created": unix s, "used": unix s}}.
A token expires once unused for TOKEN_DAYS; an account keeps at most
MAX_PER_ACCOUNT (its least recently used one goes).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import tempfile
import time
from pathlib import Path

from .protocol import SESSION_TOKEN_LEN

log = logging.getLogger("expance.sessions")

TOKEN_DAYS = 7                 # unused this long: the refresh token (or the code) next time
MAX_PER_ACCOUNT = 8
USED_WRITE_S = 3600.0          # refresh "used" on disk at most this often


def _hash(token: bytes) -> str:
    return hashlib.sha256(token).hexdigest()


class SessionStore:
    def __init__(self, path: str | os.PathLike | None = None, clock=time.time) -> None:
        self.path = Path(path) if path else None
        self.clock = clock
        self.data: dict[str, dict] = {}
        if self.path and self.path.is_file():
            try:
                raw = json.loads(self.path.read_text())
                if isinstance(raw, dict):
                    self.data = {h: r for h, r in raw.items()
                                 if isinstance(r, dict) and isinstance(r.get("key"), str)}
            except (OSError, ValueError) as e:
                log.warning("could not read %s: %s (calculators sign in again)", self.path, e)
        self._expire()

    def _expire(self) -> bool:
        cutoff = self.clock() - TOKEN_DAYS * 86400
        old = [h for h, r in self.data.items() if not _num(r.get("used")) > cutoff]
        for h in old:
            del self.data[h]
        return bool(old)

    def issue(self, key: str) -> bytes:
        """A new token for account `key`."""
        token = secrets.token_bytes(SESSION_TOKEN_LEN)
        now = self.clock()
        self._expire()
        mine = sorted((r["used"], h) for h, r in self.data.items() if r["key"] == key)
        for _, h in mine[:max(0, len(mine) - MAX_PER_ACCOUNT + 1)]:
            del self.data[h]
        self.data[_hash(token)] = {"key": key, "created": now, "used": now}
        self._save()
        return token

    def check(self, token: bytes) -> str | None:
        """The account a token signs in, or None (unknown or expired)."""
        if len(token) != SESSION_TOKEN_LEN:
            return None
        rec = self.data.get(_hash(token))
        now = self.clock()
        if rec is None:
            return None
        if not _num(rec.get("used")) > now - TOKEN_DAYS * 86400:
            del self.data[_hash(token)]
            self._save()
            return None
        if now - _num(rec.get("used")) >= USED_WRITE_S:
            rec["used"] = now
            self._save()
        return rec["key"]

    def revoke_account(self, key: str) -> int:
        """Sign every device of an account out. Returns how many."""
        gone = [h for h, r in self.data.items() if r["key"] == key]
        for h in gone:
            del self.data[h]
        if gone:
            self._save()
        return len(gone)

    def _save(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".sessions")
            with os.fdopen(fd, "w") as f:
                json.dump(self.data, f, indent=1, sort_keys=True)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("could not save %s: %s", self.path, e)


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0
