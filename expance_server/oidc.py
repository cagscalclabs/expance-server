"""Sign-in through an OpenID Connect provider with the OAuth 2.0 Device
Authorization Grant (RFC 8628), for clients that cannot show a browser.

The server does all of it: it asks the provider for a device code, sends the
calculator only the short user code and the URL to visit, polls the token
endpoint until the player approves (or denies, or the code expires), and
reads the ID token. The device code, the access and ID tokens and the client
secret never leave the server.

Saved sign-in: with the offline_access scope the provider also issues a
refresh token. The server hands it to the calculator (TOKENS) and gets it
back in a later HELLO, then redeems it here (refresh) for a fresh ID token.
It is useless without the client secret, which only the server has: the
token grant authenticates the client (RFC 6749 §6).

The ID token comes straight from the token endpoint over TLS (certificate
verified, client authenticated), so its signature is not checked: OpenID
Connect Core 1.0 §3.1.3.7 lets TLS server validation stand in for it in this
case. Issuer, audience and expiry are still checked.

Blocking (urllib); the session runs these calls in a worker thread.
"""
from __future__ import annotations

import base64
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

log = logging.getLogger("expance.oidc")

HTTP_TIMEOUT = 10.0              # seconds per provider request
MAX_RESPONSE = 64 * 1024         # bytes read from any provider response
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
DEFAULT_SCOPE = "openid offline_access"     # offline_access: a refresh token
CLOCK_SKEW = 120                 # seconds of leeway on exp / iat
AUTH_METHODS = ("client_secret_basic", "client_secret_post")


class LoginError(Exception):
    """Sign-in failed. str() is safe to show the player."""


class LoginPending(Exception):
    """The player has not approved yet; slow_down asks for a longer interval."""

    def __init__(self, slow_down: bool = False) -> None:
        super().__init__("authorization pending")
        self.slow_down = slow_down


@dataclass
class DeviceCode:
    device_code: str             # secret: stays on the server
    user_code: str
    verification_uri: str
    expires_in: int
    interval: int


@dataclass
class Identity:
    subject: str                 # the provider's stable account id (sub)
    username: str                # preferred_username, for logs only
    refresh: str = ""            # refresh token (secret; goes to the calculator), or ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: urllib would carry the Authorization header
    (the client secret) to wherever the provider points, even plain http.
    The 3xx surfaces as an HTTPError and the sign-in fails."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Only http(s): no file://, ftp:// or data: handlers, and no redirects.
_OPENER = urllib.request.OpenerDirector()
for _h in (urllib.request.ProxyHandler(), urllib.request.HTTPHandler(),
           urllib.request.HTTPSHandler(), urllib.request.HTTPDefaultErrorHandler(),
           urllib.request.HTTPErrorProcessor(), _NoRedirect()):
    _OPENER.add_handler(_h)


def _local(url: str) -> bool:
    return urllib.parse.urlsplit(url).hostname in ("127.0.0.1", "localhost", "::1")


def _check_url(url: str, what: str) -> str:
    """Provider URLs must be https (plain http only to this machine, for tests)."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "https" or (parts.scheme == "http" and _local(url)):
        return url
    raise ValueError(f"{what} must be an https URL: {url!r}")


class OidcClient:
    def __init__(self, issuer: str, client_id: str, client_secret: str = "",
                 auth_method: str = "client_secret_basic",
                 scope: str = DEFAULT_SCOPE) -> None:
        if not issuer or not client_id:
            raise ValueError("OIDC needs an issuer and a client id")
        if auth_method not in AUTH_METHODS:
            raise ValueError(f"unsupported token auth method {auth_method!r} "
                             f"(use one of {', '.join(AUTH_METHODS)})")
        self.issuer = _check_url(issuer.rstrip("/"), "OIDC issuer")
        self.client_id = client_id
        self.client_secret = client_secret
        self.auth_method = auth_method
        self.scope = scope
        self.device_endpoint = ""
        self.token_endpoint = ""

    def __repr__(self) -> str:             # never show the secret
        return f"OidcClient(issuer={self.issuer!r}, client_id={self.client_id!r})"

    # ---- HTTP
    def _request(self, url: str, form: dict[str, str] | None = None) -> tuple[int, dict]:
        data = None
        headers = {"Accept": "application/json", "User-Agent": "expance-server"}
        if form is not None:
            form = dict(form)
            if self.client_secret and self.auth_method == "client_secret_basic":
                pair = (urllib.parse.quote(self.client_id, safe="") + ":"
                        + urllib.parse.quote(self.client_secret, safe=""))
                headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
            else:
                form["client_id"] = self.client_id
                if self.client_secret:
                    form["client_secret"] = self.client_secret
            data = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        # url is the configured issuer or an endpoint from its discovery
        # document, both passed through _check_url (https only); _OPENER
        # has no non-http handlers and follows no redirects.
        req = urllib.request.Request(url, data=data, headers=headers)
        try:
            with _OPENER.open(req, timeout=HTTP_TIMEOUT) as resp:  # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
                status, body = resp.status, resp.read(MAX_RESPONSE + 1)
        except urllib.error.HTTPError as e:
            status, body = e.code, e.read(MAX_RESPONSE + 1)
        except (urllib.error.URLError, OSError, ValueError) as e:
            log.warning("login service unreachable (%s): %s", urllib.parse.urlsplit(url).path, e)
            raise LoginError("The login service is unreachable. Try again later.") from None
        if len(body) > MAX_RESPONSE:
            raise LoginError("The login service sent an oversized answer.")
        try:
            doc = json.loads(body.decode("utf-8")) if body else {}
        except (UnicodeDecodeError, ValueError):
            doc = None
        if not isinstance(doc, dict):
            log.warning("login service: non-JSON answer (HTTP %d) from %s", status,
                        urllib.parse.urlsplit(url).path)
            raise LoginError("The login service sent an invalid answer.")
        return status, doc

    def discover(self) -> None:
        """Fetch the provider's endpoints (once; retried while it fails)."""
        if self.device_endpoint and self.token_endpoint:
            return
        status, doc = self._request(self.issuer + "/.well-known/openid-configuration")
        if status != 200 or doc.get("issuer", "").rstrip("/") != self.issuer:
            log.error("OIDC discovery failed (HTTP %d, issuer %r)", status, doc.get("issuer"))
            raise LoginError("The login service is misconfigured.")
        device, token = doc.get("device_authorization_endpoint"), doc.get("token_endpoint")
        if not isinstance(device, str) or not isinstance(token, str):
            log.error("OIDC provider has no device authorization endpoint")
            raise LoginError("The login service does not support calculator sign-in.")
        try:
            self.device_endpoint = _check_url(device, "device endpoint")
            self.token_endpoint = _check_url(token, "token endpoint")
        except ValueError as e:
            log.error("%s", e)
            raise LoginError("The login service is misconfigured.") from None

    # ---- the device flow
    def start(self) -> DeviceCode:
        self.discover()
        status, doc = self._request(self.device_endpoint, {"scope": self.scope})
        if status != 200:
            log.warning("device authorization refused: HTTP %d %r", status,
                        _code(doc.get("error")))
            raise LoginError("The login service refused to start sign-in.")
        try:
            dc = DeviceCode(str(doc["device_code"]), str(doc["user_code"]),
                            str(doc["verification_uri"]), int(doc["expires_in"]),
                            int(doc.get("interval", 5)))
        except (KeyError, TypeError, ValueError):
            raise LoginError("The login service sent an invalid answer.") from None
        dc.expires_in = max(30, min(dc.expires_in, 1800))
        dc.interval = max(1, min(dc.interval, 60))
        return dc

    def poll(self, device_code: str) -> Identity:
        """One token request: the Identity, or LoginPending / LoginError."""
        status, doc = self._request(self.token_endpoint,
                                    {"grant_type": DEVICE_GRANT, "device_code": device_code})
        if status == 200:
            ident = self.identity(doc.get("id_token"))
            ident.refresh = _token_str(doc.get("refresh_token"))
            return ident
        err = doc.get("error")
        if err == "authorization_pending":
            raise LoginPending()
        if err == "slow_down":
            raise LoginPending(slow_down=True)
        if err == "access_denied":
            raise LoginError("Sign-in was denied.")
        if err == "expired_token":
            raise LoginError("The sign-in code expired.")
        # err is the provider's OAuth error code (e.g. "invalid_grant"), not a
        # credential; repr + length cap keep provider text from forging log lines.
        log.warning("token endpoint: HTTP %d %r", status, _code(err))  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        raise LoginError("Sign-in failed at the login service.")

    def refresh(self, refresh_token: str) -> Identity:
        """Redeem a refresh token (saved sign-in): the account it belongs to,
        with the refresh token to keep (a rotated one, or the same)."""
        self.discover()
        status, doc = self._request(self.token_endpoint, {
            "grant_type": "refresh_token", "refresh_token": refresh_token})
        if status != 200:
            # invalid_grant: expired, revoked or already used (rotation)
            log.info("refresh refused: HTTP %d %r", status, _code(doc.get("error")))
            raise LoginError("The saved sign-in has expired.")
        ident = self.identity(doc.get("id_token"))
        ident.refresh = _token_str(doc.get("refresh_token")) or refresh_token
        return ident

    def identity(self, id_token: object, now: float | None = None) -> Identity:
        claims = _jwt_claims(id_token)
        now = time.time() if now is None else now
        aud = claims.get("aud")
        auds = aud if isinstance(aud, list) else [aud]
        if str(claims.get("iss", "")).rstrip("/") != self.issuer:
            raise LoginError("The sign-in token is from another issuer.")
        if self.client_id not in auds:
            raise LoginError("The sign-in token is for another app.")
        exp = claims.get("exp")
        if not isinstance(exp, (int, float)) or exp + CLOCK_SKEW < now:
            raise LoginError("The sign-in token has expired.")
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub or len(sub) > 255:
            raise LoginError("The sign-in token has no account id.")
        name = claims.get("preferred_username")
        return Identity(sub, name if isinstance(name, str) else "")


def _token_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _code(value: object) -> str:
    """A provider error code, bounded for logging."""
    return str(value)[:64]


def _jwt_claims(token: object) -> dict:
    if not isinstance(token, str) or token.count(".") != 2 or len(token) > MAX_RESPONSE:
        raise LoginError("The login service sent no ID token.")
    payload = token.split(".")[1]
    try:
        raw = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        claims = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise LoginError("The login service sent a malformed ID token.") from None
    if not isinstance(claims, dict):
        raise LoginError("The login service sent a malformed ID token.")
    return claims
