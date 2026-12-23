"""The home page's gallery, from a list kept beside the images.

The screenshots live on the media host (web.MEDIA), not on this server. Next
to them sits ``imgs.json``; the server fetches it every REFRESH seconds
and builds the gallery's reel from it, so a new image shows up on the home
page without touching this server. Two shapes are accepted:

    ["00-combat-demo.png", "01-dogfight.png"]
    {"images": [{"file": "00-combat-demo.png", "title": "Combat demo"},
                {"file": "01-dogfight.png"}]}

``file`` is relative to imgs.json (or a full https URL on the media host);
without a title, one is made from the file name ("01-dogfight.png" ->
"Dogfight"). Images appear in the list's order.

The list is checked before it is used: images must be on the media host
(the page's Content-Security-Policy allows no other), have an image file
extension, and at most MAX_IMAGES are shown. If a fetch fails or the list is
bad, the last good gallery stays; until one has loaded, the page shows its
built-in default (index.html). Nothing from the list reaches the page
unescaped.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import urllib.parse
import urllib.request
from typing import Callable

from . import __version__

log = logging.getLogger("expance.gallery")

REFRESH = 300.0           # s between fetches
TIMEOUT = 10.0            # s for one fetch
MAX_BYTES = 64 * 1024     # the list's size limit
MAX_IMAGES = 40
MAX_TITLE = 60
EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def _title(file: str) -> str:
    """'01-dogfight_alt.png' -> 'Dogfight alt'."""
    stem = urllib.parse.unquote(file.rsplit("/", 1)[-1]).rsplit(".", 1)[0]
    stem = re.sub(r"^\d+[-_ ]*", "", stem)
    words = re.sub(r"[-_]+", " ", stem).strip()
    return (words[:1].upper() + words[1:]) or "Gameplay capture"


def parse(data: bytes, list_url: str, media_host: str) -> list[tuple[str, str]]:
    """imgs.json -> [(image URL, title)]. ValueError if it can't be used."""
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"not JSON: {e}") from None
    items = doc.get("images") if isinstance(doc, dict) else doc
    if not isinstance(items, list):
        raise ValueError('expected a list, or {"images": [...]}')
    out: list[tuple[str, str]] = []
    for it in items:
        if isinstance(it, str):
            file, title = it, ""
        elif isinstance(it, dict) and isinstance(it.get("file", it.get("src")), str):
            file = it.get("file", it.get("src"))
            title = it.get("title") if isinstance(it.get("title"), str) else ""
        else:
            continue                                   # skip what we can't read
        url = urllib.parse.urljoin(list_url, file.strip())
        u = urllib.parse.urlsplit(url)
        if u.scheme != "https" or u.hostname != media_host or u.username or u.port:
            log.warning("gallery: %r is not on %s, skipped", file, media_host)
            continue
        if not u.path.lower().endswith(EXTS):
            log.warning("gallery: %r is not an image file, skipped", file)
            continue
        title = " ".join("".join(ch for ch in title if ch.isprintable()).split())
        out.append((url, (title or _title(u.path))[:MAX_TITLE]))
        if len(out) >= MAX_IMAGES:
            break
    if not out:
        raise ValueError("no usable images")
    return out


def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": f"expance-server/{__version__}",
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:     # noqa: S310 (https, fixed host)
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f"larger than {MAX_BYTES} bytes")
    return data


class Gallery:
    """The newest good list from `url`; `images` is empty until one loads."""

    def __init__(self, url: str, media_host: str,
                 fetch: Callable[[str], bytes] = _fetch) -> None:
        self.url, self.media_host, self.fetch = url, media_host, fetch
        self.images: list[tuple[str, str]] = []
        self.failing = False

    def refresh(self) -> bool:
        """One fetch (blocking: run it in an executor). True if it changed."""
        try:
            images = parse(self.fetch(self.url), self.url, self.media_host)
        except Exception as e:                 # a network error or a bad list
            if not self.failing:               # (once, not every 5 minutes)
                log.warning("gallery: %s: %s (keeping %d images)", self.url, e,
                            len(self.images))
            self.failing = True
            return False
        if self.failing or images != self.images:
            log.info("gallery: %d images from %s", len(images), self.url)
        self.failing = False
        changed, self.images = images != self.images, images
        return changed

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            await loop.run_in_executor(None, self.refresh)
            await asyncio.sleep(REFRESH)
