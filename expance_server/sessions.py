"""Saved sign-ins: what signs a calculator in again without the code, also
after a server restart (JSON file in the data dir, stdlib only).

A saved sign-in is a public ID (8 random bytes) and a secret key (32 random
bytes), both handed to the calculator once, in TOKENS. Later the calculator
names the ID in HELLO and proves it holds the key by answering a CHALLENGE
(protocol.session_proof), so the key never crosses the wire again and a
recorded login cannot be replayed.

To check a proof the server needs the key, but the file alone must not sign
anyone in. So each key is stored masked: key XOR HMAC-SHA256(wrap, "pad" |
ID), where `wrap` is a server secret that is not kept in the data dir (see
GameServer: derived from the sign-in client secret). Without it the stored
value says nothing about the key.

Record: {ID hex: {"key": account key, "sealed": masked key hex,
"created": unix s, "used": unix s}}. A saved sign-in expires once unused
for TOKEN_DAYS; an account keeps at most MAX_PER_ACCOUNT (its least
recently used one goes). Records from before 1.14 (SHA-256 of a token sent
in the clear) are dropped on load: those calculators sign in with the code
once more.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import tempfile
import time
from pathlib import Path

from .protocol import NONCE_LEN, PROOF_LEN, SESSION_ID_LEN, SESSION_KEY_LEN, session_proof

log = logging.getLogger("expance.sessions")

TOKEN_DAYS = 30                # unused this long: the code again
MAX_PER_ACCOUNT = 8
USED_WRITE_S = 3600.0          # update "used" on disk at most this often


def _hex(b: bytes, n: int) -> bool:
    return isinstance(b, str) and len(b) == 2 * n and all(c in "0123456789abcdef" for c in b)


class SessionStore:
    def __init__(self, path: str | os.PathLike | None, wrap: bytes, clock=time.time) -> None:
        if len(wrap) < 16:
            raise ValueError("the session wrap secret must be at least 16 bytes")
        self.path = Path(path) if path else None
        self.wrap = wrap
        self.clock = clock
        self.data: dict[str, dict] = {}
        if self.path and self.path.is_file():
            try:
                raw = json.loads(self.path.read_text())
                if isinstance(raw, dict):
                    self.data = {i: r for i, r in raw.items()
                                 if _hex(i, SESSION_ID_LEN) and isinstance(r, dict)
                                 and isinstance(r.get("key"), str)
                                 and _hex(r.get("sealed"), SESSION_KEY_LEN)}
                    if len(self.data) < len(raw):
                        log.info("%s: dropped %d saved sign-ins from an older server "
                                 "(those calculators sign in with the code once more)",
                                 self.path, len(raw) - len(self.data))
            except (OSError, ValueError) as e:
                log.warning("could not read %s: %s (calculators sign in again)", self.path, e)
        if self._expire():
            self._save()

    # ---- masking
    def _pad(self, sid: bytes) -> bytes:
        return hmac.new(self.wrap, b"pad" + sid, hashlib.sha256).digest()

    def _seal(self, sid: bytes, key: bytes) -> str:
        return bytes(a ^ b for a, b in zip(key, self._pad(sid))).hex()

    def _unseal(self, sid: bytes, sealed: str) -> bytes:
        return bytes(a ^ b for a, b in zip(bytes.fromhex(sealed), self._pad(sid)))

    # ---- records
    def _expire(self) -> bool:
        cutoff = self.clock() - TOKEN_DAYS * 86400
        old = [i for i, r in self.data.items() if not _num(r.get("used")) > cutoff]
        for i in old:
            del self.data[i]
        return bool(old)

    def issue(self, account: str) -> tuple[bytes, bytes]:
        """A new saved sign-in for `account`: (ID, key), for TOKENS."""
        now = self.clock()
        self._expire()
        mine = sorted((r["used"], i) for i, r in self.data.items() if r["key"] == account)
        for _, i in mine[:max(0, len(mine) - MAX_PER_ACCOUNT + 1)]:
            del self.data[i]
        sid = secrets.token_bytes(SESSION_ID_LEN)
        while sid.hex() in self.data:
            sid = secrets.token_bytes(SESSION_ID_LEN)
        key = secrets.token_bytes(SESSION_KEY_LEN)
        self.data[sid.hex()] = {"key": account, "sealed": self._seal(sid, key),
                                "created": now, "used": now}
        self._save()
        return sid, key

    def known(self, sid: bytes) -> bool:
        """Whether `sid` names a live saved sign-in (worth a CHALLENGE)."""
        if len(sid) != SESSION_ID_LEN:
            return False
        rec = self.data.get(sid.hex())
        if rec is None:
            return False
        if not _num(rec.get("used")) > self.clock() - TOKEN_DAYS * 86400:
            del self.data[sid.hex()]
            self._save()
            return False
        return True

    def verify(self, sid: bytes, nonce: bytes, name: str, mac: bytes) -> str | None:
        """The account a PROOF signs in, or None (unknown, expired or wrong).
        A wrong proof does not cancel the saved sign-in: whoever saw the ID
        must not be able to sign its owner out."""
        if len(nonce) != NONCE_LEN or len(mac) != PROOF_LEN or not self.known(sid):
            return None
        rec = self.data[sid.hex()]
        want = session_proof(self._unseal(sid, rec["sealed"]), nonce, sid, name)
        if not hmac.compare_digest(want, mac):
            return None
        now = self.clock()
        if now - _num(rec.get("used")) >= USED_WRITE_S:
            rec["used"] = now
            self._save()
        return rec["key"]

    def revoke_account(self, account: str) -> int:
        """Cancel every saved sign-in of an account. Returns how many."""
        gone = [i for i, r in self.data.items() if r["key"] == account]
        for i in gone:
            del self.data[i]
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


def wrap_secret(client_secret: str) -> bytes:
    """The masking secret, from the sign-in client secret (which never sits in
    the data dir). Rotating the client secret cancels every saved sign-in."""
    return hmac.new(client_secret.encode("utf-8"), b"expance saved sign-in wrap",
                    hashlib.sha256).digest()


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0
