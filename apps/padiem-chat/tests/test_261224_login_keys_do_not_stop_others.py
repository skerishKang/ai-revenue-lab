"""A slow login-key address must not hold up requests that do not need it.

The verifier's keys come from one fixed address. While that address is slow the
event loop has to keep serving, requests that need the keys share one fetch, and
a request that already has valid keys is answered at once. Refusals stay as they
were: no usable key still means 503, an unknown key or a revoked login 401.
"""
from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from app import auth_routes, auth_shadow_verify, cpython_shared_login
from app.auth import SESSION_COOKIE, create_session_token
from app.auth_validation_cache import SqliteAuthValidationCache
from app.config import Settings
from app.d1_sqlite import SqliteD1, connect
from app.session_revocation_guard import (
    ACCESS_COOKIE, LOCAL_VERIFY_LEEWAY_SECONDS, SessionRevocationGuardMiddleware,
    load_padiem_auth_verify_module,
)

VERIFY = load_padiem_auth_verify_module()
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
USER_ID = "usr_" + "a" * 32
ACCOUNT_ID = "sub_" + "c" * 24
SID_ONE = "S" * 43
LEGACY_SID = "authsession:b62:synthetic261224"
PUBLIC_BASE = "https://chat.example.invalid"


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class TokenIssuer:
    def __init__(self, kid="k261224"):
        self.kid, self.key = kid, ec.generate_private_key(ec.SECP256R1())
        numbers = self.key.public_key().public_numbers()
        self.jwk = {"kty": "EC", "crv": "P-256", "kid": kid, "alg": "ES256", "use": "sig",
                    "x": _b64u(numbers.x.to_bytes(32, "big")),
                    "y": _b64u(numbers.y.to_bytes(32, "big"))}

    def mint(self, *, iat, exp=None):
        head = _b64u(json.dumps({"alg": "ES256", "typ": "JWT", "kid": self.kid}).encode())
        body = _b64u(json.dumps({
            "iss": VERIFY.ISSUER, "aud": "b62", "token_use": "access", "sub": ACCOUNT_ID,
            "account_id": ACCOUNT_ID, "sid": SID_ONE, "iat": iat, "exp": exp or iat + 900,
        }).encode())
        r, s = decode_dss_signature(self.key.sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256())))
        return f"{head}.{body}.{_b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


@pytest.fixture
def workers(tmp_path):
    connection = connect(str(tmp_path / "chat.sqlite3"))
    for name in ("001_auth_history.sql", "007_control_plane_identity_shadow.sql",
                 "087_auth_validation_cache.sql", "088_shared_account_link_cache.sql"):
        connection.executescript((MIGRATIONS / name).read_text(encoding="utf-8"))
    connection.execute(
        "INSERT INTO users (id, auth_provider, provider_subject, email, display_name, picture_url, created_at, updated_at) "
        "VALUES (?, 'google', ?, 'member@example.test', 'Member', '', '2026-12-24T00:00:00Z', '2026-12-24T00:00:00Z')",
        (USER_ID, "shared:" + ACCOUNT_ID))
    connection.execute(
        "INSERT INTO control_plane_identity_shadow "
        "(product_user_id, canonical_subject_id, auth_session_id, session_revision, session_state, session_expires_at, observed_at) "
        "VALUES (?, ?, ?, 1, 'active', '2026-12-31T00:00:00Z', '2026-12-24T00:00:00Z')",
        (USER_ID, ACCOUNT_ID, LEGACY_SID))
    connection.commit()
    clock = [10_100.0]
    yield SimpleNamespace(clock=clock, cache=SqliteAuthValidationCache(
        SqliteD1(connection), ttl_seconds=30, session_ttl_seconds=300, link_ttl_seconds=600,
        clock=lambda: clock[0]))
    connection.close()


class KeyAddress:
    """The key endpoint: answers at once, or only after ``release`` when slow."""

    def __init__(self, *jwks):
        self.jwks, self.calls, self.down = list(jwks), 0, False
        self.slow = threading.Event()
        self.release = threading.Event()

    def __call__(self):
        self.calls += 1
        if self.slow.is_set():
            # Bounded, so an event loop stopped by this wait fails, not hangs.
            self.release.wait(2)
        if self.down:
            raise TimeoutError("synthetic slow key address")
        return {"keys": list(self.jwks)}


class Host:
    def __init__(self, workers, issuer, address):
        self.workers, self.issuer, self.address = workers, issuer, address
        self.verifier = VERIFY.Verifier(
            "b62", fetcher=address, clock=lambda: workers.clock[0],
            leeway_seconds=LOCAL_VERIFY_LEEWAY_SECONDS)
        settings = Settings.from_values(
            runtime_mode="mock", auth_mode="password", public_base_url=PUBLIC_BASE,
            session_secret="synthetic-session-secret-261224-not-production",
            local_verify_enabled=True)

        async def whoami(request):
            user_id = auth_routes.current_user_id(request)
            return JSONResponse({"user_id": user_id}, status_code=200 if user_id else 401)

        self.app = Starlette(routes=[Route("/api/whoami", whoami)])
        self.app.state.settings = settings
        self.app.state.auth_validation_cache = workers.cache
        self.app.state.local_token_verifier = self.verifier
        self.app.add_middleware(SessionRevocationGuardMiddleware)
        self.legacy = create_session_token(
            settings, USER_ID, now=10_000, canonical_session_id=LEGACY_SID)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url=PUBLIC_BASE)

    def ask(self, access=None):
        access = access or self.issuer.mint(iat=10_000)
        return asyncio.ensure_future(self.client.get("/api/whoami", headers={
            "Cookie": f"{ACCESS_COOKIE}={access}; {SESSION_COOKIE}={self.legacy}"}))

    def guest(self):
        return asyncio.ensure_future(self.client.get("/api/whoami"))


@pytest.fixture
def host(workers):
    issuer = TokenIssuer()
    host = Host(workers, issuer, KeyAddress(issuer.jwk))
    yield host
    host.address.release.set()


async def test_other_requests_are_served_while_the_keys_are_fetched(host):
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
    host.address.slow.set()
    members = [host.ask() for _ in range(20)]
    await asyncio.sleep(0.05)
    others = await asyncio.wait_for(asyncio.gather(*[host.guest() for _ in range(5)]), 1)
    assert [row.status_code for row in others] == [401] * 5
    # Work that needs a shared worker thread is not queued behind the wait.
    assert await asyncio.wait_for(asyncio.to_thread(lambda: "free"), 1) == "free"
    assert not any(task.done() for task in members), "the keys had not arrived yet"
    host.address.release.set()
    assert [row.status_code for row in await asyncio.gather(*members)] == [200] * 20
    assert host.address.calls == 1


async def test_valid_keys_answer_at_once_while_they_are_renewed(host):
    host.verifier._keys(True)
    until = host.verifier.until
    host.workers.clock[0] = until - 30
    host.address.slow.set()
    access = host.issuer.mint(iat=int(host.workers.clock[0]))
    rows = await asyncio.wait_for(asyncio.gather(*[host.ask(access) for _ in range(5)]), 1)
    assert [row.status_code for row in rows] == [200] * 5
    assert host.verifier.until == until, "answering must not extend the keys"
    host.address.release.set()
    for _ in range(100):
        if host.verifier.until > until:
            break
        await asyncio.sleep(0.01)
    assert host.verifier.until > until
    assert host.address.calls == 2


async def test_a_failed_renewal_keeps_valid_keys_and_then_refuses(host, capsys):
    host.verifier._keys(True)
    until = host.verifier.until
    host.address.down = True
    host.workers.clock[0] = until - 30
    access = host.issuer.mint(iat=int(host.workers.clock[0]))
    assert (await host.ask(access)).status_code == 200
    host.workers.clock[0] = until + 1
    refused = await host.ask(access)
    assert refused.status_code == 503
    assert refused.json()["error"]["code"] == "session_authority_unavailable"
    assert host.verifier.until == until
    assert access not in capsys.readouterr().out


async def test_all_who_waited_for_a_failed_fetch_are_refused_after_one_try(host):
    host.address.slow.set()
    host.address.down = True
    members = [host.ask() for _ in range(8)]
    await asyncio.sleep(0.05)
    host.address.release.set()
    assert [row.status_code for row in await asyncio.gather(*members)] == [503] * 8
    assert host.address.calls == 1


async def test_unknown_and_rotated_keys_wait_off_the_loop_with_the_same_answers(host):
    host.verifier._keys(True)
    host.workers.clock[0] += 10
    newer = TokenIssuer(kid="k-newer")
    host.address.slow.set()
    unknown = host.ask(TokenIssuer(kid="k-unknown").mint(iat=10_000))
    await asyncio.sleep(0.05)
    assert (await asyncio.wait_for(host.ask(), 1)).status_code == 200
    host.address.release.set()
    assert (await unknown).status_code == 401
    # Rotation: the new key is taken up, the retired one is no longer honoured.
    host.workers.clock[0] += 10
    host.address.jwks = [newer.jwk]
    assert (await host.ask(newer.mint(iat=10_000))).status_code == 200
    assert (await host.ask()).status_code == 401


async def test_revoked_expired_and_forged_logins_stay_refused(host):
    forged = TokenIssuer().mint(iat=10_000)
    assert (await host.ask(forged)).status_code == 401
    assert (await host.ask(host.issuer.mint(iat=9_000, exp=9_900))).status_code == 401
    assert (await host.ask()).status_code == 200
    await host.workers.cache.record_revocation(session_ids=(SID_ONE,), account_ids=(), user_ids=())
    assert (await host.ask()).status_code == 401


async def test_login_waits_without_stopping_the_loop_or_holding_threads(monkeypatch):
    monkeypatch.setitem(sys.modules, "padiem_auth_verify", VERIFY)
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
    issuer = TokenIssuer()
    address = KeyAddress(issuer.jwk)
    address.slow.set()
    login = cpython_shared_login.NativeTokenVerifier("b62")
    login._verifier.fetcher = address
    login._verifier.clock = lambda: 10_100.0
    logins = [asyncio.ensure_future(login.verify(issuer.mint(iat=10_000))) for _ in range(6)]
    await asyncio.sleep(0.05)
    assert await asyncio.wait_for(asyncio.to_thread(lambda: "free"), 1) == "free"
    address.release.set()
    assert {row["accountId"] for row in await asyncio.gather(*logins)} == {ACCOUNT_ID}
    assert address.calls == 1


async def test_logout_with_a_cold_key_cache_does_not_stop_the_loop(monkeypatch):
    issuer = TokenIssuer()
    address = KeyAddress(issuer.jwk)
    address.slow.set()
    verifier = VERIFY.Verifier("b62", fetcher=address, clock=lambda: 10_100.0)
    monkeypatch.setattr(auth_shadow_verify, "_get_shadow_verifier", lambda: verifier)
    monkeypatch.setattr(auth_routes, "decode_session_claims", lambda *_: SimpleNamespace(
        user_id=USER_ID, canonical_session_id=LEGACY_SID))

    async def done(*_args, **_kwargs):
        return True

    monkeypatch.setattr(auth_routes, "_invalidate_canonical_session_cache", done)
    request = SimpleNamespace(
        cookies={SESSION_COOKIE: "synthetic", ACCESS_COOKIE: issuer.mint(iat=10_000)},
        app=SimpleNamespace(state=SimpleNamespace(
            settings=object(), control_plane_identity_authority=SimpleNamespace(
                resolve_auth_session=done, revoke_auth_session=done))))
    auth_shadow_verify.clear_denylist_for_tests()
    leaving = asyncio.ensure_future(auth_routes._revoke_canonical_session(request))
    for _ in range(200):
        if address.calls:
            break
        await asyncio.sleep(0.005)
    assert address.calls == 1 and not leaving.done()
    address.release.set()
    assert await leaving is None
    assert auth_shadow_verify.is_denylisted(SID_ONE, ACCOUNT_ID)
    auth_shadow_verify.clear_denylist_for_tests()
