from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.main import create_app
from app.usage_gate import InMemoryUsageCounterStore, UsageGate


FIXED_NOW = datetime(2026, 8, 26, 1, 2, 3, tzinfo=timezone.utc)
QUOTA_SALT = "b62-unit-test-quota-salt-not-a-real-secret-0001"
USER_MESSAGES = [{"role": "user", "content": "안녕하세요"}]


def _live_settings(**overrides):
    values = {
        "runtime_mode": "b14",
        "b14_base_url": "https://b14.example",
        "quota_salt": QUOTA_SALT,
        "anonymous_burst_limit": 4,
        "anonymous_daily_limit": 20,
        "user_burst_limit": 8,
        "user_daily_limit": 100,
        "global_daily_limit": 1000,
    }
    values.update(overrides)
    return Settings.from_values(**values)


def _success_payload():
    return {
        "choices": [{"message": {"role": "assistant", "content": "안녕하세요."}}],
        "business14": {
            "request_id": "b14req_usage_gate",
            "route_mode": "auto",
            "selected_model": "openrouter/free",
            "selected_provider": "OpenRouter",
        },
    }


@pytest.mark.asyncio
async def test_mock_runtime_consumes_zero_quota_even_when_store_is_bound():
    store = InMemoryUsageCounterStore()
    gate = UsageGate(Settings(runtime_mode="mock"), store, clock=lambda: FIXED_NOW)

    for _ in range(20):
        decision = await gate.authorize(raw_ip=None, user_id=None)
        assert decision.allowed is True

    assert store.consume_calls == 0
    assert store.counts == {}


@pytest.mark.asyncio
async def test_live_runtime_fails_closed_without_store_or_salt():
    missing_store = UsageGate(_live_settings(), None, clock=lambda: FIXED_NOW)
    decision = await missing_store.authorize(raw_ip="203.0.113.10", user_id=None)
    assert decision.allowed is False
    assert decision.code == "live_abuse_gate_unavailable"
    assert decision.status_code == 503

    no_salt = UsageGate(
        Settings.from_values(runtime_mode="b14", b14_base_url="https://b14.example"),
        InMemoryUsageCounterStore(),
        clock=lambda: FIXED_NOW,
    )
    decision = await no_salt.authorize(raw_ip="203.0.113.10", user_id=None)
    assert decision.allowed is False
    assert decision.code == "live_abuse_gate_unavailable"


@pytest.mark.asyncio
async def test_anonymous_subject_is_hashed_and_raw_ip_is_never_a_store_key():
    store = InMemoryUsageCounterStore()
    gate = UsageGate(_live_settings(), store, clock=lambda: FIXED_NOW)
    raw_ip = "203.0.113.10"

    decision = await gate.authorize(raw_ip=raw_ip, user_id=None)

    assert decision.allowed is True
    joined_keys = " ".join(str(key) for key in store.counts)
    assert raw_ip not in joined_keys
    anonymous_keys = [key[1] for key in store.counts if key[0] == "anonymous"]
    assert anonymous_keys
    assert all(value.startswith("anon_") and len(value) == 69 for value in anonymous_keys)


@pytest.mark.asyncio
async def test_missing_or_invalid_anonymous_ip_fails_closed_before_store_use():
    for raw_ip in (None, "", "not-an-ip"):
        store = InMemoryUsageCounterStore()
        gate = UsageGate(_live_settings(), store, clock=lambda: FIXED_NOW)
        decision = await gate.authorize(raw_ip=raw_ip, user_id=None)
        assert decision.allowed is False
        assert decision.code == "live_identity_unavailable"
        assert decision.status_code == 503
        assert store.consume_calls == 0


@pytest.mark.asyncio
async def test_anonymous_burst_limit_denies_fifth_request_and_refunds_other_buckets():
    store = InMemoryUsageCounterStore()
    gate = UsageGate(_live_settings(anonymous_burst_limit=4), store, clock=lambda: FIXED_NOW)

    results = [await gate.authorize(raw_ip="203.0.113.10", user_id=None) for _ in range(5)]

    assert all(item.allowed for item in results[:4])
    assert results[4].allowed is False
    assert results[4].code == "rate_limited"
    assert results[4].status_code == 429
    assert results[4].retry_after_seconds == 60
    daily_counts = [value for key, value in store.counts.items() if key[0] == "anonymous" and key[2] == "day"]
    assert daily_counts == [4]
    global_counts = [value for key, value in store.counts.items() if key[0] == "global"]
    assert global_counts == [4]


@pytest.mark.asyncio
async def test_signed_in_user_has_distinct_limits_and_does_not_require_ip():
    store = InMemoryUsageCounterStore()
    gate = UsageGate(_live_settings(user_burst_limit=2, user_daily_limit=3), store, clock=lambda: FIXED_NOW)

    first = await gate.authorize(raw_ip=None, user_id="usr_0123456789abcdef0123456789abcdef")
    second = await gate.authorize(raw_ip=None, user_id="usr_0123456789abcdef0123456789abcdef")
    third = await gate.authorize(raw_ip=None, user_id="usr_0123456789abcdef0123456789abcdef")

    assert first.allowed and second.allowed
    assert third.allowed is False
    assert third.code == "rate_limited"
    assert any(key[0] == "user" and key[1].startswith("usr_") for key in store.counts)
    assert not any(key[0] == "anonymous" for key in store.counts)


@pytest.mark.asyncio
async def test_daily_and_global_limits_are_finite_and_fail_closed():
    daily_store = InMemoryUsageCounterStore()
    daily_gate = UsageGate(
        _live_settings(anonymous_burst_limit=10, anonymous_daily_limit=2),
        daily_store,
        clock=lambda: FIXED_NOW,
    )
    assert (await daily_gate.authorize(raw_ip="203.0.113.20", user_id=None)).allowed
    assert (await daily_gate.authorize(raw_ip="203.0.113.20", user_id=None)).allowed
    denied_daily = await daily_gate.authorize(raw_ip="203.0.113.20", user_id=None)
    assert denied_daily.allowed is False
    assert denied_daily.code == "quota_exhausted"

    global_store = InMemoryUsageCounterStore()
    global_gate = UsageGate(
        _live_settings(anonymous_burst_limit=10, anonymous_daily_limit=10, global_daily_limit=1),
        global_store,
        clock=lambda: FIXED_NOW,
    )
    assert (await global_gate.authorize(raw_ip="203.0.113.21", user_id=None)).allowed
    denied_global = await global_gate.authorize(raw_ip="203.0.113.22", user_id=None)
    assert denied_global.allowed is False
    assert denied_global.code == "service_limit_reached"


@pytest.mark.asyncio
async def test_api_guest_is_refused_before_the_usage_gate_and_b14():
    provider_calls = 0

    async def handler(request):
        nonlocal provider_calls
        provider_calls += 1
        return httpx.Response(200, json=_success_payload())

    store = InMemoryUsageCounterStore()
    app = create_app(
        _live_settings(anonymous_burst_limit=1),
        transport=httpx.MockTransport(handler),
        usage_store=store,
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post(
            "/api/chat",
            json={"messages": USER_MESSAGES},
            headers={"cf-connecting-ip": "203.0.113.30"},
        )
        second = await client.post(
            "/api/chat",
            json={"messages": USER_MESSAGES},
            headers={"cf-connecting-ip": "203.0.113.30"},
        )

    assert first.status_code == 401
    assert second.status_code == 401
    assert first.json()["error"]["code"] == "login_required"
    assert provider_calls == 0
    assert store.consume_calls == 0


@pytest.mark.asyncio
async def test_api_signed_in_request_without_public_ip_still_reaches_the_model(monkeypatch):
    from app import chat_routes

    monkeypatch.setattr(chat_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_routes, "current_user_id", lambda request: "usr_" + "7" * 32)
    provider_calls = 0

    async def handler(request):
        nonlocal provider_calls
        provider_calls += 1
        return httpx.Response(200, json=_success_payload())

    store = InMemoryUsageCounterStore()
    app = create_app(
        _live_settings(user_burst_limit=1),
        transport=httpx.MockTransport(handler),
        usage_store=store,
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        allowed = await client.post("/api/chat", json={"messages": USER_MESSAGES})
        denied = await client.post("/api/chat", json={"messages": USER_MESSAGES})

    assert allowed.status_code == 200
    assert denied.status_code == 429
    assert denied.json()["error"]["code"] == "rate_limited"
    assert denied.headers["retry-after"] == "60"
    assert provider_calls == 1


@pytest.mark.asyncio
async def test_health_reports_truthful_abuse_gate_readiness_without_secret_values():
    live_app = create_app(_live_settings(), usage_store=InMemoryUsageCounterStore())
    mock_app = create_app(Settings(runtime_mode="mock"))

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=live_app), base_url="http://test") as client:
        live = (await client.get("/health")).json()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mock_app), base_url="http://test") as client:
        mock = (await client.get("/health")).json()

    assert live["quota_store_bound"] is True
    assert live["live_abuse_gate_ready"] is True
    assert live["live_enabled"] is True
    assert mock["quota_store_bound"] is False
    assert mock["live_abuse_gate_ready"] is False
    assert mock["live_enabled"] is False
    assert QUOTA_SALT not in str(live)


TESTER_UID = "usr_" + "a" * 32
ADMIN_UID = "usr_" + "b" * 32
REGULAR_UID = "usr_" + "c" * 32
DAY_BUCKET = "2026-08-26T00:00:00Z"


async def _exempt_check(uid):
    return uid in {TESTER_UID, ADMIN_UID}


@pytest.mark.asyncio
async def test_ai_tester_and_admin_pass_beyond_daily_100_and_still_record():
    store = InMemoryUsageCounterStore()
    gate = UsageGate(
        _live_settings(user_burst_limit=1000, user_daily_limit=100),
        store, clock=lambda: FIXED_NOW, exempt_check=_exempt_check,
    )

    for uid in (TESTER_UID, ADMIN_UID):
        for _ in range(101):
            decision = await gate.authorize(raw_ip=None, user_id=uid)
            assert decision.allowed is True

    assert store.counts[("user", TESTER_UID, "day", DAY_BUCKET)] == 101
    assert store.counts[("user", ADMIN_UID, "day", DAY_BUCKET)] == 101
    assert store.counts[("global", "global", "global_day", DAY_BUCKET)] == 202


@pytest.mark.asyncio
async def test_regular_user_still_blocked_at_daily_100():
    store = InMemoryUsageCounterStore()
    gate = UsageGate(
        _live_settings(user_burst_limit=1000, user_daily_limit=100),
        store, clock=lambda: FIXED_NOW, exempt_check=_exempt_check,
    )

    for _ in range(100):
        assert (await gate.authorize(raw_ip=None, user_id=REGULAR_UID)).allowed is True
    denied = await gate.authorize(raw_ip=None, user_id=REGULAR_UID)

    assert denied.allowed is False
    assert denied.code == "quota_exhausted"
    assert denied.status_code == 429
    assert store.counts[("user", REGULAR_UID, "day", DAY_BUCKET)] == 100


@pytest.mark.asyncio
async def test_exempt_conversion_passes_beyond_grade_limit_and_records():
    store = InMemoryUsageCounterStore()
    gate = UsageGate(
        _live_settings(conversion_daily_limits={"free": 1}),
        store, clock=lambda: FIXED_NOW, exempt_check=_exempt_check,
    )

    for _ in range(2):
        decision = await gate.authorize_conversion(user_id=TESTER_UID, grade="free")
        assert decision.allowed is True
    assert store.counts[("user", TESTER_UID, "conversion_day", DAY_BUCKET)] == 2

    regular_store = InMemoryUsageCounterStore()
    regular_gate = UsageGate(
        _live_settings(conversion_daily_limits={"free": 1}),
        regular_store, clock=lambda: FIXED_NOW, exempt_check=_exempt_check,
    )
    assert (await regular_gate.authorize_conversion(user_id=REGULAR_UID, grade="free")).allowed is True
    denied = await regular_gate.authorize_conversion(user_id=REGULAR_UID, grade="free")
    assert denied.allowed is False
    assert denied.code == "conversion_quota_exhausted"


@pytest.mark.asyncio
async def test_dispatch_wrapper_forwards_unlimited():
    from app.dispatch_quota import DispatchAwareUsageCounterStore
    from app.usage_gate import UsageDecision

    seen = {}

    class FakeStore:
        async def consume(self, **kwargs):
            seen.update(kwargs)
            return UsageDecision(allowed=True, subject_type="user", bucket_type="day", count=1)

    wrapper = DispatchAwareUsageCounterStore(FakeStore())
    decision = await wrapper.consume(
        subject_type="user", subject_key=TESTER_UID,
        minute_bucket="m", day_bucket=DAY_BUCKET,
        burst_limit=8, daily_limit=100, global_daily_limit=1000,
        updated_at="2026-08-26T01:02:03Z", unlimited=True,
    )

    assert decision.allowed is True
    assert seen["unlimited"] is True


@pytest.mark.asyncio
async def test_exemption_resolver_reads_ai_tester_flag_and_admin_role():
    from app.usage_exemption import make_usage_exempt_check

    class FakeStatement:
        def __init__(self, row):
            self._row = row

        def bind(self, *params):
            return self

        async def first(self):
            return self._row

    class FakeDb:
        def __init__(self, rows):
            self._rows = rows

        def prepare(self, sql):
            return FakeStatement(self._rows.get(sql))

    class FakeAuthority:
        async def is_b66_platform_admin(self, user_id):
            return user_id == ADMIN_UID

    tester_row = {"ai_tester": 1}
    regular_row = {"ai_tester": 0}
    check = make_usage_exempt_check(
        FakeDb({"SELECT ai_tester FROM users WHERE id=?": tester_row}), FakeAuthority())
    assert await check(TESTER_UID) is True

    check = make_usage_exempt_check(
        FakeDb({"SELECT ai_tester FROM users WHERE id=?": regular_row}), FakeAuthority())
    assert await check(ADMIN_UID) is True
    assert await check(REGULAR_UID) is False


PLUS_UID = "usr_" + "d" * 32
PRO_UID = "usr_" + "e" * 32
PAID_MAX_UID = "usr_" + "f" * 32
PENDING_MAX_UID = "usr_" + "1" * 32
FREE_UID = "usr_" + "2" * 32


def _paid_tier_check(rows):
    from app.usage_exemption import make_usage_exempt_check

    class FakeStatement:
        def __init__(self, row):
            self._row = row

        def bind(self, *params):
            return self

        async def first(self):
            return self._row

    class FakeDb:
        def __init__(self, rows_by_sql):
            self._rows = rows_by_sql

        def prepare(self, sql):
            return FakeStatement(self._rows.get(sql))

    class FakeAuthority:
        async def is_b66_platform_admin(self, user_id):
            return False

    class FakeMemberStore:
        def __init__(self, access_rows):
            self._rows = access_rows

        async def runtime_access(self, user_id):
            return self._rows.get(user_id)

    return make_usage_exempt_check(
        FakeDb({"SELECT ai_tester FROM users WHERE id=?": {"ai_tester": 0}}),
        FakeAuthority(),
        member_store=FakeMemberStore(rows),
    )


@pytest.mark.asyncio
async def test_exemption_resolver_exempts_only_approved_paid_tiers():
    from app.usage_exemption import make_usage_exempt_check

    check = _paid_tier_check({
        PLUS_UID: {"status": "approved", "tier": "plus"},
        PRO_UID: {"status": "approved", "tier": "pro"},
        PAID_MAX_UID: {"status": "approved", "tier": "max"},
        PENDING_MAX_UID: {"status": "pending", "tier": "max"},
        FREE_UID: {"status": "approved", "tier": "free"},
    })
    assert await check(PLUS_UID) is True
    assert await check(PRO_UID) is True
    assert await check(PAID_MAX_UID) is True
    assert await check(PENDING_MAX_UID) is False
    assert await check(FREE_UID) is False
    assert await check(REGULAR_UID) is False

    class BrokenMemberStore:
        async def runtime_access(self, user_id):
            raise RuntimeError("unavailable")

    broken = make_usage_exempt_check(None, None, member_store=BrokenMemberStore())
    assert await broken(PAID_MAX_UID) is False


@pytest.mark.asyncio
async def test_approved_paid_member_passes_beyond_daily_100_and_still_records():
    check = _paid_tier_check({
        PLUS_UID: {"status": "approved", "tier": "plus"},
        PRO_UID: {"status": "approved", "tier": "pro"},
        PAID_MAX_UID: {"status": "approved", "tier": "max"},
        PENDING_MAX_UID: {"status": "pending", "tier": "max"},
        FREE_UID: {"status": "approved", "tier": "free"},
    })
    store = InMemoryUsageCounterStore()
    gate = UsageGate(
        _live_settings(user_burst_limit=1000, user_daily_limit=100),
        store, clock=lambda: FIXED_NOW, exempt_check=check,
    )

    for uid in (PLUS_UID, PRO_UID, PAID_MAX_UID):
        for _ in range(101):
            decision = await gate.authorize(raw_ip=None, user_id=uid)
            assert decision.allowed is True

    assert store.counts[("user", PLUS_UID, "day", DAY_BUCKET)] == 101
    assert store.counts[("user", PRO_UID, "day", DAY_BUCKET)] == 101
    assert store.counts[("user", PAID_MAX_UID, "day", DAY_BUCKET)] == 101
    assert store.counts[("global", "global", "global_day", DAY_BUCKET)] == 303

    for uid in (PENDING_MAX_UID, FREE_UID):
        for _ in range(100):
            assert (await gate.authorize(raw_ip=None, user_id=uid)).allowed is True
        denied = await gate.authorize(raw_ip=None, user_id=uid)
        assert denied.allowed is False
        assert denied.code == "quota_exhausted"
        assert store.counts[("user", uid, "day", DAY_BUCKET)] == 100


@pytest.mark.asyncio
async def test_approved_paid_member_passes_minute_and_global_limits_and_still_records():
    check = _paid_tier_check({
        PAID_MAX_UID: {"status": "approved", "tier": "max"},
        FREE_UID: {"status": "approved", "tier": "free"},
    })
    minute_bucket = "2026-08-26T01:02:00Z"
    store = InMemoryUsageCounterStore()
    gate = UsageGate(
        _live_settings(user_burst_limit=2, user_daily_limit=100, global_daily_limit=3),
        store, clock=lambda: FIXED_NOW, exempt_check=check,
    )

    for _ in range(4):
        assert (await gate.authorize(raw_ip=None, user_id=PAID_MAX_UID)).allowed is True
    assert store.counts[("user", PAID_MAX_UID, "minute", minute_bucket)] == 4
    assert store.counts[("user", PAID_MAX_UID, "day", DAY_BUCKET)] == 4
    assert store.counts[("global", "global", "global_day", DAY_BUCKET)] == 4

    free_store = InMemoryUsageCounterStore()
    free_gate = UsageGate(
        _live_settings(user_burst_limit=2, user_daily_limit=100, global_daily_limit=3),
        free_store, clock=lambda: FIXED_NOW, exempt_check=check,
    )
    assert (await free_gate.authorize(raw_ip=None, user_id=FREE_UID)).allowed is True
    assert (await free_gate.authorize(raw_ip=None, user_id=FREE_UID)).allowed is True
    denied = await free_gate.authorize(raw_ip=None, user_id=FREE_UID)
    assert denied.allowed is False
    assert denied.code == "rate_limited"


@pytest.mark.asyncio
async def test_approved_paid_member_passes_conversion_limit_and_pending_max_is_blocked():
    check = _paid_tier_check({
        PAID_MAX_UID: {"status": "approved", "tier": "max"},
        PENDING_MAX_UID: {"status": "pending", "tier": "max"},
    })
    store = InMemoryUsageCounterStore()
    gate = UsageGate(
        _live_settings(conversion_daily_limits={"free": 1, "max": 1}),
        store, clock=lambda: FIXED_NOW, exempt_check=check,
    )

    for _ in range(2):
        assert (await gate.authorize_conversion(user_id=PAID_MAX_UID, grade="max")).allowed is True
    assert store.counts[("user", PAID_MAX_UID, "conversion_day", DAY_BUCKET)] == 2

    pending_store = InMemoryUsageCounterStore()
    pending_gate = UsageGate(
        _live_settings(conversion_daily_limits={"free": 1, "max": 1}),
        pending_store, clock=lambda: FIXED_NOW, exempt_check=check,
    )
    assert (await pending_gate.authorize_conversion(user_id=PENDING_MAX_UID, grade="max")).allowed is True
    denied = await pending_gate.authorize_conversion(user_id=PENDING_MAX_UID, grade="max")
    assert denied.allowed is False
    assert denied.code == "conversion_quota_exhausted"
    assert pending_store.counts[("user", PENDING_MAX_UID, "conversion_day", DAY_BUCKET)] == 1


def test_quota_migration_contains_accounting_metadata_only():
    root = Path(__file__).resolve().parents[1]
    sql = (root / "migrations/005_live_usage_quota.sql").read_text(encoding="utf-8").lower()
    assert "live_usage_buckets" in sql
    assert "subject_type" in sql
    assert "subject_key" in sql
    assert "bucket_type" in sql
    assert "request_count" in sql
    for forbidden_column in (
        "prompt_text",
        "assistant_text",
        "raw_ip",
        "oauth_token",
        "provider_key",
        "attachment_bytes",
        "upstream_response",
    ):
        assert forbidden_column not in sql
