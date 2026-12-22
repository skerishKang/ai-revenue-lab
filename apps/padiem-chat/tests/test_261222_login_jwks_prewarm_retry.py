"""#261222: first login after a restart must not pay a cold JWKS timeout.

The shared-login verifier used on the CPython host (`NativeTokenVerifier`) built
its own Verifier separate from the shadow and request-time caches. With no
startup prewarm, the first login after a restart fetched JWKS inside the request
and hit the 5 second fetch timeout (observed 5163 ms at stage=resolve_account).
The fix reuses the existing local-verifier prewarm for this verifier and retries
a failed key fetch once, immediately, while keeping invalid tokens unretried and
leaving the 503 fail-closed result when both fetches fail.
"""
from __future__ import annotations

import base64
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from starlette.requests import Request
from starlette.responses import RedirectResponse

from app import cpython_shared_login as login
from app.shared_auth_adapter import SharedAuthUnavailable, SharedChatAuth
from app.shared_login_flow import SharedLoginFlow

VERIFY_PATH = Path(__file__).resolve().parents[3] / "packages" / "padiem-auth-verify" / "verify.py"
NOW = 1_794_000_000
USER_ID = "usr_" + "a" * 32


@pytest.fixture()
def verify_module(monkeypatch):
    spec = importlib.util.spec_from_file_location("padiem_auth_verify", VERIFY_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setitem(sys.modules, "padiem_auth_verify", module)
    return module


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _jwk(key, kid: str) -> dict:
    numbers = key.public_key().public_numbers()
    return {
        "kty": "EC", "crv": "P-256", "kid": kid, "use": "sig", "alg": "ES256",
        "x": _b64u(numbers.x.to_bytes(32, "big")),
        "y": _b64u(numbers.y.to_bytes(32, "big")),
    }


def _token(module, key, kid: str, *, now: int = NOW) -> str:
    header = _b64u(json.dumps(
        {"alg": "ES256", "typ": "JWT", "kid": kid}, separators=(",", ":")).encode())
    claims = {
        "iss": module.ISSUER, "aud": "b62", "token_use": "access",
        "sub": "user_1", "account_id": "sub_261222", "sid": "sid-261222",
        "iat": now, "exp": now + 900, "amr": ["pwd"],
    }
    body = _b64u(json.dumps(claims, separators=(",", ":")).encode())
    der = key.sign((header + "." + body).encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return header + "." + body + "." + _b64u(
        r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def _verifier_with_fetcher(fetch, *, clock=lambda: NOW):
    verifier = login.NativeTokenVerifier("b62")
    verifier._verifier.fetcher = fetch
    verifier._verifier.clock = clock
    return verifier


class Authority:
    async def resolve_product_user_for_subject(self, *, product_id, canonical_subject_id):
        assert product_id == "b62"
        assert canonical_subject_id == "sub_261222"
        return USER_ID


def _host_env():
    return {
        "PADIEM_CHAT_SHARED_LOGIN_ENABLED": "true",
        "PADIEM_CHAT_SHARED_AUTH_CLIENT_PRIVATE_JWK": json.dumps(
            {"kty": "EC", "crv": "P-256", "x": "x", "y": "y", "d": "d"}),
        "PADIEM_CHAT_SHARED_AUTH_COMPARE_STATE_KEY": _b64u(b"x" * 32),
        "PADIEM_CHAT_SHARED_AUTH_CLIENT_KID": "synthetic",
    }


@pytest.mark.asyncio
async def test_startup_prewarms_the_actual_login_verifier(verify_module, monkeypatch):
    key = ec.generate_private_key(ec.SECP256R1())
    jwks = {"keys": [_jwk(key, "k1")]}
    calls: list[int] = []

    def fetch():
        calls.append(1)
        return jwks

    verifier = _verifier_with_fetcher(fetch)
    monkeypatch.setattr(login, "NativeES256Signer",
                        lambda: SimpleNamespace(prepare=lambda jwk: None))
    monkeypatch.setattr(login, "NativeTokenVerifier", lambda audience: verifier)
    monkeypatch.setattr(login, "SharedLoginFlow",
                        lambda **kwargs: SimpleNamespace(**kwargs))
    flow = login.create_host_shared_login_flow(_host_env(), Authority(), "https://chat.example")
    assert flow is not None
    assert len(calls) == 1, "startup must fetch JWKS off the request path"
    flow.auth._clock = lambda: NOW
    token = _token(verify_module, key, "k1")
    assert await flow.auth.user_id(None, token) == USER_ID
    assert len(calls) == 1, "the first login after startup must use the prewarmed keys"


@pytest.mark.asyncio
async def test_first_fetch_timeout_retries_once_and_succeeds(verify_module):
    key = ec.generate_private_key(ec.SECP256R1())
    jwks = {"keys": [_jwk(key, "k1")]}
    calls = {"n": 0}

    def fetch():
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("cold jwks fetch")
        return jwks

    verifier = _verifier_with_fetcher(fetch)
    auth = SharedChatAuth(verifier=verifier, authority=Authority(),
                          legacy=lambda _: None, clock=lambda: NOW)
    token = _token(verify_module, key, "k1")
    assert await auth.user_id(None, token) == USER_ID
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_two_fetch_failures_keep_the_login_503(verify_module, capsys):
    key = ec.generate_private_key(ec.SECP256R1())
    token = _token(verify_module, key, "k1")
    refresh = "synthetic-refresh-not-real"
    calls = {"n": 0}

    def fetch():
        calls["n"] += 1
        raise TimeoutError("jwks unavailable")

    verifier = _verifier_with_fetcher(fetch)
    auth = SharedChatAuth(verifier=verifier, authority=Authority(),
                          legacy=lambda _: None, clock=lambda: NOW)

    class Crypto:
        async def sign(self, key, data):
            return b"x" * 64

    async def exchange(url, data):
        return {"access_token": token, "refresh_token": refresh}

    async def issue(*args):
        return RedirectResponse("/", status_code=302)

    flow = SharedLoginFlow(
        state_key=b"x" * 32, client_id="b62", kid="test",
        client_jwk={"kty": "EC", "crv": "P-256", "x": "x", "y": "y", "d": "d"},
        operator_guard=lambda request: True, legacy_user=lambda request: None,
        comparator=lambda *args: None, exchange=exchange, crypto=Crypto(),
        resolve_account=auth.user_id, issue_session=issue, clock=lambda: NOW)

    def request(query="", cookie=""):
        return Request({"type": "http", "method": "GET", "path": "/auth/shared/callback",
                        "query_string": query.encode(),
                        "headers": [(b"cookie", cookie.encode())]})

    start = await flow.start_login(request())
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    cookie = start.headers["set-cookie"].split(";", 1)[0]
    result = await flow.finish_login(request(f"state={state}&code=synthetic-code", cookie))
    assert result.status_code == 503
    assert calls["n"] == 2
    out = capsys.readouterr().out
    assert token not in out
    assert refresh not in out
    assert _jwk(key, "k1")["x"] not in out


@pytest.mark.asyncio
async def test_wrong_token_is_refused_without_a_second_fetch(verify_module):
    key = ec.generate_private_key(ec.SECP256R1())
    jwks = {"keys": [_jwk(key, "k1")]}
    calls = {"n": 0}

    def fetch():
        calls["n"] += 1
        return jwks

    verifier = _verifier_with_fetcher(fetch)
    auth = SharedChatAuth(verifier=verifier, authority=Authority(),
                          legacy=lambda _: None, clock=lambda: NOW)
    good = _token(verify_module, key, "k1")
    tampered = good.rsplit(".", 1)[0] + "." + _b64u(b"\x01" * 64)
    with pytest.raises(SharedAuthUnavailable):
        await auth.user_id(None, tampered)
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_unknown_kid_does_not_retry_or_loop_fetches(verify_module):
    key = ec.generate_private_key(ec.SECP256R1())
    jwks = {"keys": [_jwk(key, "k1")]}
    calls = {"n": 0}

    def fetch():
        calls["n"] += 1
        return jwks

    verifier = _verifier_with_fetcher(fetch)
    auth = SharedChatAuth(verifier=verifier, authority=Authority(),
                          legacy=lambda _: None, clock=lambda: NOW)
    token = _token(verify_module, key, "k-missing")
    with pytest.raises(SharedAuthUnavailable):
        await auth.user_id(None, token)
    assert calls["n"] == 2  # one cold fetch + the existing rotation refresh
    with pytest.raises(SharedAuthUnavailable):
        await auth.user_id(None, token)
    assert calls["n"] == 2  # cooldown keeps repeated unknown kids from refetching


@pytest.mark.asyncio
async def test_rotated_key_is_accepted_after_the_prewarmed_key(verify_module):
    old_key = ec.generate_private_key(ec.SECP256R1())
    new_key = ec.generate_private_key(ec.SECP256R1())
    current = {"jwks": {"keys": [_jwk(old_key, "k1")]}}
    now = {"value": NOW}
    calls = {"n": 0}

    def fetch():
        calls["n"] += 1
        return current["jwks"]

    verifier = _verifier_with_fetcher(fetch, clock=lambda: now["value"])
    from app.session_revocation_guard import prewarm_local_token_verifier
    prewarm_local_token_verifier(verifier)
    assert calls["n"] == 1
    auth = SharedChatAuth(verifier=verifier, authority=Authority(),
                          legacy=lambda _: None, clock=lambda: now["value"])
    current["jwks"] = {"keys": [_jwk(new_key, "k2")]}
    now["value"] += 6
    token = _token(verify_module, new_key, "k2", now=now["value"])
    assert await auth.user_id(None, token) == USER_ID
    assert calls["n"] == 2


def test_prewarm_failure_does_not_block_startup(monkeypatch):
    monkeypatch.setattr(login, "NativeES256Signer",
                        lambda: SimpleNamespace(prepare=lambda jwk: None))
    monkeypatch.setattr(login, "NativeTokenVerifier",
                        lambda audience: SimpleNamespace(verify=lambda token: None))
    monkeypatch.setattr(login, "SharedLoginFlow",
                        lambda **kwargs: SimpleNamespace(**kwargs))

    def boom(verifier):
        raise RuntimeError("jwks down")

    monkeypatch.setattr(login, "prewarm_local_token_verifier", boom, raising=False)
    flow = login.create_host_shared_login_flow(_host_env(), Authority(), "https://chat.example")
    assert flow is not None
