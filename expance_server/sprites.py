"""Per-client sprite cache: the server's mirror of the calculator's sprite
pool (PROTOCOL.md "Sprites").

The server owns the pool layout. It decides which slot holds what and
where its bytes live, and streams SPRITE chunks before the VIEW that uses
them. A sprite is looked up by a content key; on a miss it is rendered,
encoded and sent, within a per-VIEW byte budget. Over budget, an object
keeps showing the last sprite it had (slightly stale beats missing), and
failing that the caller draws its primitive fallback.

Stable sprites (stars, planets, nebulae: their look depends only on size)
carry the CACHE flag. They are evicted only after every unflagged one, so
the calculator keeps redrawing them from its pool while the network
carries only the changing ones.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Callable, Hashable

from . import protocol as P
from .raster import Sprite4

SPRITE_BYTES_PER_VIEW = 2400   # new sprite data per VIEW (~38 KB/s at 16 VIEWs a second)
MAX_SPRITE_BYTES = 7000        # one sprite, at most (sent alone if needed)


@dataclass
class Entry:
    slot: int
    base: int
    length: int
    dx: int                    # top-left relative to the anchor point
    dy: int
    key: Hashable
    digest: bytes
    cache: bool
    last_used: int


@dataclass(frozen=True)
class Placed:
    slot: int
    x: int
    y: int


class SpriteCache:
    def __init__(self, budget: int = SPRITE_BYTES_PER_VIEW) -> None:
        self.budget = budget
        self.entries: dict[int, Entry] = {}
        self.by_key: dict[Hashable, int] = {}
        self.by_digest: dict[bytes, int] = {}
        self.by_obj: dict[Hashable, int] = {}
        # slot -> the keys and objects naming it, so an eviction need not
        # scan by_key / by_obj (which only grow with the objects seen)
        self.keys_of: dict[int, set[Hashable]] = {}
        self.objs_of: dict[int, set[Hashable]] = {}
        self.frame = 0
        self.sent = 0
        self.used: set[int] = set()
        self.out: list[P.Message] = []
        self.stats = {"hits": 0, "sent": 0, "stale": 0, "miss": 0, "bytes": 0}

    # ------------------------------------------------------------ frames
    def begin_view(self) -> None:
        self.frame += 1
        self.sent = 0
        self.used = set()

    def take_messages(self) -> list[P.Message]:
        out, self.out = self.out, []
        return out

    # ------------------------------------------------------------ lookup
    def place(self, obj: Hashable, key: Hashable, anchor: tuple[int, int],
              render: Callable[[], Sprite4 | None], cache: bool = False) -> Placed | None:
        """Where to draw object `obj` whose look is `key`, anchored at the
        screen point `anchor`. `render` makes the image (screen-positioned
        for this anchor) on a miss."""
        ax, ay = anchor
        slot = self.by_key.get(key)
        if slot is not None:
            self.stats["hits"] += 1
            return self._use(obj, slot, ax, ay)
        if self.sent < self.budget:
            img = render()
            if img is None:
                return None
            if img.nib.shape[0] > P.MAX_SPRITE_DIM or img.nib.shape[1] > P.MAX_SPRITE_DIM:
                return self._stale(obj, ax, ay)
            data = img.encode()
            digest = hashlib.blake2b(data + bytes((img.scale_log2,
                                                   *img.nib.shape)), digest_size=12).digest()
            dx, dy = img.x0 - ax, img.y0 - ay
            same = self.by_digest.get(digest)
            if same is not None and (self.entries[same].dx, self.entries[same].dy) == (dx, dy):
                self.by_key[key] = same
                self.keys_of[same].add(key)
                self.stats["hits"] += 1
                return self._use(obj, same, ax, ay)
            fits = len(data) <= MAX_SPRITE_BYTES and (
                self.sent + len(data) <= self.budget or self.sent == 0)
            if fits:
                slot = self._store(key, digest, data, img, dx, dy, cache,
                                   keep=self.by_obj.get(obj))
                if slot is not None:
                    self.stats["sent"] += 1
                    return self._use(obj, slot, ax, ay)
        return self._stale(obj, ax, ay)

    def _use(self, obj: Hashable, slot: int, ax: int, ay: int) -> Placed:
        e = self.entries[slot]
        e.last_used = self.frame
        self.used.add(slot)
        old = self.by_obj.get(obj)
        if old != slot:
            if old is not None:
                self.objs_of.get(old, set()).discard(obj)
            self.by_obj[obj] = slot
            self.objs_of.setdefault(slot, set()).add(obj)
        return Placed(slot, ax + e.dx, ay + e.dy)

    def _stale(self, obj: Hashable, ax: int, ay: int) -> Placed | None:
        slot = self.by_obj.get(obj)
        if slot is None or slot not in self.entries:
            self.stats["miss"] += 1
            return None
        self.stats["stale"] += 1
        return self._use(obj, slot, ax, ay)

    # ------------------------------------------------------------ pool
    def _store(self, key, digest, data: bytes, img: Sprite4, dx: int, dy: int,
               cache: bool, keep: int | None = None) -> int | None:
        """Upload a new sprite. `keep` (the object's current sprite) is never
        evicted for it, and nothing is evicted unless the upload will fit, so
        a failed upload still leaves the stale sprite to show."""
        guard = keep is not None and keep in self.entries and keep not in self.used
        if guard:
            self.used.add(keep)
        try:
            if self._plan(len(data)) is None:
                return None
            slot = self._free_slot()
            if slot is None:
                return None
            base = self._alloc(len(data), slot)
            if base is None:
                return None
        finally:
            if guard:
                self.used.discard(keep)
        h, w = img.nib.shape
        flags = (P.SPRITE_CACHE if cache else 0) | (img.scale_log2 << P.SPRITE_SCALE_SHIFT)
        self.out.extend(P.Sprite.chunks(slot, flags, w, h, base, data))
        self.entries[slot] = Entry(slot, base, len(data), dx, dy, key, digest, cache, self.frame)
        self.by_key[key] = slot
        self.keys_of[slot] = {key}
        self.by_digest[digest] = slot
        self.sent += len(data)
        self.stats["bytes"] += len(data)
        return slot

    def _victims(self) -> list[Entry]:
        """Evictable entries, best victim first: unflagged before cached,
        least recently used first. Nothing this VIEW uses."""
        c = [e for e in self.entries.values() if e.slot not in self.used]
        c.sort(key=lambda e: (e.cache, e.last_used))
        return c

    def _evict(self, e: Entry) -> None:
        del self.entries[e.slot]
        for k in self.keys_of.pop(e.slot, ()):
            if self.by_key.get(k) == e.slot:
                del self.by_key[k]
        for o in self.objs_of.pop(e.slot, ()):
            if self.by_obj.get(o) == e.slot:
                del self.by_obj[o]
        if self.by_digest.get(e.digest) == e.slot:
            del self.by_digest[e.digest]

    def _free_slot(self) -> int | None:
        for s in range(P.SPRITE_SLOTS):
            if s not in self.entries:
                return s
        v = self._victims()
        if not v:
            return None
        self._evict(v[0])
        return v[0].slot

    def _gap(self, n: int) -> int | None:
        pos = 0
        for e in sorted(self.entries.values(), key=lambda e: e.base):
            if e.base - pos >= n:
                return pos
            pos = max(pos, e.base + e.length)
        return pos if P.SPRITE_POOL - pos >= n else None

    def _plan(self, n: int) -> int | None:
        """Dry run: how many victims an n-byte upload needs (one slot and a
        gap), or None if it cannot fit even after evicting every victim."""
        entries = dict(self.entries)
        victims = self._victims()
        evicted = 0

        def gap() -> bool:
            pos = 0
            for e in sorted(entries.values(), key=lambda e: e.base):
                if e.base - pos >= n:
                    return True
                pos = max(pos, e.base + e.length)
            return P.SPRITE_POOL - pos >= n

        while len(entries) >= P.SPRITE_SLOTS or not gap():
            if not victims:
                return None
            del entries[victims.pop(0).slot]
            evicted += 1
        return evicted

    def _alloc(self, n: int, slot: int) -> int | None:
        base = self._gap(n)
        victims = self._victims()
        while base is None and victims:
            self._evict(victims.pop(0))
            base = self._gap(n)
        return base
