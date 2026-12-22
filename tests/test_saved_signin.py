"""Saved sign-in (1.9): after a sign-in the calculator gets TOKENS (a
session token and the provider's refresh token) and sends them in its next
HELLO. The server tries the session token, then the refresh token, then
asks for the code; all of it survives a server restart."""
import asyncio
import json
import logging

from expance_server import protocol as P
from expance_server import sessions as SS
from expance_server.session import GameServer
from expance_server.store import account_key

from tests.test_login import provider, sign_in, welcomed  # noqa: F401  (fixture)
from tests.test_session import FAST, Client


def serve(provider, data_dir, coro_fn):
    """Run coro_fn(server, port) against a fresh server process on data_dir."""
    async def main():
        server = GameServer(seed=7470, tick_interval=FAST, oidc=provider.client(),
                            data_dir=str(data_dir))
        port = await server.start("127.0.0.1", 0)
        try:
            return await coro_fn(server, port)
        finally:
            await server.stop()
    return asyncio.run(main())


async def tokens_after(c, timeout=5):
    m, _ = await c.until(lambda m: isinstance(m, P.Tokens), timeout)
    return m


async def hello(port, name="Kai", session=b"", refresh=""):
    c = await Client.connect(port)
    c.send(P.Hello(name=name, session=session, refresh=refresh))
    return c, await c.recv(timeout=5)


async def leave(c):
    c.send(P.Bye())
    await c.closed()


def first_sign_in(provider, tmp_path, name="Kai"):
    async def t(server, port):
        c, _ = await sign_in(port, name)
        await welcomed(c)
        tok = await tokens_after(c)
        await leave(c)
        return tok
    return serve(provider, tmp_path, t)


def test_a_sign_in_with_the_code_hands_out_both_tokens(provider, tmp_path):
    tok = first_sign_in(provider, tmp_path)
    assert len(tok.session) == P.SESSION_TOKEN_LEN
    assert provider.refresh.get(tok.refresh) == "user-A"       # the provider's own
    assert "offline_access" in provider.scopes[0].split()
    stored = (tmp_path / "sessions.json").read_text()
    assert tok.session.hex() not in stored and tok.refresh not in stored   # hashes only


def test_the_session_token_signs_in_at_once_after_a_restart(provider, tmp_path):
    tok = first_sign_in(provider, tmp_path)
    posts = len(provider.auth_headers)

    async def t(server, port):                          # a new server process
        c, m = await hello(port, session=tok.session, refresh=tok.refresh)
        assert isinstance(m, P.Welcome)                 # no LOGIN
        assert [s.key for s in server.sessions] == [account_key("user-A")]
        _, seen = await c.until(lambda m: isinstance(m, P.Templates))
        await asyncio.sleep(0.2)
        seen += c.queue
        assert not any(isinstance(x, P.Tokens) for x in seen)   # it keeps its tokens
    serve(provider, tmp_path, t)
    assert len(provider.auth_headers) == posts          # the provider was not asked


def test_an_expired_session_falls_back_to_the_refresh_token(provider, tmp_path):
    tok = first_sign_in(provider, tmp_path)
    (tmp_path / "sessions.json").write_text("{}")       # sessions gone (expired)

    async def t(server, port):
        c, m = await hello(port, session=tok.session, refresh=tok.refresh)
        assert isinstance(m, P.Welcome)                 # no code
        new = await tokens_after(c)
        assert new.session != tok.session and new.refresh != tok.refresh
        assert tok.refresh not in provider.refresh      # rotated: the old one is spent
        await leave(c)
        return new
    new = serve(provider, tmp_path, t)

    async def again(server, port):                      # and the new session works
        c, m = await hello(port, session=new.session, refresh=new.refresh)
        assert isinstance(m, P.Welcome)
    serve(provider, tmp_path, again)


def test_a_provider_that_does_not_rotate_keeps_the_same_refresh_token(provider, tmp_path):
    tok = first_sign_in(provider, tmp_path)
    provider.rotate = False

    async def t(server, port):
        c, m = await hello(port, refresh=tok.refresh)
        assert isinstance(m, P.Welcome)
        assert (await tokens_after(c)).refresh == tok.refresh
    serve(provider, tmp_path, t)


def test_both_tokens_spent_means_the_code_again(provider, tmp_path):
    tok = first_sign_in(provider, tmp_path)
    (tmp_path / "sessions.json").write_text("{}")
    provider.refresh.clear()                            # revoked at the provider
    provider.accounts.append("user-A")

    async def t(server, port):
        c, m = await hello(port, session=tok.session, refresh=tok.refresh)
        assert isinstance(m, P.Login)
        await welcomed(c)
        assert len((await tokens_after(c)).session) == P.SESSION_TOKEN_LEN
    serve(provider, tmp_path, t)


def test_tokens_still_follow_the_callsign_rules(provider, tmp_path):
    tok = first_sign_in(provider, tmp_path)

    async def t(server, port):
        for kw in ({"session": tok.session}, {"refresh": tok.refresh}):
            c, m = await hello(port, "Zed", **kw)
            assert isinstance(m, P.Reject) and m.reason == P.RejectReason.NAME_OWNED, kw
            assert "Kai" in m.text
            assert await c.closed()
    serve(provider, tmp_path, t)


def test_a_refresh_token_too_long_for_the_calculator_is_not_sent(provider, tmp_path, caplog):
    provider.refresh_len = P.MAX_REFRESH + 1
    with caplog.at_level(logging.WARNING, "expance.session"):
        tok = first_sign_in(provider, tmp_path)
    assert tok.refresh == "" and len(tok.session) == P.SESSION_TOKEN_LEN
    assert any("does not fit" in r.message for r in caplog.records)


def test_tokens_never_reach_the_log(provider, tmp_path, caplog):
    with caplog.at_level(logging.DEBUG):
        tok = first_sign_in(provider, tmp_path)
        (tmp_path / "sessions.json").write_text("{}")

        async def t(server, port):
            c, m = await hello(port, session=tok.session, refresh=tok.refresh)
            await tokens_after(c)
        serve(provider, tmp_path, t)
    text = caplog.text
    assert tok.refresh not in text and tok.session.hex() not in text
    assert not any(rt in text for rt in provider.refresh)


def test_a_server_without_accounts_ignores_tokens():
    async def main():
        server = GameServer(seed=7470, tick_interval=FAST)
        port = await server.start("127.0.0.1", 0)
        try:
            c, m = await hello(port, session=bytes(32), refresh="rt")
            assert isinstance(m, P.Welcome)
        finally:
            await server.stop()
    asyncio.run(main())


# ---- the session store ------------------------------------------------------

class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def test_session_tokens_expire_unused_and_stay_alive_when_used(tmp_path):
    clock = Clock()
    store = SS.SessionStore(tmp_path / "s.json", clock)
    key = account_key("user-A")
    a, b = store.issue(key), store.issue(key)
    clock.t += (SS.TOKEN_DAYS - 1) * 86400
    assert store.check(a) == key                       # used: another TOKEN_DAYS
    clock.t += 2 * 86400
    assert store.check(a) == key
    assert store.check(b) is None                      # unused too long
    reloaded = SS.SessionStore(tmp_path / "s.json", clock)
    assert reloaded.check(a) == key and reloaded.check(b) is None


def test_an_account_keeps_its_most_recent_sessions(tmp_path):
    clock = Clock()
    store = SS.SessionStore(tmp_path / "s.json", clock)
    key = account_key("user-A")
    tokens = []
    for _ in range(SS.MAX_PER_ACCOUNT + 2):
        tokens.append(store.issue(key))
        clock.t += 10
    assert [store.check(t) for t in tokens] == [None, None] + [key] * SS.MAX_PER_ACCOUNT
    other = store.issue(account_key("user-B"))
    assert store.revoke_account(key) == SS.MAX_PER_ACCOUNT
    assert store.check(tokens[-1]) is None and store.check(other) == account_key("user-B")


def test_a_damaged_sessions_file_just_means_signing_in_again(tmp_path):
    (tmp_path / "s.json").write_text("{not json")
    assert SS.SessionStore(tmp_path / "s.json").data == {}
    (tmp_path / "s.json").write_text(json.dumps({"x": 3, "y": {"key": 5}}))
    assert SS.SessionStore(tmp_path / "s.json").data == {}
