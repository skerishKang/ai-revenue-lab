"""공통 로그인 마무리에서 서로 필요 없는 확인은 함께 보내고 토큰은 한 번만 검증한다.

운영 기록의 이름 없는 시간을 줄이려면 먼저 확인해야 한다:
- 두 제품의 정규 세션 확인은 서로의 결과를 쓰지 않으므로 함께 보내야 하고,
  걸린 시간은 둘의 합이 아니라 가장 긴 하나만큼이어야 한다.
- 같은 요청에서 같은 access 토큰을 두 번 검증하지 않고 한 번만 검증한다.
- 함께 보낸 확인 하나가 실패해도 지금과 같은 결과(세션·쿠키 없음 또는 기존의
  실패 처리 그대로)여야 하고, 다른 확인이 뒤에 남지 않아야 한다.
"""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
from starlette.responses import RedirectResponse

from app import cpython_shared_login
from app.config import Settings
from app.history import _user_id
from app.request_timing import STAGES, measure, start_timing, reset_timing
from app.shared_auth_compare_flow import _b64
from app.shared_login_flow import ACCESS_COOKIE, STATE_COOKIE, SharedLoginFlow


ACCOUNT = "sub_synthetic_login_parallel_identity"
GOOGLE_SUBJECT = "synthetic-login-parallel-subject"
ACCESS = "synthetic-parallel-access-not-for-logs"
REFRESH = "synthetic-parallel-refresh-not-for-logs"
CODE = "synthetic-parallel-code-not-for-logs"
PROFILE = {"email": "synthetic-parallel@example.invalid", "email_verified": True,
           "name": "Synthetic Parallel Name", "picture": ""}
PRODUCTS = ("b62", "b54-padiem-claw")
# 0.5초 지연을 둔 대역: 함께 보내면 가장 긴 하나(0.6초)만큼, 차례로 보내면 합(1.2초).
DELAY_SECONDS = 0.6
DEADLINE_SECONDS = 15.0
GATHER_CEILING_SECONDS = 1.05


class Crypto:
    async def sign(self, key, data):
        return b"x" * 64


class CountingVerifier:
    """한 요청에서 같은 토큰을 몇 번 검증하는지 센다."""

    def __init__(self, *, claims=None):
        self.calls = []
        self.claims = claims or {
            "accountId": ACCOUNT, "expiresAt": 2000, "sessionId": "synthetic-session",
            "amr": ["pwd"],
        }

    async def verify(self, token):
        self.calls.append(token)
        return dict(self.claims)


class StubAuthority:
    """정규 세션 확인 두 개를 대역으로 답한다."""

    def __init__(self, *, delay=0.0, failing_product=None, mapping_error=None):
        self.delay = delay
        self.failing_product = failing_product
        self.mapping_error = mapping_error
        self.probes = []
        self.established = []
        self.mapping_calls = []

    async def resolve_product_user_for_subject(self, *, product_id, canonical_subject_id):
        self.mapping_calls.append(product_id)
        if self.mapping_error is not None:
            raise self.mapping_error
        return _user_id(GOOGLE_SUBJECT)

    async def resolve_current_auth_session(self, *, product_id, product_user_id):
        self.probes.append(product_id)
        if self.delay:
            await asyncio.sleep(self.delay)
        if product_id == self.failing_product:
            raise RuntimeError("synthetic probe failure")
        return SimpleNamespace(product_id=product_id, product_user_id=product_user_id)

    async def establish_auth_session(self, **kwargs):
        self.established.append(kwargs.get("product_id"))
        raise AssertionError("no session may be established when one already resolved")


class StubCache:
    def __init__(self):
        self.records = []

    async def get_or_load(self, kind, owner_id, session_id, loader):
        user_id, _expires = await loader()
        return user_id

    async def get_or_load_account_link(self, subject, loader):
        return (await loader())[0]

    async def record_allowed_session(self, **kwargs):
        self.records.append(kwargs)


class StubStore:
    def __init__(self):
        self.rows = []

    async def upsert_shared_user(self, user_id, account_id, email, name, picture):
        self.rows.append((user_id, account_id))


def request(query="", cookie=""):
    from starlette.requests import Request
    return Request({"type": "http", "method": "GET", "path": "/auth/shared/callback",
                    "query_string": query.encode(), "headers": [(b"cookie", cookie.encode())]})


async def exchange(*args, **kwargs):
    return {"access_token": ACCESS, "refresh_token": REFRESH,
            "account_id": ACCOUNT, "profile": dict(PROFILE)}


def make_app(*, cache, store, verifier):
    settings = Settings.from_values(
        runtime_mode="mock", auth_mode="off",
        session_secret="synthetic-session-secret-not-for-logs-0001",
        local_verify_enabled=True,
    )
    state = SimpleNamespace(
        settings=settings, history_store=store, auth_validation_cache=cache,
        local_token_verifier=None,
    )
    return SimpleNamespace(state=state)


def host_flow(*, authority, verifier, monkeypatch, lifetime=3600):
    monkeypatch.setattr(cpython_shared_login, "NativeTokenVerifier", lambda audience: verifier)
    monkeypatch.setattr(cpython_shared_login, "NativeES256Signer", Crypto)
    monkeypatch.setattr(cpython_shared_login, "exchange_with_httpx", exchange)
    flow = cpython_shared_login.create_host_shared_login_flow({
        "PADIEM_CHAT_SHARED_LOGIN_ENABLED": "true",
        "PADIEM_CHAT_SHARED_AUTH_CLIENT_PRIVATE_JWK": json.dumps(
            {"kty": "EC", "crv": "P-256", "x": "x", "y": "y", "d": "d"}),
        "PADIEM_CHAT_SHARED_AUTH_COMPARE_STATE_KEY": _b64(b"x" * 32),
        "PADIEM_CHAT_SHARED_AUTH_CLIENT_KID": "synthetic",
    }, authority, "https://chat.padiem.net",
        canonical_session_lifetime_seconds=lifetime)
    assert flow is not None
    flow.clock = lambda: 1000
    flow.auth._clock = lambda: 1000
    return flow


async def callback(flow, app):
    start = await flow.start_login(request())
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    call = request(urlencode({"state": state, "code": CODE}),
                   start.headers["set-cookie"].split(";", 1)[0])
    call.scope["app"] = app
    return call


async def run_finish(flow, app):
    call = await callback(flow, app)
    return await asyncio.wait_for(flow.finish_login(call), timeout=DEADLINE_SECONDS)


@pytest.mark.asyncio
async def test_the_two_canonical_session_probes_travel_together(monkeypatch):
    authority = StubAuthority(delay=DELAY_SECONDS)
    verifier = CountingVerifier()
    cache, store = StubCache(), StubStore()
    app = make_app(cache=cache, store=store, verifier=verifier)
    flow = host_flow(authority=authority, verifier=verifier, monkeypatch=monkeypatch)

    started = time.monotonic()
    response = await run_finish(flow, app)
    elapsed = time.monotonic() - started

    assert response.status_code == 302
    assert sorted(authority.probes) == sorted(PRODUCTS)
    assert authority.established == []
    # 함께 보낸 것이 합(1.2초)이 아니라 가장 긴 하나(0.6초)만큼 걸린다.
    assert elapsed >= DELAY_SECONDS
    assert elapsed < GATHER_CEILING_SECONDS, elapsed


@pytest.mark.asyncio
async def test_the_access_token_is_verified_once_per_login(monkeypatch):
    authority = StubAuthority()
    verifier = CountingVerifier()
    cache, store = StubCache(), StubStore()
    app = make_app(cache=cache, store=store, verifier=verifier)
    flow = host_flow(authority=authority, verifier=verifier, monkeypatch=monkeypatch)

    response = await run_finish(flow, app)

    assert response.status_code == 302
    assert any(cookie.startswith(ACCESS_COOKIE + "=" + ACCESS + ";")
               for cookie in response.headers.getlist("set-cookie"))
    assert verifier.calls == [ACCESS]
    assert len(cache.records) == 1 and len(store.rows) == 1


@pytest.mark.asyncio
async def test_a_second_login_verifies_again_and_keeps_nothing_from_the_first(monkeypatch):
    """검증 결과는 요청 안에서만 다시 쓰고 요청 사이로 넘기지 않는다."""
    authority = StubAuthority()
    verifier = CountingVerifier()
    cache, store = StubCache(), StubStore()
    app = make_app(cache=cache, store=store, verifier=verifier)
    flow = host_flow(authority=authority, verifier=verifier, monkeypatch=monkeypatch)

    assert (await run_finish(flow, app)).status_code == 302
    assert (await run_finish(flow, app)).status_code == 302

    assert verifier.calls == [ACCESS, ACCESS]


@pytest.mark.asyncio
async def test_one_failed_probe_leaves_the_other_answer_and_no_leftover_task(monkeypatch):
    authority = StubAuthority(delay=DELAY_SECONDS, failing_product="b62")
    verifier = CountingVerifier()
    cache, store = StubCache(), StubStore()
    app = make_app(cache=cache, store=store, verifier=verifier)
    flow = host_flow(authority=authority, verifier=verifier, monkeypatch=monkeypatch)
    before = asyncio.all_tasks()

    started = time.monotonic()
    response = await run_finish(flow, app)
    elapsed = time.monotonic() - started
    leftover = asyncio.all_tasks() - before

    # 하나가 실패해도 세션 갱신은 원래처럼 곁가지다: 로그인은 그대로 끝난다.
    assert response.status_code == 302
    assert any(cookie.startswith(ACCESS_COOKIE + "=" + ACCESS + ";")
               for cookie in response.headers.getlist("set-cookie"))
    # 실패한 제품은 아무것도 만들지 않고, 성공한 제품도 새로 만들 것이 없다.
    assert sorted(authority.probes) == sorted(PRODUCTS)
    assert authority.established == []
    assert elapsed < GATHER_CEILING_SECONDS, elapsed
    assert not leftover


@pytest.mark.asyncio
async def test_a_failed_gating_check_still_refuses_the_login_without_cookies(monkeypatch):
    """함께 보내는 확인이 있어도 로그인을 막는 확인이 실패하면 지금처럼 거절한다."""
    authority = StubAuthority(mapping_error=RuntimeError("synthetic mapping outage"))
    verifier = CountingVerifier()
    cache, store = StubCache(), StubStore()
    app = make_app(cache=cache, store=store, verifier=verifier)
    flow = host_flow(authority=authority, verifier=verifier, monkeypatch=monkeypatch)
    before = asyncio.all_tasks()

    response = await run_finish(flow, app)

    assert response.status_code == 503
    assert not any(cookie.startswith(ACCESS_COOKIE + "=")
                   for cookie in response.headers.getlist("set-cookie"))
    # 계정 확인이 실패하면 세션 확인도, 프로필 쓰기도 시작되지 않는다.
    assert authority.probes == []
    assert authority.established == []
    assert store.rows == [] and cache.records == []
    assert verifier.calls == [ACCESS]
    assert not (asyncio.all_tasks() - before)


@pytest.mark.asyncio
async def test_finish_login_stages_are_named_in_the_existing_timing_record(monkeypatch):
    """새 기록 줄이 아니라 기존 timings_ms의 단계 이름으로 나눈다."""
    authority = StubAuthority()
    verifier = CountingVerifier()
    cache, store = StubCache(), StubStore()
    app = make_app(cache=cache, store=store, verifier=verifier)
    flow = host_flow(authority=authority, verifier=verifier, monkeypatch=monkeypatch)
    assert {"login_token_exchange", "login_account_resolve"} <= set(STAGES)

    timing, token = start_timing()
    try:
        assert (await run_finish(flow, app)).status_code == 302
    finally:
        snapshot = timing.snapshot()
        reset_timing(token)

    assert set(snapshot) == set(STAGES)
    for stage in ("login_validate_flow", "login_client_assertion", "login_token_exchange",
                  "login_account_resolve", "login_profile_provision",
                  "login_session_issue", "login_after_issue"):
        assert snapshot[stage] > 0, (stage, snapshot)


def test_measure_records_into_the_one_request_record_only():
    timing, token = start_timing()
    try:
        with measure("login_token_exchange"):
            time.sleep(0.01)
        snapshot = timing.snapshot()
    finally:
        reset_timing(token)
    assert snapshot["login_token_exchange"] > 0
    assert sum(value for key, value in snapshot.items()
               if key != "login_token_exchange") == 0
