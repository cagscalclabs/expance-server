import asyncio
import json
import urllib.parse

import pytest

from expance_server import web as W


def site(tmp_path=None, **kw):
    return W.Site(W.SiteInfo(**kw), str(tmp_path) if tmp_path else None,
                  lambda: {"players": 3, "max_players": 16})


def get(s, path, method="GET"):
    path, _, query = path.partition("?")
    return s.handle(W.Request(method, path, query, {}, b"", "1.2.3.4"))


def post(s, form, ip="1.2.3.4", ctype="application/x-www-form-urlencoded"):
    body = urllib.parse.urlencode(form).encode()
    return s.handle(W.Request("POST", "/contact", "", {"content-type": ctype}, body, ip))


TAKEDOWN = {"kind": "takedown", "name": "Pat Doe", "email": "pat@example.org",
            "phone": "555-0100", "address": "1 Main St", "work": "My ship design",
            "callsign": "Ace", "material": "Seen 2026-12-20 18:00 UTC",
            "signature": "Pat Doe", "good_faith": "yes", "accurate": "yes"}


def test_pages_and_headers():
    s = site(operator="Ops <b>")
    for path in ("/", "/assets", "/dmca", "/contact", "/style.css", "/robots.txt"):
        r = get(s, path)
        assert r.status == 200, path
    home = get(s, "/").body.decode()
    assert "3</b> / 16" in home and "Ops &lt;b&gt;" in home
    pol = get(s, "/assets").body.decode()
    assert "User-Generated Content and Intellectual Property" in pol
    assert "Public recordings" in pol and "512(c)(3)" in pol
    assert get(s, "/nope").status == 404
    raw = get(s, "/").encode().decode("utf-8")
    assert "Content-Security-Policy: default-src 'none'" in raw and "Connection: close" in raw
    head = get(s, "/", "HEAD").encode(head_only=True)
    assert head.endswith(b"\r\n\r\n") and b"<html" not in head


def test_dmca_agent_is_escaped():
    pol = get(site(dmca_agent="A <script>|B St"), "/assets").body.decode()
    assert "A &lt;script&gt;<br>B St" in pol and "<script>" not in pol


def test_valid_takedown_is_stored(tmp_path):
    s = site(tmp_path)
    r = post(s, TAKEDOWN)
    assert r.status == 200 and b"Your reference is" in r.body
    rec = json.loads((tmp_path / "notices.jsonl").read_text().splitlines()[0])
    assert rec["kind"] == "takedown" and rec["callsign"] == "Ace" and rec["ip"] == "1.2.3.4"
    assert "penalty of perjury" in rec["accurate"]


def test_incomplete_notice_is_refused_and_echo_escaped():
    s = site()
    form = dict(TAKEDOWN, accurate="", work="<img src=x onerror=alert(1)>", signature="Other")
    r = post(s, form)
    page = r.body.decode()
    assert r.status == 400 and "Required statement" in page and "signature must match" in page
    assert "<img src=x" not in page and "&lt;img src=x" in page
    assert s.memory_notices == []


def test_rate_limit_and_content_type():
    s = site()
    for _ in range(W.POSTS_PER_WINDOW):
        assert post(s, TAKEDOWN).status == 200
    assert post(s, TAKEDOWN).status == 429
    assert post(s, TAKEDOWN, ip="5.6.7.8").status == 200
    with pytest.raises(W.HttpError) as e:
        post(s, TAKEDOWN, ctype="text/plain")
    assert e.value.status == 415
    bad = W.Request("POST", "/assets", "", {}, b"", "1.2.3.4")
    assert s.handle(bad).status == 405


def test_clean_strips_controls():
    assert W.clean("a\x00b\x1b[31m\nc", 100, False) == "ab[31mc"
    assert W.clean("a\r\nb", 100, True) == "a\nb"
    assert W.clean("x" * 50, 10, False) == "x" * 10


async def _raw(port, data: bytes) -> bytes:
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(data)
    await w.drain()
    out = await asyncio.wait_for(r.read(), 5)
    w.close()
    return out


def test_http_server_limits():
    async def main():
        srv = W.WebServer(site())
        port = await srv.start("127.0.0.1", 0)
        try:
            ok = await _raw(port, b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
            assert ok.startswith(b"HTTP/1.1 200") and b"ExpanCE" in ok
            assert (await _raw(port, b"DELETE / HTTP/1.1\r\n\r\n")).startswith(b"HTTP/1.1 501")
            assert (await _raw(port, b"GET / HTTP/1.1\r\nX: " + b"a" * 9000 + b"\r\n\r\n")
                    ).startswith(b"HTTP/1.1 431")
            assert (await _raw(port, b"POST /contact HTTP/1.1\r\n\r\n")).startswith(b"HTTP/1.1 411")
            big = f"POST /contact HTTP/1.1\r\nContent-Length: {W.MAX_BODY + 1}\r\n\r\n".encode()
            assert (await _raw(port, big)).startswith(b"HTTP/1.1 413")
            te = b"POST /contact HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n"
            assert (await _raw(port, te)).startswith(b"HTTP/1.1 501")
            dup = b"POST /contact HTTP/1.1\r\nContent-Length: 1\r\nContent-Length: 2\r\n\r\nab"
            assert (await _raw(port, dup)).startswith(b"HTTP/1.1 400")
            assert (await _raw(port, b"GET http://evil/ HTTP/1.1\r\n\r\n")).startswith(b"HTTP/1.1 400")
        finally:
            await srv.stop()
    asyncio.run(main())


def test_request_timeout(monkeypatch):
    monkeypatch.setattr(W, "REQUEST_TIMEOUT", 0.2)

    async def main():
        srv = W.WebServer(site())
        port = await srv.start("127.0.0.1", 0)
        try:
            out = await _raw(port, b"GET / HTTP/1.1\r\n")      # never finishes the head
            assert out.startswith(b"HTTP/1.1 408")
        finally:
            await srv.stop()
    asyncio.run(main())
