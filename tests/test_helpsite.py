"""tools/helpsite.py: the guide as a site of its own (GitHub Pages)."""

import importlib.util
import re
from pathlib import Path

spec = importlib.util.spec_from_file_location("helpsite", Path(__file__).parent.parent / "tools/helpsite.py")
HS = importlib.util.module_from_spec(spec)
spec.loader.exec_module(HS)


def test_the_guide_stands_alone():
    files = HS.build("https://game.example/", "play.example", 1234)
    page = files["index.html"].decode()
    assert "{{" not in page and "play.example" in page and "1234" in page
    links = re.findall(r'\b(?:href|src)="([^"#]+)', page)
    assert not [u for u in links if u.startswith("/")]                # it may be under any path
    for u in links:
        assert u == "./" or u.startswith("https://") or u in files, u
    assert "https://game.example/map" in links
    assert b"url(/" not in files["doc.css"]
    ids = set(re.findall(r'\bid="([^"]+)"', page))
    assert not {a for a in re.findall(r'href="#([^"]+)"', page)} - ids
