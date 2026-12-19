"""#2592: 러브트리 전용 등급 읽기 API — 승인 회원 기록이 원본이다."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from starlette.requests import Request

from app.member_tier_read_routes import KEY_HEADER, KEY_ENV, member_tier_read

FIXTURE_KEY = "unit-test-tier-read-placeholder"
ACCOUNT_ID = "sub_2592tierreadtest0001"
OTHER_ACCOUNT_ID = "sub_2592tierreadtest0002"
USER_ID = "usr_" + "a" * 32
SENTINEL_EMAIL = "sentinel-person@example.test"
SENTINEL_NAME = "Sentinel Display Name"


class FakeAuthority:
    """정본 역방향 조회 흉내: 없는 계정은 예외로 닫힌다."""

    def __init__(self, links):
        self.links = dict(links)

    async def resolve_product_user_for_subject(self, *, product_id, canonical_subject_id):
        assert product_id == "b62"
        if canonical_subject_id not in self.links:
            raise LookupError("no link")
        return self.links[canonical_subject_id]


class FakeMemberStore:
    def __init__(self, records):
        self.records = dict(records)

    async def access_for_user(self, user_id):
        record = self.records.get(user_id)
        return None if record is None else dict(record)


class FakeLocalCache:
    def __init__(self, links):
        self.links = dict(links)

    async def resolve_local_product_user(self, account_id):
        return self.links.get(account_id)


def _record(status, tier):
    return {
        "status": status,
        "tier": tier,
        "revision": 3,
        "email": SENTINEL_EMAIL,
        "display_name": SENTINEL_NAME,
        "name": SENTINEL_NAME,
    }


def _state(*, records=None, links=None, local_links=None, with_store=True):
    state = SimpleNamespace(
        control_plane_identity_authority=FakeAuthority(
            {ACCOUNT_ID: USER_ID} if links is None else links
        ),
    )
    if with_store:
        state.b66_member_admin_store = FakeMemberStore(
            {USER_ID: _record("approved", "MAX")} if records is None else records
        )
    if local_links is not None:
        state.auth_validation_cache = FakeLocalCache(local_links)
    return state


@pytest.fixture
def tier_key(monkeypatch):
    monkeypatch.setenv(KEY_ENV, FIXTURE_KEY)
    return FIXTURE_KEY


async def submit(state, *, account_id=ACCOUNT_ID, key=FIXTURE_KEY, headers=(),
                 query="", raw_body=None, content_type="application/json"):
    data = raw_body if raw_body is not None else json.dumps(
        {"account_id": account_id}).encode()
    request_headers = []
    if content_type is not None:
        request_headers.append((b"content-type", content_type.encode()))
    if key is not None:
        request_headers.append((KEY_HEADER.lower().encode(), key.encode()))
    request_headers.extend(headers)

    async def receive():
        return {"type": "http.request", "body": data, "more_body": False}

    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/ops/member-tier",
            "query_string": query.encode(),
            "headers": request_headers,
            "app": SimpleNamespace(state=state),
        },
        receive,
    )
    return await member_tier_read(request)


def body_of(response):
    return json.loads(response.body)


def test_approved_max_returns_max(tier_key):
    async def scenario():
        response = await submit(_state())
        assert response.status_code == 200
        assert body_of(response) == {
            "ok": True,
            "tier": "max",
            "reason": "approved",
            "cache_seconds": 60,
        }
        assert "max-age=60" in response.headers["cache-control"]

    asyncio.run(scenario())


def test_pending_max_returns_free(tier_key):
    async def scenario():
        state = _state(records={USER_ID: _record("pending", "MAX")})
        response = await submit(state)
        assert response.status_code == 200
        assert body_of(response)["tier"] == "free"
        assert body_of(response)["reason"] == "not_approved"

    asyncio.run(scenario())


def test_suspended_plus_returns_free_and_approved_plus_returns_plus(tier_key):
    async def scenario():
        suspended = _state(records={USER_ID: _record("suspended", "PLUS")})
        assert body_of(await submit(suspended))["tier"] == "free"
        approved = _state(records={USER_ID: _record("approved", "PLUS")})
        payload = body_of(await submit(approved))
        assert payload["tier"] == "plus"
        assert payload["reason"] == "approved"

    asyncio.run(scenario())


def test_no_member_record_returns_free(tier_key):
    async def scenario():
        response = await submit(_state(records={}))
        assert response.status_code == 200
        assert body_of(response)["tier"] == "free"
        assert body_of(response)["reason"] == "no_member_record"

    asyncio.run(scenario())


def test_no_chat_link_returns_free(tier_key):
    async def scenario():
        response = await submit(_state(links={}))
        assert response.status_code == 200
        assert body_of(response)["tier"] == "free"
        assert body_of(response)["reason"] == "no_chat_link"

    asyncio.run(scenario())


def test_local_link_fallback_resolves_user(tier_key):
    async def scenario():
        state = _state(links={}, local_links={ACCOUNT_ID: USER_ID})
        response = await submit(state)
        assert response.status_code == 200
        assert body_of(response)["tier"] == "max"

    asyncio.run(scenario())


def test_missing_or_wrong_key_is_401(tier_key):
    async def scenario():
        state = _state()
        assert (await submit(state, key=None)).status_code == 401
        assert (await submit(state, key="wrong-key")).status_code == 401
        assert (await submit(state, key="")).status_code == 401

    asyncio.run(scenario())


def test_other_site_keys_cannot_read(tier_key, monkeypatch):
    monkeypatch.setenv("PADIEM_OPS_NOTIFY_KEY_LOVETREE", "ops-notify-lovetree-key")
    monkeypatch.setenv("PADIEM_OPS_NOTIFY_KEY_PC", "ops-notify-pc-key")

    async def scenario():
        state = _state()
        for other in ("ops-notify-lovetree-key", "ops-notify-pc-key"):
            response = await submit(state, key=other)
            assert response.status_code == 401
            assert other.encode() not in response.body

    asyncio.run(scenario())


def test_unconfigured_key_turns_api_off(monkeypatch):
    monkeypatch.delenv(KEY_ENV, raising=False)

    async def scenario():
        state = _state()
        for key in (FIXTURE_KEY, None):
            response = await submit(state, key=key)
            assert response.status_code == 503
            assert body_of(response)["error"]["code"] == "tier_read_not_configured"

    asyncio.run(scenario())


def test_browser_credentials_are_refused_even_with_key(tier_key):
    async def scenario():
        state = _state()
        for headers in (
            [(b"cookie", b"session=x")],
            [(b"authorization", b"Bearer session")],
            [(b"origin", b"https://example.test")],
        ):
            assert (await submit(state, headers=headers)).status_code == 401

    asyncio.run(scenario())


def test_response_carries_no_email_or_name(tier_key):
    async def scenario():
        response = await submit(_state())
        assert response.status_code == 200
        assert set(body_of(response)) == {"ok", "tier", "reason", "cache_seconds"}
        assert SENTINEL_EMAIL.encode() not in response.body
        assert SENTINEL_NAME.encode() not in response.body
        assert ACCOUNT_ID.encode() not in response.body

    asyncio.run(scenario())


def test_call_log_hashes_account_and_hides_key(tier_key, caplog):
    async def scenario():
        with caplog.at_level(logging.INFO, logger="app.member_tier_read_routes"):
            response = await submit(_state())
        assert response.status_code == 200
        lines = [row.getMessage() for row in caplog.records if "tier_read" in row.getMessage()]
        assert len(lines) == 1
        expected_hash = hashlib.sha256(ACCOUNT_ID.encode()).hexdigest()
        assert expected_hash in lines[0]
        assert "site=lovetree" in lines[0]
        assert "tier=max" in lines[0]
        assert ACCOUNT_ID not in lines[0]
        assert FIXTURE_KEY not in lines[0]

    asyncio.run(scenario())


def test_invalid_account_id_is_400(tier_key):
    async def scenario():
        state = _state()
        for bad in ("", "usr_" + "a" * 32, SENTINEL_EMAIL, "sub_"):
            response = await submit(state, account_id=bad)
            assert response.status_code == 400
            assert SENTINEL_EMAIL.encode() not in response.body

    asyncio.run(scenario())


def test_query_string_is_refused_400(tier_key):
    """계정 id는 주소(접근 로그)에 남지 않도록 본문으로만 받는다."""
    async def scenario():
        state = _state()
        in_query = urlencode({"account_id": ACCOUNT_ID})
        assert (await submit(state, query=in_query)).status_code == 400
        assert (await submit(state, query="anything=1")).status_code == 400

    asyncio.run(scenario())


def test_body_must_carry_account_id_only_400(tier_key):
    async def scenario():
        state = _state()
        extra = json.dumps(
            {"account_id": ACCOUNT_ID, "email": SENTINEL_EMAIL}).encode()
        response = await submit(state, raw_body=extra)
        assert response.status_code == 400
        assert SENTINEL_EMAIL.encode() not in response.body
        assert (await submit(state, raw_body=b"{}")).status_code == 400
        assert (await submit(state, raw_body=b'{"account_id": 5}')).status_code == 400
        assert (await submit(
            state,
            raw_body=json.dumps([ACCOUNT_ID]).encode())).status_code == 400
        duplicate = ('{"account_id": "%s", "account_id": "%s"}'
                     % (ACCOUNT_ID, OTHER_ACCOUNT_ID)).encode()
        assert (await submit(state, raw_body=duplicate)).status_code == 400
        assert (await submit(
            state, content_type="text/plain")).status_code == 400
        assert (await submit(
            state, raw_body=b"x" * 4097)).status_code == 400

    asyncio.run(scenario())


def test_missing_member_store_is_503(tier_key):
    async def scenario():
        response = await submit(_state(with_store=False))
        assert response.status_code == 503
        assert body_of(response)["error"]["code"] == "tier_read_unavailable"

    asyncio.run(scenario())


class _HistoryStub:
    async def get_user(self, user_id):
        return None

    async def list_projects(self, user_id):
        return []


def test_app_route_reads_tier_end_to_end(tier_key, monkeypatch):
    """등록된 앱 라우트(TestClient)로도 읽힌다 — 핸들러 직접 호출만의 증거가 아니다."""
    from starlette.testclient import TestClient

    from app.app_factory import create_app
    from app.config import Settings

    app = create_app(
        settings=Settings.from_values(
            runtime_mode="mock",
            auth_mode="google",
            public_base_url="https://chat.example.test",
            google_client_id="x.apps.googleusercontent.com",
            google_client_secret="y",
            session_secret="s" * 32,
        ),
        history_store=_HistoryStub(),
    )
    app.state.control_plane_identity_authority = FakeAuthority({ACCOUNT_ID: USER_ID})
    app.state.b66_member_admin_store = FakeMemberStore(
        {USER_ID: _record("approved", "MAX")}
    )
    client = TestClient(app, raise_server_exceptions=False)
    # 서버 간 호출은 브라우저 Origin이 없다. 시험 전송 계층의 자동 Origin을 끈다.
    no_origin = {"x-test-no-origin": "1"}

    ok = client.post(
        "/api/ops/member-tier",
        json={"account_id": ACCOUNT_ID},
        headers={KEY_HEADER: FIXTURE_KEY, **no_origin},
    )
    assert ok.status_code == 200
    assert ok.json()["tier"] == "max"
    assert SENTINEL_EMAIL not in ok.text
    assert SENTINEL_NAME not in ok.text

    # 계정 id를 쿼리에 실은 요청은 받지 않는다(접근 로그에 원문이 남기 때문이다).
    assert client.post(
        "/api/ops/member-tier",
        params={"account_id": ACCOUNT_ID},
        json={"account_id": ACCOUNT_ID},
        headers={KEY_HEADER: FIXTURE_KEY, **no_origin},
    ).status_code == 400
    # GET은 이 경로의 메서드가 아니다(앱은 404로 답한다).
    assert client.get(
        "/api/ops/member-tier",
        params={"account_id": ACCOUNT_ID},
        headers={KEY_HEADER: FIXTURE_KEY, **no_origin},
    ).status_code == 404

    assert client.post(
        "/api/ops/member-tier", json={"account_id": ACCOUNT_ID},
        headers=no_origin,
    ).status_code == 401

    monkeypatch.delenv(KEY_ENV)
    off = client.post(
        "/api/ops/member-tier",
        json={"account_id": ACCOUNT_ID},
        headers={KEY_HEADER: FIXTURE_KEY, **no_origin},
    )
    assert off.status_code == 503
    assert off.json()["error"]["code"] == "tier_read_not_configured"
