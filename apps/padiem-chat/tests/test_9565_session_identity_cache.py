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
    mga.invalidate_pc_tool_limits()
    generation.reset_default_store()
    yield
    SHARED_CACHE.invalidate()
    mga.invalidate_pc_tool_limits()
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


# ── 실제 라우트를 타는 시험 (#9565 검토) ────────────────────────────────────
# 아래 시험들은 무효화 함수를 직접 부르지 않고 실제 라우트(역할 삭제·로그아웃·
# 등급 변경)를 거쳐 캐시가 비워지는지를 본다.


def _app_request(app, cookies):
    return SimpleNamespace(app=app, cookies=cookies, state=SimpleNamespace())


def test_role_revoke_route_drops_cached_admin_limits():
    from padiem_ai_core.pc_tool_limits import limits_for_admin

    from _support.admin_entitlement import (
        AUTH_STATUS,
        build_app,
        client_for,
        cookies as session_cookies,
        grant_admin_role,
        seed_db,
    )

    db, ids = seed_db()
    run(grant_admin_role(db, ids))
    app = build_app(db)
    admin_id = ids["admin"]

    async def scenario():
        async with client_for(app) as client:
            status = await client.get(AUTH_STATUS, cookies=session_cookies(app, admin_id))
            assert status.json()["member_grade"] == "max"
            before = await mga.verified_pc_tool_limits(
                _app_request(app, session_cookies(app, admin_id)), admin_id)
            assert before == limits_for_admin(True)
            revoked = await client.delete(
                f"/api/admin/roles/{admin_id}",
                cookies=session_cookies(app, ids["operator"]),
            )
            assert revoked.status_code == 200
            after = await mga.verified_pc_tool_limits(
                _app_request(app, session_cookies(app, admin_id)), admin_id)
            assert after == limits_for_admin(False)
            status_after = await client.get(
                AUTH_STATUS, cookies=session_cookies(app, admin_id))
            assert status_after.json()["member_grade"] == "free"

    run(scenario())


def test_logout_route_drops_cached_grade_and_admin_limits(monkeypatch):
    from padiem_ai_core.pc_tool_limits import limits_for_admin

    from _support.admin_entitlement import (
        AUTH_STATUS,
        build_app,
        client_for,
        cookies as session_cookies,
        grant_admin_role,
        seed_db,
    )

    db, ids = seed_db()
    run(grant_admin_role(db, ids))
    app = build_app(db)
    admin_id = ids["admin"]
    token = session_cookies(app, admin_id)[SESSION_COOKIE]
    original_is_model_admin = mga.is_model_admin
    admin_calls = []

    async def counting_is_model_admin(request, user_id):
        admin_calls.append(user_id)
        return await original_is_model_admin(request, user_id)

    async def scenario():
        async with client_for(app) as client:
            status = await client.get(AUTH_STATUS, cookies={SESSION_COOKIE: token})
            assert status.json()["member_grade"] == "max"
            assert await mga.verified_pc_tool_limits(
                _app_request(app, {SESSION_COOKIE: token}), admin_id) == limits_for_admin(True)
            monkeypatch.setattr(mga, "is_model_admin", counting_is_model_admin)
            logout = await client.post("/api/auth/logout", cookies={SESSION_COOKIE: token})
            assert logout.status_code == 200
            # 이 조립에는 정규 권위가 묶이지 않아 가드가 꺼져 있으므로 상태 응답이
            # 아니라, 같은 세션 재료의 다음 호출이 다시 해석하는지를 본다.
            # 역할 자체는 남아 있어 등급 값은 그대로지만, 캐시가 비워졌다면
            # 관리자 확인을 다시 부른다.
            fresh = _app_request(app, {SESSION_COOKIE: token})
            setattr(fresh.state, SESSION_VERDICT_STATE_KEY,
                    SessionVerdict(authenticated=True, user_id=admin_id,
                                   canonical_session_id="session_test_a"))
            assert await mga.verified_member_grade(fresh, admin_id) == "max"
            assert admin_calls == [admin_id]
            assert await mga.verified_pc_tool_limits(fresh, admin_id) == limits_for_admin(True)
            assert admin_calls == [admin_id, admin_id]

    run(scenario())


def test_grade_change_route_drops_cached_grade():
    from _support.admin_entitlement import (
        AUTH_STATUS,
        build_app,
        client_for,
        cookies as session_cookies,
        seed_db,
    )

    db, ids = seed_db()
    app = build_app(db)
    plus_id = ids["plus"]

    async def scenario():
        async with client_for(app) as client:
            status = await client.get(AUTH_STATUS, cookies=session_cookies(app, plus_id))
            assert status.json()["member_grade"] == "plus"
            revision = db.conn.execute(
                "SELECT revision FROM b66_memberships WHERE user_id=?", (plus_id,)
            ).fetchone()[0]
            changed = await client.patch(
                f"/api/b66/admin/members/{plus_id}",
                headers={"Origin": "https://chat.padiem.test",
                         "Content-Type": "application/json"},
                cookies=session_cookies(app, ids["operator"]),
                json={"status": "approved", "tier": "FREE",
                      "expected_revision": revision},
            )
            assert changed.status_code == 200, changed.text
            after = await client.get(AUTH_STATUS, cookies=session_cookies(app, plus_id))
            assert after.json()["member_grade"] == "free"
            # 계정 비활성화(정지)도 같은 자리에서 즉시 반영된다.
            revision = db.conn.execute(
                "SELECT revision FROM b66_memberships WHERE user_id=?", (plus_id,)
            ).fetchone()[0]
            suspended = await client.patch(
                f"/api/b66/admin/members/{plus_id}",
                headers={"Origin": "https://chat.padiem.test",
                         "Content-Type": "application/json"},
                cookies=session_cookies(app, ids["operator"]),
                json={"status": "suspended", "tier": "PLUS",
                      "expected_revision": revision},
            )
            assert suspended.status_code == 200, suspended.text
            suspended_status = await client.get(
                AUTH_STATUS, cookies=session_cookies(app, plus_id))
            assert suspended_status.json()["member_grade"] == "free"

    run(scenario())


class FailingGenerationStore:
    """세대 표 읽기 실패 대역. 실패해 있으면 읽을 때마다 예외를 올린다."""

    def __init__(self):
        self.values = {}
        self.fail = False

    async def read(self, scope):
        if self.fail:
            raise RuntimeError("generation store unavailable")
        return self.values.get(scope)

    async def bump(self, scope):
        self.values[scope] = self.values.get(scope, 0) + 1
        return True


def test_generation_failure_bypasses_session_identity_cache(caplog):
    import logging

    fake_store = FailingGenerationStore()
    generation.set_default_store(fake_store)
    clock = FakeClock()
    cache = SessionIdentityCache(clock=clock)
    calls = 0
    grades = iter(["pro", "plus", "free"])

    async def loader():
        nonlocal calls
        calls += 1
        return next(grades)

    req = make_request(MemberStore())

    async def load():
        return await cache.get_or_load(request=req, session_material="sid-1",
                                       user_id=UID, loader=loader)

    assert run(load()) == "pro"
    assert run(load()) == "pro"
    assert calls == 1
    fake_store.fail = True
    with caplog.at_level(logging.WARNING, logger="app.session_identity_cache"):
        assert run(load()) == "plus"
    assert calls == 2
    assert "generation read failed" in caplog.text
    # 실패가 계속되면 매번 새로 읽고, 기존 항목을 쓰지 않는다.
    assert run(load()) == "free"
    assert calls == 3


def test_store_role_revoke_drops_cached_admin_limits():
    # 라우트를 거치지 않고 저장소를 직접 거둬도 제한 캐시가 즉시 내려간다.
    from padiem_ai_core.pc_tool_limits import limits_for_admin

    from app.platform_admin_roles import D1PlatformAdminRoleStore
    from _support.admin_entitlement import build_app, grant_admin_role, seed_db

    db, ids = seed_db()
    run(grant_admin_role(db, ids))
    app = build_app(db)
    admin_id = ids["admin"]
    req = _app_request(app, {})

    async def scenario():
        assert await mga.verified_pc_tool_limits(req, admin_id) == limits_for_admin(True)
        await D1PlatformAdminRoleStore(db).revoke(
            actor_user_id=ids["operator"], target_user_id=admin_id)
        # 새 HTTP 요청(새 요청 객체)으로 다시 본다.
        assert await mga.verified_pc_tool_limits(
            _app_request(app, {}), admin_id) == limits_for_admin(False)

    run(scenario())


def test_generation_failure_bypasses_pc_tool_limits(monkeypatch):
    fake_store = FailingGenerationStore()
    generation.set_default_store(fake_store)
    state = {"admin": True, "calls": 0}

    async def fake_is_model_admin(request, user_id):
        state["calls"] += 1
        return state["admin"]

    monkeypatch.setattr(mga, "is_model_admin", fake_is_model_admin)
    from padiem_ai_core.pc_tool_limits import limits_for_admin

    req = make_request(MemberStore())
    first = run(mga.verified_pc_tool_limits(req, UID))
    assert first == limits_for_admin(True)
    assert run(mga.verified_pc_tool_limits(req, UID)) == limits_for_admin(True)
    assert state["calls"] == 1
    fake_store.fail = True
    state["admin"] = False
    assert run(mga.verified_pc_tool_limits(req, UID)) == limits_for_admin(False)
    assert state["calls"] == 2


# #9671 시험 공백: 지문 불일치 단독 경로, 로드 중 무효화 경합, 같은 세션 재료의
# 다른 사용자, 로그아웃·키 폐기 응답 전 세대 번호 확정.


def test_fingerprint_mismatch_alone_reresolves_without_invalidation():
    # 무효화도 세대 변화도 없이 판정 입력 지문만 바뀌어도 다시 해석한다.
    store = MemberStore()
    req = make_request(store)
    assert grade_of(req) == "pro"
    calls_after_first = len(store.calls)
    store.grade = "PLUS"
    assert grade_of(make_request(store)) == "plus"
    # 지문 읽기 1회 + 재해석 읽기 1회
    assert len(store.calls) == calls_after_first + 2
    # 새 답이 캐시에 남았다: 다음 조회는 지문 읽기만 한다.
    assert grade_of(make_request(store)) == "plus"
    assert len(store.calls) == calls_after_first + 3


def test_load_finishing_after_invalidation_does_not_refill_cache():
    # 로드 중 무효화하면 늦게 끝난 로드가 캐시를 다시 채우지 않는다(epoch).
    cache = SessionIdentityCache(clock=FakeClock())
    req = make_request(MemberStore())
    calls = 0

    async def scenario():
        nonlocal calls
        started = asyncio.Event()
        release = asyncio.Event()

        async def loader():
            nonlocal calls
            calls += 1
            if calls == 1:
                started.set()
                await asyncio.wait_for(release.wait(), timeout=5)
            return "pro"

        async def load():
            return await cache.get_or_load(
                request=req, session_material="sid-epoch", user_id=UID,
                loader=loader)

        pending = asyncio.create_task(load())
        await asyncio.wait_for(started.wait(), timeout=5)
        cache.invalidate(user_id=UID)
        release.set()
        assert await asyncio.wait_for(pending, timeout=5) == "pro"
        assert cache._entries == {}
        assert await load() == "pro"
        assert calls == 2
        assert await load() == "pro"
        assert calls == 2

    run(scenario())


def test_same_session_material_for_other_user_is_not_served_from_cache():
    # 같은 세션 재료에 다른 사용자 id가 붙으면 캐시 답을 쓰지 않고 버린다.
    other_uid = "usr_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    cache = SessionIdentityCache(clock=FakeClock())
    req = make_request(MemberStore())
    calls = {"first": 0, "second": 0}

    async def load_first():
        calls["first"] += 1
        return "pro"

    async def load_second():
        calls["second"] += 1
        return "free"

    async def scenario():
        assert await cache.get_or_load(
            request=req, session_material="sid-shared", user_id=UID,
            loader=load_first) == "pro"
        assert await cache.get_or_load(
            request=req, session_material="sid-shared", user_id=other_uid,
            loader=load_second) == "free"
        assert calls == {"first": 1, "second": 1}
        assert [entry[2] for entry in cache._entries.values()] == [other_uid]
        # 원래 사용자도 남의 항목을 쓰지 않는다.
        assert await cache.get_or_load(
            request=req, session_material="sid-shared", user_id=UID,
            loader=load_first) == "pro"
        assert calls["first"] == 2

    run(scenario())


class GatedGenerationStore:
    """세대 올리기를 시험이 여는 문에서 붙잡는 저장소(#9671 확정 시험용)."""

    def __init__(self):
        self.values = {}
        self.bump_started = None
        self.bump_gate = None

    def arm(self):
        self.bump_started = asyncio.Event()
        self.bump_gate = asyncio.Event()

    async def read(self, scope):
        return self.values.get(scope)

    async def bump(self, scope):
        if self.bump_started is not None:
            self.bump_started.set()
            await asyncio.wait_for(self.bump_gate.wait(), timeout=5)
        self.values[scope] = self.values.get(scope, 0) + 1
        return True


def test_persona_key_revoke_raises_generation_before_response_returns():
    # 키 폐기 응답이 끝나기 전에 세대 번호가 올라가 있다.
    fake_store = GatedGenerationStore()
    generation.set_default_store(fake_store)
    store = MemberStore()
    admin_req = make_request(store, token="admin-token")
    setattr(admin_req.state, SESSION_VERDICT_STATE_KEY,
            SessionVerdict(authenticated=True, user_id=ADMIN_UID))
    admin_req.app.state.central_model_admin_authorizer = SimpleNamespace(
        is_global_model_admin=lambda user_id: True)
    admin_req.app.state.persona_key_store = FakePersonaStore()
    admin_req.path_params = {"key_id": KEY_ID}

    async def scenario():
        fake_store.arm()
        pending = asyncio.create_task(admin_persona_keys_revoke(admin_req))
        await asyncio.wait_for(fake_store.bump_started.wait(), timeout=5)
        for _ in range(3):
            await asyncio.sleep(0)
        assert not pending.done()
        fake_store.bump_gate.set()
        response = await asyncio.wait_for(pending, timeout=5)
        assert response.status_code == 200
        assert fake_store.values[generation.IDENTITY_AUTH_SESSION] == 1

    run(scenario())


def test_logout_route_raises_generation_before_response_returns():
    # 로그아웃 응답이 끝나기 전에 세대 번호가 올라가 있다.
    from _support.admin_entitlement import (
        build_app,
        client_for,
        cookies as session_cookies,
        grant_admin_role,
        seed_db,
    )

    db, ids = seed_db()
    run(grant_admin_role(db, ids))
    app = build_app(db)
    # 앱 상태의 실제 저장소를 빼면 조회가 프로세스 기본 저장소(시험 대역)로 물러난다.
    app.state.worker_cache_generation = None
    admin_id = ids["admin"]
    token = session_cookies(app, admin_id)[SESSION_COOKIE]
    fake_store = GatedGenerationStore()
    generation.set_default_store(fake_store)

    async def scenario():
        async with client_for(app) as client:
            fake_store.arm()
            pending = asyncio.create_task(
                client.post("/api/auth/logout", cookies={SESSION_COOKIE: token}))
            await asyncio.wait_for(fake_store.bump_started.wait(), timeout=5)
            for _ in range(3):
                await asyncio.sleep(0)
            assert not pending.done()
            fake_store.bump_gate.set()
            logout = await asyncio.wait_for(pending, timeout=5)
            assert logout.status_code == 200
            assert fake_store.values.get(generation.IDENTITY_AUTH_SESSION, 0) >= 1

    run(scenario())


class ExplodingGenerationStore:
    """읽기와 올리기가 모두 실패하는 세대 저장소."""

    async def read(self, scope):
        raise RuntimeError("generation store unavailable")

    async def bump(self, scope):
        raise RuntimeError("generation store unavailable")


def test_confirmed_invalidation_survives_generation_store_failure():
    # 세대 저장소 오류 때도 로컬 무효화는 즉시 일어나고 호출부는 실패하지 않는다.
    store = MemberStore()
    req = make_request(store)
    assert grade_of(req) == "pro"
    assert SHARED_CACHE._entries
    generation.set_default_store(ExplodingGenerationStore())
    run(invalidate_auth_cache(req, user_id=UID, session_id="sid-exploding",
                              confirm_generation=True))
    assert SHARED_CACHE._entries == {}
