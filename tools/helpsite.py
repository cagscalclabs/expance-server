#!/usr/bin/env python3
"""Write the guide (/help) as a site of its own, for GitHub Pages:

    python3 tools/helpsite.py OUT --site https://my.server --host my.server --port 7470

OUT gets index.html, its style and script, and the pictures. The links in it
are relative, so it works under any path; the pages only a running server has
(the map, the PDA, the policies) link to --site. Run it again after the guide
or the game's numbers change.
"""

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from expance_server.web import SiteInfo, load_site            # noqa: E402

# what the guide says of the server it is on -> what it says anywhere else
WORDS = (("straight from this server's game data, so they match what you fly", "straight from the game's own data"),
         ("The world map on this site", "The world map"),
         ("the one on this site", "the one on the game's website"))


def build(site: str, host: str, port: int) -> dict[str, bytes]:
    """File name -> contents."""
    pages = load_site(SiteInfo(game_host=host, game_port=port))
    text = pages["/help"][0].decode()
    for old, new in WORDS:
        if old not in text:
            raise SystemExit(f"helpsite: the guide no longer says {old!r}")
        text = text.replace(old, new)
    files = {"keypad.js": pages["/keypad.js"][0], ".nojekyll": b"",
             "doc.css": pages["/doc.css"][0].replace(b"url(/assets/", b"url(assets/")}

    def link(m: re.Match) -> str:
        attr, url = m.groups()
        if url == "/help":
            return f'{attr}="./"'
        if url.startswith("/assets/"):
            files[url[1:]] = pages[url][0]
            return f'{attr}="{url[1:]}"'
        return f'{attr}="{url[1:] if url[1:] in files else site.rstrip("/") + url}"'

    files["index.html"] = re.sub(r'\b(href|src)="(/[^"]*)"', link, text).encode()
    for name in re.findall(rb"url\((assets/[^)]*)\)", files["doc.css"]):
        files[name.decode()] = pages["/" + name.decode()][0]
    return files


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", type=Path)
    ap.add_argument("--site", required=True, help="address of a server's website")
    ap.add_argument("--host", required=True, help="host name players connect to")
    ap.add_argument("--port", type=int, default=7470)
    a = ap.parse_args()
    files = build(a.site, a.host, a.port)
    for old in (a.out / "assets/help").glob("*.png"):       # (pictures the guide no longer has)
        if f"assets/help/{old.name}" not in files:
            old.unlink()
    for name, data in files.items():
        path = a.out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    print(f"{a.out}: {len(files)} files, {sum(map(len, files.values())) // 1024} KB")


if __name__ == "__main__":
    main()
