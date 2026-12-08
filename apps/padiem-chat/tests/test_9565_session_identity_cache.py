"""#9565 2단계: 세션별 짧은 등급 캐시와 즉시 무효화 보안 시험.

등급 판정은 세션 해시 키로 기본 5초만 재사용한다. 로그아웃, 키 폐기, 역할
강등, 등급 변경 뒤에는 낡은 답이 서면 안 되며, 만료 뒤에는 다시 해석한다.
캐시 항목은 세대 번호를 들고 있어 다른 워커의 무효화도 다음 조회에서 버려진다.
"""
import asyncio
import hashlib
from types import SimpleNamespace

import pytest

from app import member_grade_access as mga
from app import platform_model_authority
from app import worker_cache_generation as generation
from app.auth import SESSION_COOKIE
from app.auth_validation_cache import invalidate_auth_cache
from app.member_grade_access import selected_grade_denial, verified_member_grade
from app.persona_key_routes import admin_persona_keys_revoke
from app.session_identity_cache import (
    SHARED_CACHE,
    SessionIdentityCache,
    invalidate_for_target_change,
    invalidate_session_identity,
    session_material_for,
    ttl_seconds,
)
from app.session_revocation_guard import SESSION_VERDICT_STATE_KEY, SessionVerdict

UID = "usr_0123456789abcdef0123456789abcdef"
ADMIN_UID = "usr_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
TOKEN = "synthetic-session-token-1"
OTHER_TOKEN = "synthetic-session-token-2"
KEY_ID = "pkey_" + "a" * 32


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _clean_shared():
    SHARED_CACHE.invalidate()
    generation.reset_default_store()
    yield
    SHARED_CACHE.invalidate()
    generation.reset_default_store()


class MemberStore:
    def __init__(self, grade="PRO", status="approved"):
        self.grade, self.status, self.calls = grade, status, []

    async def runtime_access(self, uid):
        self.calls.append(uid)
        return {"status": self.status, "tier": self.grade}


def make_request(store, token=TOKEN):
    state = SimpleNamespace(
        b66_member_admin_store=store,
        settings=SimpleNamespace(runtime_mode="production", auth_mode="password"),
        history_store=object(),
    )
    return SimpleNamespace(
        app=SimpleNamespace(state=state),
        cookies={SESSION_COOKIE: token} if token else {},
        state=SimpleNamespace(),
        path_params={},
    )


def grade_of(req, uid=UID):
    return run(verified_member_grade(req, uid))


class FakeClock:
    def __init__(self, now=100.0):
        self.now = now

    def __call__(self):
        return self.now


class FakeGenerationStore:
    def __init__(self):
        self.values = {}

    async def read(self, scope):
        return self.values.get(scope)

    async def bump(self, scope):
        self.values[scope] = self.values.get(scope, 0) + 1
        return True


def test_same_session_resolves_grade_once_across_requests():
    store = MemberStore()
    assert grade_of(make_request(store)) == "pro"
    calls_after_first = len(store.calls)
    # 같은 세션이면 다시 해석하지 않고 지문 확인 읽기만 한다.
    assert grade_of(make_request(store)) == "pro"
    assert len(store.calls) == calls_after_first + 1
    # 다른 세션 토큰은 다른 항목이라 다시 해석한다.
    assert grade_of(make_request(store, OTHER_TOKEN)) == "pro"
    assert len(store.calls) == calls_after_first + 3
    # 세션 재료가 없으면 캐시를 쓰지 않는다.
    bare = make_request(store, token=None)
    assert grade_of(bare) == "pro"
    assert grade_of(bare) == "pro"
    assert len(store.calls) == calls_after_first + 5


def test_session_material_prefers_canonical_session_and_stores_only_hash():
    store = MemberStore()
    req = make_request(store)
    assert session_material_for(req) == TOKEN
    setattr(req.state, SESSION_VERDICT_STATE_KEY,
            SessionVerdict(authenticated=True, user_id=UID,
                           canonical_session_id="sid-canonical-1"))
    assert session_material_for(req) == "sid-canonical-1"

    assert grade_of(req) == "pro"
    keys = list(SHARED_CACHE._entries)
    assert keys == ["grade:" + hashlib.sha256(b"sid-canonical-1").hexdigest()]
    assert "sid-canonical-1" not in repr(SHARED_CACHE._entries)
    assert TOKEN not in repr(SHARED_CACHE._entries)


def test_logout_invalidation_drops_cached_grade_immediately():
    store = MemberStore()
    req = make_request(store)
    assert grade_of(req) == "pro"
    store.grade = "FREE"
    run(invalidate_auth_cache(req, user_id=UID, session_id="sid-after-logout"))
    assert grade_of(req) == "free"


def test_grade_change_is_seen_immediately_after_invalidation():
    store = MemberStore()
    req = make_request(store)
    assert grade_of(req) == "pro"
    calls_after_first = len(store.calls)
    store.grade = "PLUS"
    run(invalidate_auth_cache(req, user_id=UID))
    assert grade_of(req) == "plus"
    # 무효화 뒤 재해석: 지문 읽기 1회 + 해석 읽기 1회.
    assert len(store.calls) == calls_after_first + 2


def test_role_demotion_drops_cached_max_grade():
    store = MemberStore(grade="MAX")
    req = make_request(store)
    assert grade_of(req) == "max"
    store.grade = "FREE"
    run(invalidate_auth_cache(req, user_id=UID))
    assert grade_of(req) == "free"
    denied = run(selected_grade_denial(req, UID, "max"))
    assert denied.status_code == 403


class FakePersonaStore:
    async def revoke(self, key_id):
        return {"id": key_id, "user_id": UID, "created_at": "2026-01-01T00:00:00Z"}


def test_persona_key_revoke_drops_cached_grade():
    store = MemberStore()
    victim = make_request(store)
    assert grade_of(victim) == "pro"
    store.grade = "FREE"

    admin_req = make_request(store, token="admin-token")
    setattr(admin_req.state, SESSION_VERDICT_STATE_KEY,
            SessionVerdict(authenticated=True, user_id=ADMIN_UID))
    admin_req.app.state.central_model_admin_authorizer = SimpleNamespace(
        is_global_model_admin=lambda user_id: True)
    admin_req.app.state.persona_key_store = FakePersonaStore()
    admin_req.path_params = {"key_id": KEY_ID}
    response = run(admin_persona_keys_revoke(admin_req))
    assert response.status_code == 200
    assert grade_of(victim) == "free"


class FakeCentralAuthorizer:
    """중앙 관리자 권위 대역. 판정을 뒤집으면 로컬 지문은 그대로라 무효화가 필요하다."""

    def __init__(self, admin=True):
        self.admin = admin
        self.calls = 0

    async def is_global_model_admin(self, *, user_id):
        self.calls += 1
        return self.admin


def request_with_authorizer(store, authorizer, token=TOKEN):
    req = make_request(store, token)
    req.app.state.central_model_admin_authorizer = authorizer
    return req


def test_logout_invalidation_drops_cached_admin_grade():
    authorizer = FakeCentralAuthorizer(True)
    store = MemberStore(grade="FREE")
    req = request_with_authorizer(store, authorizer)
    assert grade_of(req) == "max"
    authorizer.admin = False
    run(invalidate_auth_cache(req, user_id=UID, session_id="sid-1"))
    # 다음 HTTP 요청(새 요청 객체)에서 다시 해석하고 낡은 max를 쓰지 않는다.
    assert grade_of(request_with_authorizer(store, authorizer)) == "free"


def test_demotion_via_authority_flip_is_seen_after_invalidation():
    authorizer = FakeCentralAuthorizer(True)
    store = MemberStore(grade="FREE")
    req = request_with_authorizer(store, authorizer)
    assert grade_of(req) == "max"
    authorizer.admin = False
    run(invalidate_auth_cache(req, user_id=UID))
    fresh = request_with_authorizer(store, authorizer)
    assert grade_of(fresh) == "free"
    denied = run(selected_grade_denial(fresh, UID, "max"))
    assert denied.status_code == 403


def test_persona_revoke_drops_cached_admin_grade():
    victim_authorizer = FakeCentralAuthorizer(True)
    store = MemberStore(grade="FREE")
    victim = request_with_authorizer(store, victim_authorizer)
    assert grade_of(victim) == "max"
    victim_authorizer.admin = False

    admin_authorizer = FakeCentralAuthorizer(True)
    admin_req = request_with_authorizer(store, admin_authorizer, token="admin-token")
    setattr(admin_req.state, SESSION_VERDICT_STATE_KEY,
            SessionVerdict(authenticated=True, user_id=ADMIN_UID))
    admin_req.app.state.persona_key_store = FakePersonaStore()
    admin_req.path_params = {"key_id": KEY_ID}
    response = run(admin_persona_keys_revoke(admin_req))
    assert response.status_code == 200
    assert grade_of(request_with_authorizer(store, victim_authorizer)) == "free"


def test_cache_entry_expires_after_ttl(monkeypatch):
    monkeypatch.setenv("PADIEM_CHAT_IDENTITY_CACHE_SECONDS", "5")
    clock = FakeClock()
    cache = SessionIdentityCache(clock=clock)
    calls = 0

    async def loader():
        nonlocal calls
        calls += 1
        return "pro"

    req = make_request(MemberStore())

    async def load():
        return await cache.get_or_load(request=req, session_material="sid-1",
                                       user_id=UID, loader=loader)

    assert run(load()) == "pro"
    assert run(load()) == "pro"
    assert calls == 1
    clock.now += 6
    assert run(load()) == "pro"
    assert calls == 2


def test_ttl_zero_disables_cache(monkeypatch):
    monkeypatch.setenv("PADIEM_CHAT_IDENTITY_CACHE_SECONDS", "0")
    assert ttl_seconds() == 0
    store = MemberStore()
    req = make_request(store)
    assert grade_of(req) == "pro"
    assert grade_of(req) == "pro"
    assert store.calls == [UID, UID]


def test_loader_failure_is_not_cached():
    cache = SessionIdentityCache(clock=FakeClock())
    calls = 0

    async def flaky():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("authority unavailable")
        return "pro"

    req = make_request(MemberStore())

    async def load():
        return await cache.get_or_load(request=req, session_material="sid-1",
                                       user_id=UID, loader=flaky)

    with pytest.raises(RuntimeError):
        run(load())
    assert run(load()) == "pro"
    assert run(load()) == "pro"
    assert calls == 2


def test_other_worker_invalidation_drops_entry_via_generation():
    fake_store = FakeGenerationStore()
    generation.set_default_store(fake_store)
    clock = FakeClock()
    cache_a = SessionIdentityCache(clock=clock)
    cache_b = SessionIdentityCache(clock=clock)
    calls = {"a": 0, "b": 0}
    req = make_request(MemberStore())

    async def load_a():
        calls["a"] += 1
        return "pro"

    async def load_b():
        calls["b"] += 1
        return "free"

    async def via(cache, loader):
        return await cache.get_or_load(request=req, session_material="sid-1",
                                       user_id=UID, loader=loader)

    assert run(via(cache_a, load_a)) == "pro"
    assert run(via(cache_a, load_a)) == "pro"
    assert calls["a"] == 1
    # 다른 워커(B)가 무효화하고 세대 번호를 올린 뒤에는 A도 낡은 답을 버린다.
    async def invalidate_from_other_worker():
        cache_b.invalidate(user_id=UID)
        generation.bump_soon(fake_store, (generation.IDENTITY_AUTH_SESSION,))
        await generation.drain_pending()

    run(invalidate_from_other_worker())
    assert run(via(cache_a, load_a)) == "pro"
    assert calls["a"] == 2


def test_invalidate_session_identity_shares_generation_bump():
    fake_store = FakeGenerationStore()
    generation.set_default_store(fake_store)
    req = make_request(MemberStore())

    async def invalidate_and_drain():
        await invalidate_session_identity(req, user_id=UID, share=True)
        await generation.drain_pending()

    run(invalidate_and_drain())
    assert fake_store.values[generation.IDENTITY_AUTH_SESSION] == 1


def test_store_change_invalidation_clears_every_live_cache():
    # 저장소를 직접 바꾸는 경로(요청을 거치지 않음)도 같은 자리에서 비운다.
    store = MemberStore()
    req = make_request(store)
    assert grade_of(req) == "pro"
    clock = FakeClock()
    other_cache = SessionIdentityCache(clock=clock)
    calls = 0

    async def loader():
        nonlocal calls
        calls += 1
        return "pro"

    async def load_other():
        return await other_cache.get_or_load(
            request=req, session_material="sid-other", user_id=UID, loader=loader)

    assert run(load_other()) == "pro"
    assert calls == 1
    run(invalidate_for_target_change(object(), UID))
    assert SHARED_CACHE._entries == {}
    assert other_cache._entries == {}
    assert run(load_other()) == "pro"
    assert calls == 2


def test_is_model_admin_is_memoized_per_request_only(monkeypatch):
    calls = []

    class FakeAuthority:
        async def is_global_model_admin(self, user_id):
            calls.append(user_id)
            return False

    monkeypatch.setattr(platform_model_authority, "platform_authority_for",
                        lambda request: FakeAuthority())
    store = MemberStore()
    req = make_request(store)
    assert run(platform_model_authority.is_model_admin(req, UID)) is False
    assert run(platform_model_authority.is_model_admin(req, UID)) is False
    assert calls == [UID]
    other = make_request(store)
    assert run(platform_model_authority.is_model_admin(other, UID)) is False
    assert calls == [UID, UID]
