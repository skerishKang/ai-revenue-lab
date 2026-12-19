"""#9864 PR2: 관리자만 공용·등급별 키를 맨 뒤 대체 후보로 등록한다.

모든 키는 가짜 값이다. 공급처 호출은 MockTransport, B14 등록은 가짜 소스로
막는다. 회원의 공용·등급별 요청은 검증 호출 전에 403이어야 하고, 관리자의
등록은 BYOK 저장소가 아니라 B14 프로바이더 등록 경로로만 가야 하며, 검증이
실패하면 어디에도 저장되지 않아야 한다.
"""
from __future__ import annotations

import pytest

from _support import byok_product_e2e as support

OWNER = support.OWNER
PROVIDER = "openai"
RAW_KEY = "sk-test-9864-owner-key-AAAA1111"
MASKED_KEY = f"{RAW_KEY[:4]}…{RAW_KEY[-4:]}"
ALL_TIERS = ["free", "plus", "pro", "max"]

NEW_MIGRATIONS = (
    "161_byok_key_first4.sql",
    "162_byok_credential_events.sql",
    "169_byok_credential_event_scope_tier.sql",
)


@pytest.fixture
def migrations(monkeypatch):
    monkeypatch.setattr(support, "MIGRATIONS", support.MIGRATIONS + NEW_MIGRATIONS)


def models_upstream(request):
    if request.url.path.endswith("/models"):
        return support.httpx.Response(
            200, json={"data": [{"id": "gpt-test-a"}, {"id": "gpt-test-b"}]})
    return support.httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})


def refusing(request):
    return support.httpx.Response(
        401, json={"error": {"message": f"invalid key {RAW_KEY}", "code": "bad_key"}})


class AdminRoleStore:
    async def role_for(self, user_id: str) -> str:
        return "ADMIN"


class FakeB14Source:
    """Records the relayed provider-register call; answers like B14 does."""

    def __init__(self, *, registered=True):
        self.registered = registered
        self.calls: list[tuple[str, dict]] = []

    async def call(self, path, payload=None, **_kwargs):
        self.calls.append((path, payload or {}))
        test = {"status": "PASS", "latency_ms": 3} if self.registered else {
            "status": "BLOCKED", "reason": "authentication_failed", "latency_ms": 3}
        body = {
            "ok": True, "registered": self.registered, "provider_id": PROVIDER,
            "slot_number": 9, "slot": "PADIEM_B14_CREDENTIAL_09", "configured": True,
            "test": test,
        }
        if self.registered:
            body["fallback"] = {
                "tiers": (payload or {}).get("fallback", {}).get("tiers", []),
                "model_id": f"{PROVIDER}/gpt-test-a",
                "rank_position": "last_fallback",
            }
        return 200, body


def build(recorder=None, *, admin=False, source=None):
    recorder = support.ProviderRecorder(models_upstream if recorder is None else recorder)
    app, d1, _history, store, recorder = support.build_app(recorder)
    if admin:
        app.state.platform_admin_role_store = AdminRoleStore()
    app.state.b14_model_ops_source = source if source is not None else FakeB14Source()
    return app, d1, store, recorder


def audit_rows(d1) -> list[dict]:
    return [
        dict(row) for row in d1.conn.execute(
            "SELECT user_id,provider_id,action,result,scope,tier,created_at "
            "FROM chat_custom_credential_events ORDER BY rowid")
    ]


@pytest.mark.asyncio
async def test_member_shared_and_tier_forbidden_before_any_probe(migrations):
    source = FakeB14Source()
    app, d1, store, recorder = build(source=source)

    put = await support.request(
        app, "PUT", "/api/chat/custom/credential", uid=OWNER,
        json_body={"provider": PROVIDER, "api_key": RAW_KEY, "scope": "shared"})
    assert put.status_code == 403, put.text
    assert put.json()["error"]["code"] == "key_registration_scope_forbidden"
    assert RAW_KEY not in put.text

    register = await support.request(
        app, "POST", "/api/byok/register", uid=OWNER,
        json_body={"key": RAW_KEY, "scope": "tier", "tier": "pro"})
    assert register.status_code == 403, register.text
    assert register.json()["error"]["code"] == "key_registration_scope_forbidden"

    assert recorder.requests == [], "scope refusal must happen before any provider probe"
    assert source.calls == []
    assert await store.api_key(OWNER, PROVIDER) is None
    rows = audit_rows(d1)
    assert [(r["action"], r["result"], r["scope"], r["tier"]) for r in rows] == [
        ("register", "failure", "shared", None),
        ("register", "failure", "tier", "pro"),
    ]
    assert RAW_KEY not in repr(rows)


@pytest.mark.asyncio
async def test_admin_shared_put_relays_to_b14_last_fallback_without_byok_save(migrations):
    source = FakeB14Source()
    app, d1, store, recorder = build(admin=True, source=source)

    response = await support.request(
        app, "PUT", "/api/chat/custom/credential", uid=OWNER,
        json_body={"provider": PROVIDER, "api_key": RAW_KEY, "scope": "shared"})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    assert payload["scope"] == "shared"
    assert payload["tiers"] == ALL_TIERS
    assert payload["rank_position"] == "last_fallback"
    assert RAW_KEY not in response.text

    assert len(source.calls) == 1
    path, sent = source.calls[0]
    assert path.endswith("/provider-register")
    assert sent["provider"]["provider_id"] == PROVIDER
    assert sent["fallback"]["tiers"] == ALL_TIERS
    assert sent["fallback"]["upstream_model"] == "gpt-test-a"
    assert sent["actor_id"] == OWNER
    # 공용 등록은 회원 BYOK 저장소로 몰래 새지 않는다.
    assert await store.api_key(OWNER, PROVIDER) is None

    rows = audit_rows(d1)
    assert [(r["action"], r["result"], r["scope"], r["tier"]) for r in rows] == [
        ("register", "success", "shared", None)]
    assert RAW_KEY not in repr(rows) and RAW_KEY[:12] not in repr(rows)


@pytest.mark.asyncio
async def test_admin_tier_detect_register_appends_only_that_tier(migrations):
    source = FakeB14Source()
    app, d1, store, recorder = build(admin=True, source=source)

    response = await support.request(
        app, "POST", "/api/byok/register", uid=OWNER,
        json_body={"key": RAW_KEY, "scope": "tier", "tier": "pro"})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True and payload["scope"] == "tier" and payload["tier"] == "pro"
    assert payload["tiers"] == ["pro"]
    assert payload["rank_position"] == "last_fallback"
    assert RAW_KEY not in response.text

    assert len(source.calls) == 1
    _path, sent = source.calls[0]
    assert sent["fallback"]["tiers"] == ["pro"]
    assert sent["fallback"]["upstream_model"] == "gpt-test-a"
    assert await store.api_key(OWNER, PROVIDER) is None
    rows = audit_rows(d1)
    assert [(r["action"], r["result"], r["scope"], r["tier"]) for r in rows] == [
        ("register", "success", "tier", "pro")]
    assert RAW_KEY not in repr(rows)


@pytest.mark.asyncio
async def test_admin_tier_without_grade_is_422_before_any_probe(migrations):
    source = FakeB14Source()
    app, d1, store, recorder = build(admin=True, source=source)

    response = await support.request(
        app, "POST", "/api/byok/register", uid=OWNER,
        json_body={"key": RAW_KEY, "scope": "tier"})
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "key_registration_tier_invalid"
    assert recorder.requests == []
    assert source.calls == []
    assert await store.api_key(OWNER, PROVIDER) is None


@pytest.mark.asyncio
async def test_verification_failure_saves_nothing_anywhere(migrations):
    source = FakeB14Source()
    app, d1, store, recorder = build(recorder=refusing, admin=True, source=source)

    response = await support.request(
        app, "PUT", "/api/chat/custom/credential", uid=OWNER,
        json_body={"provider": PROVIDER, "api_key": RAW_KEY, "scope": "shared"})
    assert response.status_code != 200, response.text
    assert RAW_KEY not in response.text
    assert source.calls == [], "a failed verification must never reach B14 registration"
    assert await store.api_key(OWNER, PROVIDER) is None
    rows = audit_rows(d1)
    assert [(r["action"], r["result"], r["scope"], r["tier"]) for r in rows] == [
        ("register", "failure", "shared", None)]
    assert RAW_KEY not in repr(rows)


@pytest.mark.asyncio
async def test_b14_blocked_registration_saves_nothing(migrations):
    source = FakeB14Source(registered=False)
    app, d1, store, recorder = build(admin=True, source=source)

    response = await support.request(
        app, "POST", "/api/byok/register", uid=OWNER,
        json_body={"key": RAW_KEY, "scope": "tier", "tier": "free"})
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "key_registration_verification_failed"
    assert RAW_KEY not in response.text
    assert await store.api_key(OWNER, PROVIDER) is None
    rows = audit_rows(d1)
    assert [(r["action"], r["result"], r["scope"], r["tier"]) for r in rows] == [
        ("register", "failure", "tier", "free")]
    assert RAW_KEY not in repr(rows)


@pytest.mark.asyncio
async def test_card_and_status_offer_privileged_scopes_to_admin_only(migrations):
    app, d1, store, recorder = build(admin=True)

    card = await support.request(
        app, "POST", "/api/chat", uid=OWNER,
        json_body={"messages": [{"role": "user", "content": f"이 키 등록해 줘 {RAW_KEY}"}]})
    assert card.status_code == 200, card.text
    payload = card.json()["key_registration_card"]
    assert payload["scope_options"] == ["self", "shared", "tier"]
    assert payload["tier_options"] == ALL_TIERS
    assert payload["default_scope"] == "self"
    assert RAW_KEY not in card.text

    status = await support.request(app, "GET", "/api/chat/custom/credential", uid=OWNER)
    assert status.status_code == 200, status.text
    assert status.json()["key_scope_options"] == ["self", "shared", "tier"]

    member_app, _d1, _store, _rec = build()
    member_card = await support.request(
        member_app, "POST", "/api/chat", uid=OWNER,
        json_body={"messages": [{"role": "user", "content": f"이 키 등록해 줘 {RAW_KEY}"}]})
    member_payload = member_card.json()["key_registration_card"]
    assert member_payload["scope_options"] == ["self"]
    member_status = await support.request(
        member_app, "GET", "/api/chat/custom/credential", uid=OWNER)
    assert member_status.json()["key_scope_options"] == ["self"]


@pytest.mark.asyncio
async def test_admin_verify_with_shared_scope_echoes_scope_and_saves_nothing(migrations):
    source = FakeB14Source()
    app, d1, store, recorder = build(admin=True, source=source)

    response = await support.request(
        app, "POST", "/api/chat/custom/credential/verify", uid=OWNER,
        json_body={"provider": PROVIDER, "api_key": RAW_KEY, "scope": "shared"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True and body["verified"] is True
    assert body["scope"] == "shared"
    assert RAW_KEY not in response.text
    assert source.calls == [], "verify must not register"
    assert await store.api_key(OWNER, PROVIDER) is None
    rows = audit_rows(d1)
    assert [(r["action"], r["result"], r["scope"]) for r in rows] == [("verify", "success", "shared")]
    assert RAW_KEY not in repr(rows)
