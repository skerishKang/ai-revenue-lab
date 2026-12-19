"""#9555 0단계 — 디자인 작업용 보기 전용 관리자(VIEW_ONLY) 역할.

세 가지 계약을 고정한다.

  1. 라우트 표 전수 — 살아 있는 앱의 라우트 표에서 /api/admin/* 쓰기
     (POST·PATCH·PUT·DELETE)를 자동으로 모아, 보기 전용 세션에서 전부 403인지
     본다. 같은 요청을 총관리자 세션으로 보내 403이 아니므로(역할 때문에만
     거절됨을 함께 증명) 요청 모양 때문의 거절과 섞이지 않는다. 쓰기 경로가
     새로 생겨도 이 반복문이 잡는다.
  2. 읽기 — 보기 전용 세션의 관리자 화면 읽기는 200이다. 총관리자와 같은
     상태 코드여야 한다(보기 전용이 더 좁아 보이지 않는다).
  3. 경계 — 역할 없는 회원은 여전히 403, 보기 전용 키 계정은 키 로그인·발급이
     열리고, SUPER_ADMIN의 권한 지정·해제는 지금과 같다.
"""
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from pathlib import Path

import httpx
import pytest

from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.history import _user_id
from app.main import create_app
from app.platform_admin_roles import D1PlatformAdminRoleStore

BASE = "https://chat.example.test"
ROOT = Path(__file__).resolve().parents[1]

SUPER = _user_id("google-viewonly-super")
VIEW = _user_id("google-viewonly-reader")
MEMBER = _user_id("google-viewonly-member")


def _settings() -> Settings:
    return Settings.from_values(
        runtime_mode="mock",
        auth_mode="google",
        public_base_url=BASE,
        google_client_id="unit-test-client.apps.googleusercontent.com",
        google_client_secret="unit-test-secret",
        session_secret="view-only-admin-fixture-secret-000000",
    )


class _AuthReadyStore:
    async def get_user(self, user_id):
        return None

    async def list_projects(self, user_id):
        return []


def _seed_db() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:", isolation_level=None, timeout=30)
    db.row_factory = sqlite3.Row
    from _support.migrated_db_template import apply_copied_migrations as apply_migrations

    apply_migrations(db)
    db.execute("PRAGMA foreign_keys=OFF")
    for uid, subject in ((SUPER, "google-viewonly-super"), (VIEW, "google-viewonly-reader"),
                         (MEMBER, "google-viewonly-member")):
        db.execute(
            "INSERT INTO users (id,auth_provider,provider_subject,email,"
            "display_name,picture_url,created_at,updated_at) "
            "VALUES (?,'google',?,'fixture@example.test','','','','')", (uid, subject))
    return db


def _app(db: sqlite3.Connection):
    d1 = SqliteD1(db)
    roles = D1PlatformAdminRoleStore(d1)
    asyncio.run(roles.assign(actor_user_id=SUPER, target_user_id=SUPER, role="SUPER_ADMIN"))
    asyncio.run(roles.assign(actor_user_id=SUPER, target_user_id=VIEW, role="VIEW_ONLY"))
    app = create_app(
        settings=_settings(),
        history_store=_AuthReadyStore(),
        d1_binding=d1,
        platform_admin_role_store=roles,
    )
    # 키 슬롯 상태(키 슬롯 탭)의 외부 원천. 운영에서는 B14가 답하고, 이 화면의
    # 읽기가 보기 전용에서도 열리는 것을 보려면 원천이 있어야 한다.
    app.state.b14_slot_status_source = _StaticSlotSource()
    return app, roles


class _StaticSlotSource:
    """키 슬롯 상태의 최소 원천 답(빈 슬롯 두 개)."""

    async def fetch(self):
        return {
            "slots": [
                {"slot": f"PADIEM_B14_CREDENTIAL_{number:02d}", "slot_number": number,
                 "provider_ids": ["agnes-ai"], "configured": False, "state": "empty",
                 "state_detail": "", "length": None, "last4": None,
                 "file_modified_at": None, "file_modified_source": "none",
                 "last_success_at": None, "recent_error_codes": []}
                for number in (1, 2)
            ],
            "registry": "loaded",
            "ledger": {"state": "not_configured", "error_window_hours": 24},
            "generated_at": "2026-12-07T00:00:00Z",
        }


# #9555: 관리자 화면의 쓰기 표면 접두 목록. /admin-models 화면이 부르는 쓰기
# API(모델 저장·등록, 등급 정책, 프로바이더 등록·시험 호출, 키 슬롯, 대화
# 옵션, 실행 경로)는 전부 /api/admin/* 아래에 있다. 새 관리자 쓰기 표면이 이
# 접두 밖에 생기면 여기에 접두를 넣고 그 경로를 _central_admin 가드로 막는다.
# 화면이 부르는 유일한 접두 밖 POST는 /api/auth/password/login(재인증)이며,
# 이는 인증 엔드포인트로 관리자 쓰기가 아니고 보기 전용 계정의 로그인도
# 열려 있어야 하므로 목록에 넣지 않는다.
ADMIN_WRITE_PREFIXES = ("/api/admin/",)


def _admin_routes(app) -> list[tuple[str, str]]:
    """The live route table, not a frozen list: a new admin write path joins here."""
    rows = set()
    for route in app.routes:
        path = getattr(route, "path", "")
        if not path.startswith(ADMIN_WRITE_PREFIXES):
            continue
        for method in getattr(route, "methods", None) or set():
            if method in {"HEAD", "OPTIONS"}:
                continue
            rows.add((method, path))
    return sorted(rows)


def _client(app, user_id: str) -> httpx.AsyncClient:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE)
    client.cookies.set(
        SESSION_COOKIE,
        create_session_token(_settings(), user_id, canonical_session_id=None),
        domain="chat.example.test",
    )
    return client


def _ask(app, method: str, path: str, user_id: str, *, body=None):
    async def run():
        client = _client(app, user_id)
        try:
            headers = {"Origin": BASE, "Accept": "application/json"}
            # 경로 매개변수는 모양만 맞으면 된다: 모든 쓰기 핸들러는 본문·경로를
            # 읽기 전에 가드를 먼저 통과하므로 거절은 항상 역할에서 나온다.
            url = re.sub(r"\{[a-z_]+:int\}", "1", path)
            url = re.sub(r"\{[^}]+\}", "x", url)
            return await client.request(method, url, json=body, headers=headers)
        finally:
            await client.aclose()
    return asyncio.run(run())


def _code(response) -> str | None:
    try:
        return response.json().get("error", {}).get("code")
    except Exception:
        return None


def _refuse_every_admin_write(app) -> list[tuple[str, str]]:
    """전수 단언: 살아 있는 라우트 표의 쓰기를 보기 전용 세션으로 모두 치른다."""
    writes = [(m, p) for m, p in _admin_routes(app) if m != "GET"]
    # 목록이 비면 이 시험은 아무 것도 증명하지 못한다: 최소 개수를 고정한다.
    assert len(writes) >= 20, writes
    refused = []
    for method, path in writes:
        view = _ask(app, method, path, VIEW, body={})
        assert view.status_code == 403, (method, path, view.status_code, _code(view))
        # 같은 요청이 총관리자에게는 403이 아니다: 거절은 요청 모양이 아니라 역할 때문이다.
        # (본문이 비어 400/503이 될 수 있으나, 역할 거절 403과는 다른 값이다.)
        super_response = _ask(app, method, path, SUPER, body={})
        assert super_response.status_code != 403, (method, path, _code(super_response))
        refused.append((method, path))
    return refused


def test_every_admin_write_route_refuses_the_view_only_role_and_only_it():
    app, _ = _app(_seed_db())
    _refuse_every_admin_write(app)
    # 역할 변경 쓰기도 거절되며, 코드는 전용 것이다.
    codes = {_code(_ask(app, "POST", "/api/admin/roles", VIEW, body={}))}
    assert "role_management_forbidden" in codes


def test_the_exhaustive_refusal_fails_when_a_guard_stops_refusing(monkeypatch):
    """변이 시험: 가드가 거절을 멈추면 전수 단언이 반드시 실패한다.

    가드가 모두를 관리자로 통과시키는 변이를 하나 넣어 보고, 전수 단언이
    AssertionError로 실패하는 것을 확인한다. 그래야 새 쓰기 경로나 가드 빠짐이
    이 시험 묶음을 조용히 통과하지 않는다고 말할 수 있다.
    """
    app, _ = _app(_seed_db())
    authority = app.state.central_model_admin_authorizer

    async def everyone_passes(*, user_id):
        return True

    monkeypatch.setattr(type(authority), "is_global_model_admin", everyone_passes)
    with pytest.raises(AssertionError):
        _refuse_every_admin_write(app)


def test_view_only_reads_open_and_match_the_super_admin_status():
    app, _ = _app(_seed_db())
    reads = [(m, p) for m, p in _admin_routes(app) if m == "GET"]
    assert len(reads) >= 10, reads
    for method, path in reads:
        view = _ask(app, method, path, VIEW)
        super_response = _ask(app, method, path, SUPER)
        # 보기 전용이 보는 읽기 화면은 총관리자와 정확히 같은 상태다. 총관리자가
        # 200인 목록은 200이고, 존재하지 않는 항목 하나의 404라면 역할이 아니라
        # 데이터가 낸 것이다(둘 다 같은 404).
        assert view.status_code == super_response.status_code, (method, path)
        assert view.status_code != 403, (method, path, _code(view))


def test_the_session_reports_the_view_only_role_and_its_limits():
    app, _ = _app(_seed_db())
    response = _ask(app, "GET", "/api/admin/session", VIEW)
    assert response.status_code == 200
    body = response.json()
    assert body["role"] == "VIEW_ONLY"
    assert body["capabilities"]["admin_hub"] is True
    assert body["capabilities"]["central_model_admin"] is True
    assert body["capabilities"]["role_management"] is False
    assert body["capabilities"]["b66_platform_admin"] is False


def test_a_member_without_a_role_is_still_refused_and_a_guest_too():
    app, _ = _app(_seed_db())
    refused = _ask(app, "GET", "/api/admin/usage-log", MEMBER)
    assert refused.status_code == 403
    assert _code(refused) == "global_model_admin_forbidden"
    session = _ask(app, "GET", "/api/admin/session", MEMBER)
    assert session.status_code == 200
    assert session.json()["role"] is None

    async def guest():
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE)
        try:
            return await client.get("/api/admin/usage-log")
        finally:
            await client.aclose()

    assert asyncio.run(guest()).status_code == 401


def test_super_admin_keeps_its_write_and_assign_today():
    app, roles = _app(_seed_db())
    # 역할 지정(쓰기)은 지금과 같이 SUPER_ADMIN만 한다.
    assert _ask(app, "POST", "/api/admin/roles", SUPER,
                body={"user_id": MEMBER, "role": "ADMIN"}).status_code == 200
    assert asyncio.run(roles.role_for(MEMBER)) == "ADMIN"
    # 보기 전용은 관리자 역할을 받을 수 없는 게 아니라, 지정 주체가 아닌 것뿐이다.
    assert _ask(app, "POST", "/api/admin/roles", VIEW,
                body={"user_id": MEMBER, "role": "VIEW_ONLY"}).status_code == 403
    # SUPER_ADMIN 세션의 대표 쓰기(새 소식 작성)는 지금처럼 거절되지 않는다.
    assert _ask(app, "POST", "/api/admin/news", SUPER, body={}).status_code != 403


def test_view_only_write_refusal_carries_its_own_code():
    app, _ = _app(_seed_db())
    # 공유되는 문이 내는 전용 코드를 하나의 대표 쓰기로 고정한다(화면 안내가 읽는 값).
    response = _ask(app, "POST", "/api/admin/news", VIEW, body={})
    assert response.status_code == 403
    assert _code(response) == "view_only_admin_forbidden"


def test_role_assignment_rejects_unknown_roles_but_keeps_view_only():
    app, _ = _app(_seed_db())
    bad = _ask(app, "POST", "/api/admin/roles", SUPER,
               body={"user_id": MEMBER, "role": "OWNER"})
    assert bad.status_code == 400
    ok = _ask(app, "POST", "/api/admin/roles", SUPER,
              body={"user_id": MEMBER, "role": "VIEW_ONLY"})
    assert ok.status_code == 200
    assert ok.json()["assignment"]["role"] == "VIEW_ONLY"


def test_the_stored_role_survives_the_widened_check_and_the_audit_keeps_old_names():
    db = _seed_db()
    from app.platform_admin_roles import D1PlatformAdminRoleStore as Store

    store = Store(SqliteD1(db))
    asyncio.run(store.assign(actor_user_id=SUPER, target_user_id=VIEW, role="VIEW_ONLY"))
    assert asyncio.run(store.role_for(VIEW)) == "VIEW_ONLY"
    # 구 이름(ADMIN·SUPER_ADMIN)의 감사 행은 넓어진 검사에서도 그대로 읽힌다.
    db.execute(
        "INSERT INTO platform_admin_role_audit "
        "(target_user_id, actor_user_id, previous_role, current_role, changed_at) "
        "VALUES (?,?,?,?,?)", (VIEW, SUPER, "ADMIN", None, "2026-12-07T00:00:00.000Z"))
    audit = db.execute(
        "SELECT previous_role FROM platform_admin_role_audit "
        "ORDER BY id DESC LIMIT 1").fetchone()
    assert audit[0] == "ADMIN"


# ---- 보기 전용 읽기의 개인정보 가림 ------------------------------------------
# #9555: 보기 전용 세션의 응답은 회원의 이메일·이름을 서버에서 가린다.
# 총관리자 응답은 원본 그대로다. 의견 본문은 디자인에 필요하므로 그대로 둔다.


def _give_member_identity(db, *, email="member@example.test", name="김보기"):
    db.execute("UPDATE users SET email=?, display_name=? WHERE id=?",
               (email, name, MEMBER))


def test_view_only_member_list_masks_identity_and_the_super_admin_sees_it_as_is():
    db = _seed_db()
    _give_member_identity(db)
    app, _ = _app(db)
    view = _ask(app, "GET", "/api/admin/members", VIEW)
    assert view.status_code == 200
    row = next(m for m in view.json()["members"] if m["id"] == MEMBER)
    assert row["email"] == "me***@example.test"
    assert row["display_name"] == "김*"
    super_response = _ask(app, "GET", "/api/admin/members", SUPER)
    assert super_response.status_code == 200
    row = next(m for m in super_response.json()["members"] if m["id"] == MEMBER)
    assert row["email"] == "member@example.test"
    assert row["display_name"] == "김보기"


def test_view_only_member_detail_masks_identity_and_the_super_admin_sees_it_as_is():
    db = _seed_db()
    _give_member_identity(db, email="sender@example.test", name="이의견")
    app, _ = _app(db)
    view = _ask(app, "GET", f"/api/admin/members/{MEMBER}", VIEW)
    assert view.status_code == 200
    member = view.json()["member"]
    assert member["email"] == "se***@example.test"
    assert member["display_name"] == "이*"
    super_response = _ask(app, "GET", f"/api/admin/members/{MEMBER}", SUPER)
    assert super_response.json()["member"]["email"] == "sender@example.test"
    assert super_response.json()["member"]["display_name"] == "이의견"


def _seed_feedback(db):
    _give_member_identity(db, email="sender@example.test", name="이의견")
    db.execute("UPDATE users SET ai_tester=1 WHERE id=?", (MEMBER,))
    db.execute(
        "INSERT INTO product_feedback (id, user_id, body, screen_json, status,"
        " created_day, created_at, updated_at) VALUES (?,'" + MEMBER + "',?,?,?,?,?,?)",
        ("fb_" + "ab" * 16, "의견 본문입니다", None, "new", "2026-12-07",
         "2026-12-07T00:00:00Z", "2026-12-07T00:00:00Z"))


def test_view_only_feedback_inbox_masks_the_sender_and_keeps_the_body():
    db = _seed_db()
    _seed_feedback(db)
    app, _ = _app(db)
    view = _ask(app, "GET", "/api/admin/feedback", VIEW)
    assert view.status_code == 200
    item = view.json()["feedback"][0]
    assert item["body"] == "의견 본문입니다"
    assert item["sender_email"] == "se***@example.test"
    assert item["sender_display"] == "이*"
    super_response = _ask(app, "GET", "/api/admin/feedback", SUPER)
    assert super_response.status_code == 200
    item = super_response.json()["feedback"][0]
    assert item["body"] == "의견 본문입니다"
    assert item["sender_email"] == "sender@example.test"
    assert item["sender_display"] == "이의견"


def _seed_site_feedback(db):
    db.execute(
        "INSERT INTO site_feedback (id, site, body, status, created_day, created_at,"
        " updated_at, external_is_ai_customer, external_account_name)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        ("sf_" + "cd" * 16, "lovetree", "사이트 의견입니다", "new", "2026-12-07",
         "2026-12-07T00:00:00Z", "2026-12-07T00:00:00Z", 1, "러브유저"))


def test_view_only_site_feedback_masks_the_sender_label_and_keeps_the_body():
    db = _seed_db()
    _seed_site_feedback(db)
    app, _ = _app(db)
    view = _ask(app, "GET", "/api/admin/site-feedback", VIEW)
    assert view.status_code == 200
    item = view.json()["feedback"][0]
    assert item["body"] == "사이트 의견입니다"
    assert item["sender_label"] == "러* · AI 고객"
    assert item["external_account_name"] == "러*"
    super_response = _ask(app, "GET", "/api/admin/site-feedback", SUPER)
    assert super_response.status_code == 200
    item = super_response.json()["feedback"][0]
    assert item["body"] == "사이트 의견입니다"
    assert item["sender_label"] == "러브유저 · AI 고객"
    assert item["external_account_name"] == "러브유저"


def test_view_only_ops_audit_masks_the_actor_label_and_keeps_the_id():
    db = _seed_db()
    db.execute("UPDATE users SET display_name='박감사' WHERE id=?", (MEMBER,))
    db.execute(
        "INSERT INTO ops_audit_log (id, actor_user_id, action, target_type,"
        " target_id, detail_json, created_at) VALUES (?,?,?,?,?,?,?)",
        ("aud_" + "ef" * 16, MEMBER, "member_detail_view", "member", MEMBER,
         "{}", "2026-12-07T00:00:00Z"))
    app, _ = _app(db)
    view = _ask(app, "GET", "/api/admin/ops-audit", VIEW)
    assert view.status_code == 200
    row = view.json()["audit"][0]
    assert row["actor_label"] == "박*"
    assert row["actor_user_id"] == MEMBER
    super_response = _ask(app, "GET", "/api/admin/ops-audit", SUPER)
    assert super_response.status_code == 200
    row = super_response.json()["audit"][0]
    assert row["actor_label"] == "박감사"
    assert row["actor_user_id"] == MEMBER


def test_the_admin_key_list_never_carries_a_plaintext_key():
    db, _store = _persona_key_db()
    app, _ = _app(db)
    response = _ask(app, "GET", "/api/admin/persona-keys", VIEW)
    assert response.status_code == 200
    body = response.json()
    text = json.dumps(body, ensure_ascii=False)
    # 평문 키는 어떤 필드로도 나가지 않는다. 목록은 프리픽스만 실는다.
    assert KEY not in text
    row = body["persona_keys"][0]
    assert row["key_prefix"]
    assert "key" not in row


# ---- 키 세션 경계 -----------------------------------------------------------

KEY = "pak_" + "V" * 43


def _persona_key_db():
    db = _seed_db()
    # 키는 AI 고객 표시(ai_tester)가 있는 계정에만 발급된다: 운영에서 디자인
    # 계정도 같은 상태로 만들어진다(CTO 운영 단계의 전제).
    db.execute("UPDATE users SET ai_tester=1 WHERE id=?", (VIEW,))
    from app.persona_key_store import PersonaKeyStore

    store = PersonaKeyStore(SqliteD1(db))
    asyncio.run(store.create(VIEW, KEY, SUPER, "design"))
    return db, store


def test_a_view_only_account_keeps_its_key_and_ai_customer_status():
    db, store = _persona_key_db()
    # 역할을 부여해도(보기 전용) 키는 살아 있고, 이 계정은 AI 고객 자격을 유지해
    # 키 발급도 막히지 않는다(CTO가 언제든 발급·폐기할 수 있다).
    asyncio.run(_assign(SUPER, VIEW, "VIEW_ONLY", db))
    assert asyncio.run(store.find_live_by_key(KEY)) is not None
    assert asyncio.run(store.is_revoked(_key_id(db))) is False
    assert asyncio.run(store.is_ai_customer(VIEW)) is True


def test_a_full_admin_account_still_cannot_hold_or_use_a_key():
    db, store = _persona_key_db()
    asyncio.run(_assign(SUPER, VIEW, "ADMIN", db))
    assert asyncio.run(store.find_live_by_key(KEY)) is None
    assert asyncio.run(store.is_revoked(_key_id(db))) is True
    assert asyncio.run(store.is_ai_customer(VIEW)) is False


def _key_id(db):
    return db.execute("SELECT id FROM persona_keys LIMIT 1").fetchone()[0]


async def _assign(actor, target, role, db):
    from app.platform_admin_roles import D1PlatformAdminRoleStore

    await D1PlatformAdminRoleStore(SqliteD1(db)).assign(
        actor_user_id=actor, target_user_id=target, role=role)


# ---- 화면 계약(정적 소스) ---------------------------------------------------
# #8060: 원문 읽기는 _support가 맡고, 이 파일은 단언만 둔다.

from _support.admin_view_only_source import (  # noqa: E402
    admin_html as _hub_html,
    admin_js as _hub_js,
    admin_models_html as _models_html,
    admin_models_js as _models_js,
    admin_ops_js as _ops_js,
    admin_ops_news_js as _news_js,
    admin_ops_scores_js as _scores_js,
    admin_view_only_js as _view_only_js,
)


def test_both_admin_pages_load_the_view_only_module_and_stylesheet():
    hub, models = _hub_html(), _models_html()
    for page in (hub, models):
        assert "./admin-view-only.js" in page
        assert "./admin-view-only.css" in page
    # 모듈은 페이지의 자체 스크립트보다 먼저 실린다(호스트가 setRole을 부를 수 있게).
    assert hub.index("./admin-view-only.js") < hub.index("./admin.js")
    assert models.index("./admin-view-only.js") < models.index("./admin-models.js")


def test_the_view_only_module_locks_write_controls_and_leaves_reads_alone():
    source = _view_only_js()
    # 읽기 단추(새로 읽기·필터 칩·새로고침)는 잠그지 않는다.
    selectors = source.split("LOCK_SELECTORS = Object.freeze([")[1].split("]")[0]
    assert ".ops-filter" not in selectors
    assert "refreshBtn" not in selectors
    for selector in (".ops-reply-send", ".ops-ai-toggle", ".ops-status-select",
                     "[data-ext-page] .btn", "[data-admin-write]"):
        assert selector in source
    assert "data-admin-view-only" in source
    assert "보기 전용 계정" in source


def test_the_hub_labels_the_view_only_role_and_hands_it_to_the_module():
    source = _hub_js()
    assert "VIEW_ONLY" in source
    assert "PadiemAdminViewOnly.setRole" in source


def test_the_write_buttons_carry_the_marker_the_module_locks():
    hub, models = _hub_html(), _models_html()
    for marker in ("opsPcRolloutInitialize", "opsPcRolloutSave", "opsPcRolloutNext",
                   "opsPcRolloutPause", "opsPcRefreshPreview", "opsPcRefreshApply",
                   "opsScoreSubmit", "opsNewsSubmit"):
        line = next(line for line in hub.splitlines() if f'id="{marker}"' in line)
        assert 'data-admin-write="1"' in line, marker
    for marker in ("providerApplyBtn", "registerBtn", "modelProbeBtn", "modelApplyBtn",
                   "previewBtn", "applyBtn", "rollbackPreviewBtn", "routePreviewBtn",
                   "routeApplyBtn", "conversationPolicySaveGrade", "conversationPolicySave"):
        line = next(line for line in models.splitlines() if f'id="{marker}"' in line)
        assert 'data-admin-write="1"' in line, marker
    # 지우기·고치기(점수·새 소식)와 답글·메모 저장은 만들어질 때 표식이 붙는다.
    assert "dataset.adminWrite" in _scores_js()
    assert "dataset.adminWrite" in _news_js()
    assert '"ops-reply-send"' in _ops_js()
    # 로컬만 다루는 단추(입력 지우기·화면 이동)는 잠그지 않는다고 표시한다.
    for marker in ("providerResetBtn", "providerModelBtn", "modelResetBtn", "routeResetBtn"):
        line = next(line for line in models.splitlines() if f'id="{marker}"' in line)
        assert 'data-view-only-keep="1"' in line, marker


def test_view_only_pc_versions_mask_device_label_and_the_super_admin_sees_it_as_is():
    db = _seed_db()
    app, _ = _app(db)

    class Pairing:
        async def list_active_device_ids(self):
            return ["node//view-fixture"]

        async def list_helper_update_preferences(self, *, user_id):
            return [{"mesh_node_id": "node//view-fixture", "label": "민수 맥북"}]

    from app.mesh_device_drive_store import D1MeshDeviceDriveStore

    app.state.pc_device_pairing_store = Pairing()
    app.state.mesh_device_drive_store = D1MeshDeviceDriveStore(SqliteD1(db))
    view = _ask(app, "GET", "/api/admin/ops-pc-versions", VIEW)
    assert view.status_code == 200
    assert view.json()["devices"][0]["display_name"] == "민*"
    super_response = _ask(app, "GET", "/api/admin/ops-pc-versions", SUPER)
    assert super_response.status_code == 200
    assert super_response.json()["devices"][0]["display_name"] == "민수 맥북"
