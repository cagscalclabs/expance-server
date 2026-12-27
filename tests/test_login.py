"""Sign-in (OIDC device flow) against a fake provider on 127.0.0.1."""
import asyncio
import base64
import json
import logging
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from expance_server import protocol as P
from expance_server.oidc import LoginError, OidcClient
from expance_server.session import GameServer
from expance_server.store import account_key

from tests.test_session import FAST, WARDEN, Client

CLIENT_ID, SECRET = "app-expance", "s3cret-value"


def b64(d: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")


class Provider:
    """A minimal OIDC provider: discovery, device authorization, token.
    `accounts` lists the subject each new device code signs in as;
    `plan` is what the token endpoint answers before approving."""

    def __init__(self) -> None:
        self.accounts = ["user-A"]
        self.plan = ["approve"]          # or "pending", "slow_down", "deny", "expire"
        self.claims: dict = {}
        self.auth_headers: list[str] = []
        self.codes: dict[str, dict] = {}
        self.refresh: dict[str, str] = {}   # live refresh token -> subject
        self.rotate = True                  # each refresh replaces the token
        self.refresh_len = 40
        self.scopes: list[str] = []
        self.down = False
        prov = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, status, doc):
                body = json.dumps(doc).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if prov.down:
                    return self._json(503, {"error": "down"})
                if self.path == "/realms/ccl/.well-known/openid-configuration":
                    return self._json(200, {
                        "issuer": prov.issuer,
                        "device_authorization_endpoint": prov.issuer + "/device-auth",
                        "token_endpoint": prov.issuer + "/token"})
                self._json(404, {})

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                form = dict(urllib.parse.parse_qsl(self.rfile.read(n).decode()))
                prov.auth_headers.append(self.headers.get("Authorization", ""))
                if self.path.endswith("/device-auth"):
                    prov.scopes.append(form.get("scope", ""))
                    code = f"dc-{len(prov.codes)}"
                    prov.codes[code] = {"sub": prov.accounts.pop(0), "plan": list(prov.plan)}
                    return self._json(200, {
                        "device_code": code, "user_code": "WXYZ-1234",
                        "verification_uri": prov.issuer + "/device",
                        "expires_in": 600, "interval": 1})
                if self.path.endswith("/token") and form.get("grant_type") == "refresh_token":
                    sub = prov.refresh.get(form.get("refresh_token"))
                    if sub is None or prov.down:
                        return self._json(400, {"error": "invalid_grant"})
                    doc = prov.tokens(sub)
                    if prov.rotate:
                        del prov.refresh[form["refresh_token"]]
                    else:
                        del doc["refresh_token"]
                    return self._json(200, doc)
                if self.path.endswith("/token"):
                    st = prov.codes.get(form.get("device_code"))
                    if st is None or form.get("grant_type") != \
                            "urn:ietf:params:oauth:grant-type:device_code":
                        return self._json(400, {"error": "invalid_grant"})
                    step = st["plan"].pop(0) if len(st["plan"]) > 1 else st["plan"][0]
                    if step == "pending":
                        return self._json(400, {"error": "authorization_pending"})
                    if step == "slow_down":
                        return self._json(400, {"error": "slow_down"})
                    if step == "deny":
                        return self._json(400, {"error": "access_denied"})
                    if step == "expire":
                        return self._json(400, {"error": "expired_token"})
                    return self._json(200, prov.tokens(st["sub"]))
                self._json(404, {})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.issuer = f"http://127.0.0.1:{self.httpd.server_port}/realms/ccl"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tokens(self, sub: str) -> dict:
        """A token endpoint answer for `sub`, with a new refresh token."""
        claims = {"iss": self.issuer, "aud": CLIENT_ID, "sub": sub,
                  "exp": time.time() + 300, "preferred_username": sub}
        claims.update(self.claims)
        rt = f"rt{len(self.refresh)}-{sub}-{time.monotonic_ns()}".ljust(self.refresh_len, "x")
        self.refresh[rt] = sub
        return {"access_token": "at", "token_type": "Bearer", "refresh_token": rt,
                "id_token": f"{b64({'alg': 'RS256'})}.{b64(claims)}.sig"}

    def client(self, **kw) -> OidcClient:
        return OidcClient(self.issuer, CLIENT_ID, SECRET, **kw)

    def stop(self) -> None:
        self.httpd.shutdown()


@pytest.fixture
def provider():
    p = Provider()
    yield p
    p.stop()


def run(provider, coro_fn, **kw):
    async def main():
        server = GameServer(seed=7470, tick_interval=FAST, oidc=provider.client(), **kw)
        port = await server.start("127.0.0.1", 0)
        try:
            await coro_fn(server, port)
        finally:
            await server.stop()
    asyncio.run(main())


async def sign_in(port, name="Kai"):
    """HELLO -> LOGIN; returns the client and the LOGIN."""
    c = await Client.connect(port)
    c.send(P.Hello(P.PROTO_MAJOR, P.PROTO_MINOR, name))
    login = await c.recv(timeout=5)
    assert isinstance(login, P.Login), login
    return c, login


async def welcomed(c, timeout=8):
    w = await c.recv(timeout=timeout)
    assert isinstance(w, P.Welcome), w
    return w


def test_sign_in_then_welcome_and_the_callsign_is_bound(provider):
    async def t(server, port):
        c, login = await sign_in(port)
        assert login.code == "WXYZ-1234" and login.expires == 600
        assert login.url == provider.issuer.split("://")[1] + "/device"   # no scheme
        await welcomed(c)
        key = account_key("user-A")
        assert server.store.callsign(key) == "Kai"
        assert server.store.callsign_owner("KAI") == key
        assert [s.key for s in server.sessions if s.name == "Kai"] == [key]
        # client authentication: HTTP Basic with the id and secret
        assert provider.auth_headers[0] == "Basic " + base64.b64encode(
            f"{CLIENT_ID}:{SECRET}".encode()).decode()
    run(provider, t)


def test_pending_and_slow_down_wait_for_approval(provider):
    provider.plan = ["pending", "slow_down", "approve"]

    async def t(server, port):
        c, _ = await sign_in(port)
        c.send(P.Ping(1))                      # the calculator keeps pinging meanwhile
        assert isinstance(await c.recv(timeout=3), P.Pong)
        await welcomed(c, timeout=15)          # slow_down adds 5 s to the interval
    run(provider, t)


def test_gameplay_before_sign_in_is_ignored(provider):
    provider.plan = ["pending", "approve"]

    async def t(server, port):
        c, _ = await sign_in(port)
        c.send(P.DesignMsg(1, P.WireDesign(1, ((), (), (), (), (), ()))))
        c.send(P.Input(1, 0x0100))
        await welcomed(c)
        assert server.player_count() == 1
    run(provider, t)


@pytest.mark.parametrize("plan,text", [("deny", "denied"), ("expire", "expired")])
def test_denied_or_expired_sign_in_is_rejected(provider, plan, text):
    provider.plan = [plan]

    async def t(server, port):
        c, _ = await sign_in(port)
        r = await c.recv(timeout=5)
        assert isinstance(r, P.Reject) and r.reason == P.RejectReason.LOGIN_FAILED
        assert text in r.text
        assert await c.closed()
        assert server.player_count() == 0
    run(provider, t)


def test_another_account_cannot_take_a_bound_callsign(provider):
    provider.accounts = ["user-A", "user-B"]

    async def t(server, port):
        a, _ = await sign_in(port)
        await welcomed(a)
        a.send(P.Bye())
        assert await a.closed()
        b, _ = await sign_in(port, "KAI")              # case does not matter
        r = await b.recv(timeout=5)
        assert isinstance(r, P.Reject) and r.reason == P.RejectReason.NAME_OWNED
        assert "another account" in r.text
    run(provider, t)


def test_a_new_sign_in_changes_the_callsign(provider, tmp_path):
    provider.accounts = ["user-A", "user-B", "user-A", "user-A"]

    async def t(server, port):
        a, _ = await sign_in(port, "Kai")
        await welcomed(a)
        a.send(P.Bye())
        assert await a.closed()
        b, _ = await sign_in(port, "Bee")
        await welcomed(b)
        key, was = account_key("user-A"), server.store.credits(account_key("user-A"))
        st = server.stations.found("Home", "Kai", 1, 1, (0, 0, 0))
        st2 = server.stations.found("Hive", "Bee", 1, 1, (9, 0, 0))
        st2.members.append("kai")
        server.stations.notify("Kai", "Home was attacked")
        server.sim.shared.share(24, "Kai")
        server.sim.shared.owe("Kai", "corona")
        server.policy.strike("Kai", "notice 1")
        server.store.put("old", wins={"kai": 5})
        bee = next(p for p in server.sim.players.values() if p.name == "Bee")
        bee.prey["kai"], bee.peak = {"at": [], "until": 4.0e9}, (2.5, 3.9e9)
        bee.record_dirty = True
        next(p for p in server.sim.players.values() if p.name == "Bee").wins["kai"] = 7.0

        server.store.claim("acct:user-Z", "Zed")
        c, _ = await sign_in(port, "zed")                # another's, online or not: refused
        r = await c.recv(timeout=5)
        assert isinstance(r, P.Reject) and r.reason == P.RejectReason.NAME_OWNED
        assert "plays as Kai" in r.text
        c = await Client.connect(port)
        c.send(P.Hello(P.PROTO_MAJOR, P.PROTO_MINOR, "bee"))
        r = await c.recv(timeout=5)
        assert isinstance(r, P.Reject) and r.reason == P.RejectReason.NAME_IN_USE
        assert server.store.callsign(key) == "Kai" and st.owner == "Kai"

        d, _ = await sign_in(port, "Nova")
        await welcomed(d)
        told, _ = await b.until(lambda m: isinstance(m, P.Msg) and "is now" in m.text)
        assert told.text == "Kai is now Nova."
        assert server.store.callsign(key) == "Nova" and server.store.credits(key) == was
        assert server.store.callsign_owner("Kai") is None     # free again
        assert st.owner == "Nova" and st2.members == ["Nova"] and st2.owner == "Bee"
        assert server.stations.take_notices("nova") == ["Home was attacked"]
        assert server.sim.shared.parts == {24: "Nova"}
        assert server.sim.shared.owed == {"nova": ["corona"]}
        assert server.store.wins("old") == {"nova": 5}         # (no new pilot to beat)
        assert next(p for p in server.sim.players.values() if p.name == "Bee").wins == {"nova": 7.0}
        assert bee.prey == {"nova": {"at": [], "until": 4.0e9}}
        b.send(P.Bye())                                      # saved, and there again
        assert await b.closed()
        provider.accounts = ["user-B"] * 9
        b, _ = await sign_in(port, "Bee")
        await welcomed(b)
        bee = next(p for p in server.sim.players.values() if p.name == "Bee")
        assert bee.prey == {"nova": {"at": [], "until": 4.0e9}} and bee.peak == (2.5, 3.9e9)
        assert server.policy.strikes("Nova") == 1 and server.policy.strikes("Kai") == 0
        assert "Nova" in (tmp_path / "stations.json").read_text()
    run(provider, t, data_dir=str(tmp_path))


def test_one_account_cannot_play_twice(provider):
    provider.accounts = ["user-A", "user-A"]

    async def t(server, port):
        a, _ = await sign_in(port)
        await welcomed(a)
        b = await Client.connect(port)
        b.send(P.Hello(P.PROTO_MAJOR, P.PROTO_MINOR, "Kai"))
        r = await b.recv(timeout=5)                   # the callsign is online
        assert isinstance(r, P.Reject) and r.reason == P.RejectReason.NAME_IN_USE
    run(provider, t)


def test_records_follow_the_account(provider, tmp_path):
    provider.accounts = ["user-A", "user-A"]

    async def t(server, port):
        a, _ = await sign_in(port)
        await welcomed(a)
        await a.launch(WARDEN)
        a.send(P.Bye())
        assert await a.closed()
        while server.player_count():
            await asyncio.sleep(0.01)
        assert server.store.get(account_key("user-A")) is not None
        assert server.store.get("kai") is None         # not under the callsign
        b, _ = await sign_in(port)
        w = await welcomed(b)
        assert w.flags & P.WelcomeFlags.HAS_DESIGN
    run(provider, t, data_dir=str(tmp_path))


def test_login_service_down_rejects_without_leaking(provider, caplog):
    provider.down = True

    async def t(server, port):
        c = await Client.connect(port)
        c.send(P.Hello(P.PROTO_MAJOR, P.PROTO_MINOR, "Kai"))
        r = await c.recv(timeout=8)
        assert isinstance(r, P.Reject) and r.reason == P.RejectReason.LOGIN_FAILED
    with caplog.at_level(logging.DEBUG):
        run(provider, t)
    assert SECRET not in caplog.text


def test_too_many_sign_ins_from_one_address(provider):
    provider.accounts = ["a", "b", "c"]
    provider.plan = ["pending"]

    async def t(server, port):
        a, _ = await sign_in(port, "One")
        b, _ = await sign_in(port, "Two")
        c = await Client.connect(port)
        c.send(P.Hello(P.PROTO_MAJOR, P.PROTO_MINOR, "Three"))
        r = await c.recv(timeout=5)
        assert isinstance(r, P.Reject) and r.reason == P.RejectReason.LOGIN_FAILED
        assert "Too many" in r.text
    run(provider, t)


def test_without_oidc_the_server_stays_open():
    async def main():
        server = GameServer(seed=7470, tick_interval=FAST)
        port = await server.start("127.0.0.1", 0)
        try:
            c = await Client.connect(port)
            c.send(P.Hello(P.PROTO_MAJOR, P.PROTO_MINOR, "Kai"))
            assert isinstance(await c.recv(), P.Welcome)
        finally:
            await server.stop()
    asyncio.run(main())


# ---- the token checks
@pytest.mark.parametrize("claims,why", [
    ({"iss": "https://evil.example/realms/ccl"}, "another issuer"),
    ({"aud": "some-other-app"}, "another app"),
    ({"exp": 1000}, "expired"),
    ({"sub": ""}, "no account id"),
])
def test_id_token_checks(provider, claims, why):
    oidc = provider.client()
    good = {"iss": provider.issuer, "aud": [CLIENT_ID, "x"], "sub": "u", "exp": time.time() + 60}
    assert oidc.identity(f"h.{b64(good)}.s").subject == "u"
    with pytest.raises(LoginError, match=why):
        oidc.identity(f"h.{b64({**good, **claims})}.s")
    for junk in (None, "", "a.b", "a.!!!.c", f"h.{b64([1])}.s"):   # type: ignore[list-item]
        with pytest.raises(LoginError):
            oidc.identity(junk)


def test_provider_urls_must_be_https():
    with pytest.raises(ValueError):
        OidcClient("http://auth.example/realms/ccl", CLIENT_ID)
    with pytest.raises(ValueError):
        OidcClient("https://auth.example/realms/ccl", CLIENT_ID, auth_method="none")
    o = OidcClient("https://auth.example/realms/ccl/", CLIENT_ID, SECRET)
    assert o.issuer == "https://auth.example/realms/ccl" and SECRET not in repr(o)


def test_client_secret_post_sends_the_secret_in_the_form(provider):
    async def t(server, port):
        c, _ = await sign_in(port)
        await welcomed(c)
        assert provider.auth_headers[0] == ""
    async def main():
        server = GameServer(seed=7470, tick_interval=FAST,
                            oidc=provider.client(auth_method="client_secret_post"))
        port = await server.start("127.0.0.1", 0)
        try:
            await t(server, port)
        finally:
            await server.stop()
    asyncio.run(main())
