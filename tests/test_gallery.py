"""The home page's gallery from imgs.json (gallery.py, web.Site.home)."""
import json

import pytest

from expance_server import gallery as G
from expance_server import web as W

HOST = "cagscalclabs.net"
LIST = "https://cagscalclabs.net/projects/content/expance/demo/imgs.json"
DIR = "https://cagscalclabs.net/projects/content/expance/demo/"


def parse(doc):
    return G.parse(json.dumps(doc).encode(), LIST, HOST)


def test_both_shapes_and_titles():
    assert parse(["00-combat-demo.png", "01-dogfight_alt.webp"]) == [
        (DIR + "00-combat-demo.png", "Combat demo"), (DIR + "01-dogfight_alt.webp", "Dogfight alt")]
    assert parse({"images": [{"file": "a.png", "title": "  Docking   at Earth "},
                             {"src": "sub/b.gif"}]}) == [
        (DIR + "a.png", "Docking at Earth"), (DIR + "sub/b.gif", "B")]


def test_only_images_on_the_media_host():
    got = parse(["https://evil.example/x.png", "http://cagscalclabs.net/x.png",
                 "https://cagscalclabs.net:8443/x.png", "../../../other/ok.png",
                 "notes.txt", "x.svg", {"title": "no file"}, 7, "/top.jpg"])
    assert got == [("https://cagscalclabs.net/projects/other/ok.png", "Ok"),
                   ("https://cagscalclabs.net/top.jpg", "Top")]


def test_limits_and_bad_lists():
    assert len(parse([f"{i}.png" for i in range(100)])) == G.MAX_IMAGES
    assert len(parse([{"file": "a.png", "title": "x" * 500}])[0][1]) == G.MAX_TITLE
    for bad in (b"not json", b'{"images": 3}', b"[]", b'["x.txt"]'):
        with pytest.raises(ValueError):
            G.parse(bad, LIST, HOST)


def test_a_failed_fetch_keeps_the_last_good_list():
    replies = [json.dumps(["a.png"]).encode(), OSError("down"), b"junk",
               json.dumps(["a.png", "b.png"]).encode()]

    def fetch(url):
        r = replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    g = G.Gallery(LIST, HOST, fetch)
    assert g.refresh() and [t for _, t in g.images] == ["A"]
    assert not g.refresh() and g.failing and len(g.images) == 1
    assert not g.refresh() and len(g.images) == 1
    assert g.refresh() and len(g.images) == 2 and not g.failing


def test_home_page_shows_the_list_escaped_and_falls_back():
    images = []
    s = W.Site(W.SiteInfo(), None, lambda: {}, gallery=lambda: images)
    page = s.handle(W.Request("GET", "/", "", {}, b"", "1.2.3.4")).body.decode()
    assert "Combat demo" in page and "<!--/gallery-->" in page          # the default
    images[:] = [(DIR + "a.png", 'Fight "<b>"'), (DIR + "b.png", "Second")]
    page = s.handle(W.Request("GET", "/", "", {}, b"", "1.2.3.4")).body.decode()
    assert page.count('class="reel-item"') == 2
    assert 'alt="Fight &quot;&lt;b&gt;&quot;"' in page and "<b>" not in page.split("reel-track")[1][:2000]
    assert "Combat demo" not in page.split("reel-track")[1].split("</div>")[0]
    assert s.handle(W.Request("GET", "/", "", {}, b"", "1.2.3.4")).body == page.encode()
