import asyncio
import json
import re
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
    for path in ("/", "/map", "/help", "/legal", "/contact", "/robots.txt", "/status.json",
                 "/index.css", "/map.css", "/doc.css", "/site.js", "/map.js", "/keypad.js",
                 "/assets/sky-wide.webp", "/assets/sky-tall.webp", "/legal/"):
        r = get(s, path)
        assert r.status == 200, path
    assert get(s, "/site.js").ctype.startswith("text/javascript")
    assert get(s, "/assets/sky-wide.webp").ctype == "image/webp"
    assert get(s, "/index.css").cache.startswith("public") and get(s, "/").cache == "no-cache"
    assert get(s, "/contact").cache == "no-store"
    home = get(s, "/").body.decode()
    assert "<script src=\"/site.js\"" in home and "<style" not in home
    legal = get(s, "/legal").body.decode()
    for part in ("Terms of Service", "Privacy Policy",
                 "User-Generated Content and Intellectual Property", "512(c)(3)"):
        assert part in legal
    assert "{{" not in legal and "info@cagscalclabs.net" in legal
    assert "Ops &lt;b&gt;" in get(s, "/contact").body.decode()
    assert json.loads(get(s, "/status.json").body) ["players"] == 3
    r = get(s, "/nope")
    assert r.status == 404 and b"/doc.css" in r.body
    raw = get(s, "/").encode().decode("utf-8")
    assert "Content-Security-Policy: default-src 'none'; script-src 'self'" in raw
    assert "connect-src 'self'" in raw and "unsafe-inline" not in raw
    assert "Connection: close" in raw
    head = get(s, "/", "HEAD").encode(head_only=True)
    assert head.endswith(b"\r\n\r\n") and b"<html" not in head


def test_site_has_no_inline_code():
    """The CSP forbids inline scripts and styles, so the pages must not use them."""
    for path in W.PAGES:
        page = get(site(), path).body.decode()
        assert "<style" not in page and " style=" not in page, path
        assert " on" not in page.replace(" one", "").split("<body", 1)[1].split(">", 1)[0]
        for tag in page.split("<script")[1:]:
            assert tag.lstrip().startswith("src=\"/"), path


def test_old_addresses_move_to_the_legal_page():
    s = site()
    for old in ("/assets", "/dmca"):
        r = get(s, old)
        assert r.status == 301 and ("Location", "/legal#content") in r.extra


def test_operator_settings_fill_the_pages():
    s = site(contact_email="ops@example.org", dmca_agent="A <script>|B St",
             game_host="play.example.org", game_port=7471)
    legal = get(s, "/legal").body.decode()
    assert "ops@example.org" in legal and "A &lt;script&gt;<br>B St" in legal
    assert "<script>" not in legal
    help_ = get(s, "/help").body.decode()
    assert "play.example.org" in help_ and "7471" in help_


def test_world_map_feed():
    with pytest.raises(W.HttpError) as e:
        get(site(), "/map.json")
    assert e.value.status == 404
    s = W.Site(W.SiteInfo(), world_map=lambda: b'{"v":1}')
    r = get(s, "/map.json")
    assert r.status == 200 and r.ctype == "application/json" and r.cache == "no-store"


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
    bad = W.Request("POST", "/legal", "", {}, b"", "1.2.3.4")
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


def test_help_tables_come_from_the_game_data():
    from expance_server import ships as SH
    page = get(site(), "/help").body.decode()
    assert "{{" not in page and "}}" not in page
    for p in SH.PARTS.values():
        assert p.name in page
    from expance_server.helptables import SECRET
    for it in (i for i in SH.ITEMS.values() if i.price):
        assert (it.name in page) == (it.id not in SECRET)
    pulse = SH.EMITTERS[SH.PartId.LASER]
    assert f"{pulse.damage:g} → {pulse.damage_far:g}" in page
    assert "Moon" in page and "Pluto" in page                  # the Vex posts


def test_help_pictures_are_there_and_all_used():
    s = site()
    page = get(s, "/help").body.decode()
    tags = re.findall(r'<img src="/assets/help/([^"]+)" width="(\d+)" height="(\d+)" loading="lazy" alt="([^"]+)">', page)
    assert len(tags) == page.count("<img ") >= 40
    for name, w, h, _ in tags:
        r = get(s, "/assets/help/" + name)
        assert r.status == 200 and r.body[:8] == b"\x89PNG\r\n\x1a\n"
        pw, ph = (int.from_bytes(r.body[i:i + 4], "big") for i in (16, 20))
        assert int(w) * ph == int(h) * pw and int(w) % pw == 0, name      # whole pixels
    assert {t[0] for t in tags} == {p.name for p in (W.SITE_DIR / "assets/help").iterdir()}


def test_help_text_numbers_match_the_code():
    """Numbers the guide's prose quotes (the tables are generated)."""
    from expance_server import actions as A, combat as CB, sim as S, ships as SH
    from expance_server import sessions
    assert S.SHIELD_DELAY * S.TICK == 2.0 and S.SHIELD_HOLD == 0.1
    assert A.DISRUPT_PIERCE == 0.5 and A.DISRUPT_JOLT == 0.6 and A.PLASMA_BURN == 0.3
    assert A.ASSIST_DEG == 2.5 and S.FIRE_AT_WILL_PU == 5.0 and A.SALVO_TICKS * S.TICK == 0.2
    assert S.BLACKOUT_RESTART == 0.25 and CB.GENERATOR_SCRAM_HEAT == 150.0
    assert CB.HEAT_LIMIT == 100.0 and CB.HEAT_MAX == 250.0 and CB.OVERHEAT_BURN == 0.2
    assert CB.HEAT_BASE_DISSIPATION == 3.0 and CB.HEAT_CONDUCTION == 0.15
    assert CB.THERMAL_REFLECT_PER_ARMOR == 0.005 and CB.THERMAL_ABLATION == 0.25
    assert CB.BURN_THROUGH_ARMOR == 5.0 and CB.BURN_THROUGH == 0.25
    assert CB.KINETIC_ARMOR_STOP == 0.3 and CB.KINETIC_ABLATION == 0.2
    assert CB.EXPLOSIVE_ARMOR_SOAK == 0.6 and CB.EXPLOSIVE_ABLATION == 0.5
    assert CB.EXPLOSIVE_SPLASH == 0.2 and CB.EXPLOSIVE_HEAT == 0.2 and CB.MODULE_SHARE == 0.7
    assert S.DOCK_EXTRA == 600.0 and S.DOCK_MAX_SPEED == 30.0 and S.ORBIT_RANGE == 6.0
    assert S.RESPAWN_TICKS * S.TICK == 3.0 and S.SAFE_ZONE == 20_000.0
    assert S.WARP_FIRE_LOCK * S.TICK == 1.0 and S.INTERCEPT_STOP == 2500.0
    assert S.FOLLOW_SENSORS == 0.5 and S.PRACTICE_CLEAR == 3000.0
    assert S.BOUNTY == 400 and S.BOUNTY_SPREAD == 200
    assert SH.START_CREDITS == 15_000 and SH.REFUND_RATE == 0.5 and SH.SELL_RATE == 0.5
    assert SH.BASE_TURN == 25.0 and SH.MAX_TURN == 120.0 and SH.MAX_SLOTS == 5
    assert SH.SENSOR_BASE == 50_000.0 and SH.HARDPOINT_T == 1.2
    assert SH.PLATES_PER_TONNE == 2 and SH.REPAIR_SHARE == 0.25
    assert SH.HULL_PLATES_PER_TONNE == 0.5
    assert sessions.TOKEN_DAYS == 30
