"""Saved sign-in (1.14): after a sign-in with the code the calculator gets
TOKENS (a session ID and a key). Its next HELLO names the ID; the server
answers CHALLENGE (a nonce) and the calculator proves it holds the key with
PROOF, an HMAC over the nonce, the ID and the callsign. The key never
crosses the wire again, so a recorded login cannot be replayed. All of it
survives a server restart."""
import asyncio
import json
import logging

from expance_server import protocol as P
from expance_server import sessions as SS
from expance_server.session import GameServer
from expance_server.store import account_key

from tests.test_login import SECRET, provider, sign_in, welcomed  # noqa: F401  (fixture)
from tests.test_session import FAST, Client


def serve(provider, data_dir, coro_fn, **kw):
    """Run coro_fn(server, port) against a fresh server process on data_dir."""
    async def main():
        server = GameServer(seed=7470, tick_interval=FAST, oidc=provider.client(),
                            data_dir=str(data_dir), **kw)
        port = await server.start("127.0.0.1", 0)
        try:
            return await coro_fn(server, port)
        finally:
            await server.stop()
    return asyncio.run(main())


async def tokens_after(c, timeout=5):
    m, _ = await c.until(lambda m: isinstance(m, P.Tokens), timeout)
    return m


async def hello(port, name="Kai", session_id=b""):
    """HELLO; returns the client and the server's first answer."""
    c = await Client.connect(port)
    c.send(P.Hello(name=name, session_id=session_id))
    return c, await c.recv(timeout=5)


async def prove(port, tok, name="Kai", proof_name=None, key=None):
    """HELLO with the saved sign-in, answer the CHALLENGE; returns the client,
    the CHALLENGE and the server's answer to PROOF."""
    c, ch = await hello(port, name, tok.session_id)
    assert isinstance(ch, P.Challenge), ch
    mac = P.session_proof(key or tok.key, ch.nonce, tok.session_id, proof_name or name)
    c.send(P.Proof(mac))
    return c, ch, await c.recv(timeout=5)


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


def test_a_sign_in_with_the_code_hands_out_a_saved_sign_in(provider, tmp_path):
    tok = first_sign_in(provider, tmp_path)
    assert len(tok.session_id) == P.SESSION_ID_LEN and len(tok.key) == P.SESSION_KEY_LEN
    assert provider.scopes[0].split() == ["openid"]          # no refresh token asked for
    stored = (tmp_path / "sessions.json").read_text()
    assert tok.session_id.hex() in stored and tok.key.hex() not in stored   # key masked


def test_a_proof_signs_in_at_once_after_a_restart(provider, tmp_path):
    tok = first_sign_in(provider, tmp_path)
    posts = len(provider.auth_headers)

    async def t(server, port):                           # a new server process
        c, _, m = await prove(port, tok)
        assert isinstance(m, P.Welcome)                  # no LOGIN
        assert [s.key for s in server.sessions] == [account_key("user-A")]
        _, seen = await c.until(lambda m: isinstance(m, P.Templates))
        await asyncio.sleep(0.2)
        seen += c.queue
        assert not any(isinstance(x, P.Tokens) for x in seen)   # it keeps its saved sign-in
    serve(provider, tmp_path, t)
    assert len(provider.auth_headers) == posts           # the provider was not asked


def test_a_recorded_proof_cannot_be_replayed(provider, tmp_path):
    tok = first_sign_in(provider, tmp_path)
    provider.accounts.append("user-A")                   # the fallback starts a code sign-in

    async def t(server, port):
        c, ch1, m = await prove(port, tok)               # the owner signs in; someone records it
        assert isinstance(m, P.Welcome)
        recorded = P.session_proof(tok.key, ch1.nonce, tok.session_id, "Kai")
        await leave(c)
        c, ch2 = await hello(port, "Kai", tok.session_id)   # the eavesdropper replays it
        assert isinstance(ch2, P.Challenge) and ch2.nonce != ch1.nonce
        c.send(P.Proof(recorded))
        assert isinstance(await c.recv(timeout=5), P.Login)  # not signed in: the code instead
        c.send(P.Bye())
        await c.closed()
        c, _, m = await prove(port, tok)                 # the owner is not signed out by it
        assert isinstance(m, P.Welcome)
    serve(provider, tmp_path, t)


def test_a_proof_needs_the_key(provider, tmp_path):
    tok = first_sign_in(provider, tmp_path)
    provider.accounts.append("user-A")

    async def t(server, port):
        _, _, m = await prove(port, tok, key=bytes(P.SESSION_KEY_LEN))
        assert isinstance(m, P.Login)
    serve(provider, tmp_path, t)


def test_a_proof_is_bound_to_the_callsign(provider, tmp_path):
    tok = first_sign_in(provider, tmp_path)
    provider.accounts += ["user-A", "user-A"]
    key = account_key("user-A")

    async def t(server, port):
        # Kai's proof sent as Zed's: wrong, so the code
        _, _, m = await prove(port, tok, name="Zed", proof_name="Kai")
        assert isinstance(m, P.Login)
        # a right proof for Zed, on Kai's account, does not change the callsign:
        # that takes the code
        c, _, m = await prove(port, tok, name="Zed")
        assert isinstance(m, P.Login) and server.store.callsign(key) == "Kai"
        await leave(c)
        # and somebody else's is refused at once
        server.store.claim(account_key("user-B"), "Zed")
        c, _, m = await prove(port, tok, name="Zed")
        assert isinstance(m, P.Reject) and m.reason == P.RejectReason.NAME_OWNED
        assert "plays as Kai" in m.text
        assert await c.closed()
    serve(provider, tmp_path, t)


def test_an_unknown_or_expired_saved_sign_in_means_the_code(provider, tmp_path):
    tok = first_sign_in(provider, tmp_path)
    (tmp_path / "sessions.json").write_text("{}")        # gone (expired)
    provider.accounts.append("user-A")

    async def t(server, port):
        c, m = await hello(port, session_id=tok.session_id)
        assert isinstance(m, P.Login)                    # no CHALLENGE
        await welcomed(c)
        new = await tokens_after(c)
        assert new.session_id != tok.session_id
    serve(provider, tmp_path, t)


def test_no_proof_in_time_closes_the_connection(provider, tmp_path):
    tok = first_sign_in(provider, tmp_path)

    async def t(server, port):
        c, ch = await hello(port, session_id=tok.session_id)
        assert isinstance(ch, P.Challenge)
        assert await c.closed(timeout=5)                 # only PING/BYE meanwhile
    serve(provider, tmp_path, t, handshake_timeout=0.5)


def test_saved_sign_in_keys_never_reach_the_log(provider, tmp_path, caplog):
    with caplog.at_level(logging.DEBUG):
        tok = first_sign_in(provider, tmp_path)

        async def t(server, port):
            c, _, m = await prove(port, tok)
            assert isinstance(m, P.Welcome)
        serve(provider, tmp_path, t)
    assert tok.key.hex() not in caplog.text and repr(tok.key) not in caplog.text


def test_a_server_without_accounts_ignores_the_session_id():
    async def main():
        server = GameServer(seed=7470, tick_interval=FAST)
        port = await server.start("127.0.0.1", 0)
        try:
            c, m = await hello(port, session_id=bytes(P.SESSION_ID_LEN))
            assert isinstance(m, P.Welcome)
        finally:
            await server.stop()
    asyncio.run(main())


# ---- the store -------------------------------------------------------------

WRAP = SS.wrap_secret(SECRET)


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def proof_ok(store, sid, key, name="Kai"):
    nonce = bytes(range(P.NONCE_LEN))
    return store.verify(sid, nonce, name, P.session_proof(key, nonce, sid, name))


def test_saved_sign_ins_expire_unused_and_stay_alive_when_used(tmp_path):
    clock = Clock()
    store = SS.SessionStore(tmp_path / "s.json", WRAP, clock)
    acct = account_key("user-A")
    a, b = store.issue(acct), store.issue(acct)
    clock.t += (SS.TOKEN_DAYS - 1) * 86400
    assert proof_ok(store, *a) == acct                   # used: another TOKEN_DAYS
    clock.t += 2 * 86400
    assert proof_ok(store, *a) == acct
    assert proof_ok(store, *b) is None                   # unused too long
    reloaded = SS.SessionStore(tmp_path / "s.json", WRAP, clock)
    assert proof_ok(reloaded, *a) == acct and proof_ok(reloaded, *b) is None


def test_an_account_keeps_its_most_recent_saved_sign_ins(tmp_path):
    clock = Clock()
    store = SS.SessionStore(tmp_path / "s.json", WRAP, clock)
    acct = account_key("user-A")
    issued = []
    for _ in range(SS.MAX_PER_ACCOUNT + 2):
        issued.append(store.issue(acct))
        clock.t += 10
    assert [proof_ok(store, *t) for t in issued] == [None, None] + [acct] * SS.MAX_PER_ACCOUNT
    other = store.issue(account_key("user-B"))
    assert store.revoke_account(acct) == SS.MAX_PER_ACCOUNT
    assert proof_ok(store, *issued[-1]) is None and proof_ok(store, *other) == account_key("user-B")


def test_the_file_alone_signs_no_one_in(tmp_path):
    """Without the wrap secret (kept out of the data dir), the stored record
    gives nothing: another secret cannot check, let alone make, a proof."""
    store = SS.SessionStore(tmp_path / "s.json", WRAP)
    sid, key = store.issue(account_key("user-A"))
    rec = json.loads((tmp_path / "s.json").read_text())[sid.hex()]
    assert bytes.fromhex(rec["sealed"]) != key
    stranger = SS.SessionStore(tmp_path / "s.json", SS.wrap_secret("another secret"))
    assert proof_ok(stranger, sid, key) is None          # rotating the secret signs everyone out
    assert proof_ok(SS.SessionStore(tmp_path / "s.json", WRAP), sid, key) == account_key("user-A")


def test_a_damaged_or_old_sessions_file_just_means_signing_in_again(tmp_path):
    (tmp_path / "s.json").write_text("{not json")
    assert SS.SessionStore(tmp_path / "s.json", WRAP).data == {}
    old = {"ab" * 32: {"key": "acct:user-A", "created": 1, "used": 9e12}}   # 1.9-1.13 record
    (tmp_path / "s.json").write_text(json.dumps({**old, "x": 3, "y": {"key": 5}}))
    assert SS.SessionStore(tmp_path / "s.json", WRAP).data == {}


def test_a_short_wrap_secret_is_refused(tmp_path):
    try:
        SS.SessionStore(None, b"short")
    except ValueError:
        return
    raise AssertionError("accepted a short wrap secret")
