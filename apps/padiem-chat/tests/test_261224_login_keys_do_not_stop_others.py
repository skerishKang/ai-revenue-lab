"""A slow login-key address must not hold up requests that do not need it.

The verifier's keys come from one fixed address. While that address is slow the
event loop has to keep serving, requests that need the keys share one fetch, and
a request that already has valid keys is answered at once. Refusals stay as they
were: no usable key still means 503, an unknown key or a revoked login 401.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import sys
import threading
from types import SimpleNamespace

import httpx
import pytest

from app import auth_shadow_verify, cpython_shared_login
from app.auth import SESSION_COOKIE, create_session_token
from app.session_revocation_guard import ACCESS_COOKIE, LOCAL_VERIFY_LEEWAY_SECONDS
from tests.test_7078_b_local_session_verify import (  # noqa: F401 - fixture
    ACCOUNT_ID, LEGACY_SID, PUBLIC_BASE, SID_ONE, USER_ID, ForbidUpstreamAuthority,
    TokenIssuer, Verifier, _build_guarded_app, _verify_mod, sqlite_workers,
)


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
        self.verifier = Verifier(
            "b62", fetcher=address, clock=lambda: workers.clock[0],
            leeway_seconds=LOCAL_VERIFY_LEEWAY_SECONDS)
        self.app, settings = _build_guarded_app(
            local_verify=True, cache=workers.cache1, verifier=self.verifier,
            authority=ForbidUpstreamAuthority(), db=workers.d1_one)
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
def host(sqlite_workers):  # noqa: F811
    issuer = TokenIssuer()
    host = Host(sqlite_workers, issuer, KeyAddress(issuer.jwk))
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
    await host.workers.cache1.record_revocation(session_ids=(SID_ONE,), account_ids=(), user_ids=())
    assert (await host.ask()).status_code == 401


async def test_login_waits_without_stopping_the_loop_or_holding_threads(monkeypatch):
    monkeypatch.setitem(sys.modules, "padiem_auth_verify", _verify_mod)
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
    from app import auth_routes
    from tests.test_10034_behavior_changes_261219 import _prepare_revoke

    issuer = TokenIssuer()
    address = KeyAddress(issuer.jwk)
    address.slow.set()
    verifier = Verifier("b62", fetcher=address, clock=lambda: 10_100.0)
    monkeypatch.setattr(auth_shadow_verify, "_get_shadow_verifier", lambda: verifier)
    _authority, request = _prepare_revoke(monkeypatch)
    cookies = {**request.cookies, ACCESS_COOKIE: issuer.mint(iat=10_000)}
    request = SimpleNamespace(**{**vars(request), "cookies": cookies})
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
