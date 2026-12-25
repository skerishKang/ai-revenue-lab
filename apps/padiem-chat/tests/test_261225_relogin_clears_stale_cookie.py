"""다시 로그인하면 반드시 풀린다.

끝난 Chat 쿠키, 다른 회원의 Chat 쿠키, 범위가 다른 같은 이름의 쿠키 두 개가 브라우저에 남아
있어도 새 로그인이 막히지 않는다. 맞지 않는 쿠키를 받아들이는 것이 아니다: 거절하는 답이 그
쿠키를 지우고, 로그인은 옛 쿠키를 먼저 지운 뒤 새로 준다. 쿠키는 실제 브라우저처럼 쿠키
보관함이 주고받는다(주인 전용과 Domain 지정은 서로 다른 쿠키다).
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from padiem_control_plane import AuthSessionState
from padiem_control_plane.auth_sessions import AuthSessionSnapshot
from padiem_control_plane.contracts import CanonicalSubjectRef, SubjectType
from padiem_control_plane.tenants import TenantMembership, TenantMembershipRole, TenantMembershipState
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from app.auth import SESSION_COOKIE, create_session_token, decode_session_claims
from app.auth_routes import current_user_id, logout
from app.auth_validation_cache import SqliteAuthValidationCache
from app.config import Settings
from app.d1_sqlite import SqliteD1, connect
from app.login_session_cookies import cookie_domains, issue_login_session
from app.session_revocation_guard import ACCESS_COOKIE, SessionRevocationGuardMiddleware
from app.shared_auth_adapter import SharedAuthUnavailable
from app.shared_login_flow import MARKER_COOKIE, REFRESH_COOKIE, REFRESH_PATH, SharedLoginFlow
from app.shared_session_middleware import SharedSessionMiddleware

HOST, PARENT = "chat.example.test", "example.test"
BASE = "https://" + HOST
MEMBER, OTHER = "usr_" + "a" * 32, "usr_" + "b" * 32
ACCOUNT = {MEMBER: "sub_" + "c" * 24, OTHER: "sub_" + "d" * 24}
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
pytestmark = pytest.mark.asyncio


class Ended(Exception):
    code = "canonical_auth_session_not_found"


class Authority:
    """세션을 만들고, 묻고, 끝내는 권한 서버. down 이면 만들지 못한다."""

    def __init__(self):
        self.sessions, self.down, self.unreachable, self.made = {}, False, False, 0

    async def resolve_active_memberships(self, *, canonical_subject_id):
        return ()

    async def create_tenant(self):
        return "tenant_" + "e" * 32

    async def assign_tenant_membership(self, *, tenant_id, canonical_subject_id, role):
        return TenantMembership(tenant_id=tenant_id, canonical_subject_id=canonical_subject_id,
                                state=TenantMembershipState.ACTIVE, role=TenantMembershipRole(role))

    async def resolve_active_tenant_membership(self, *, tenant_id, canonical_subject_id, now):
        return None

    async def establish_auth_session(self, *, product_id, subject, authenticated_at, not_after):
        if self.down:
            raise RuntimeError("synthetic authority failure")
        session = AuthSessionSnapshot(
            session_id=f"sess_live_{self.made:016d}", product_id=product_id, subject=subject,
            issued_at=authenticated_at, expires_at=not_after, state=AuthSessionState.ACTIVE,
            revision=1, tenant_id="tenant_" + "e" * 32)
        self.sessions[session.session_id] = session
        self.made += 1
        return session

    async def resolve_auth_session(self, *, session_id):
        if self.unreachable:
            raise RuntimeError("synthetic authority outage")
        if session_id not in self.sessions:
            raise Ended()
        return self.sessions[session_id]

    async def revoke_auth_session(self, *, product_id, session_id):
        return self.sessions.pop(session_id, None) is not None


class Tokens:
    """공용 로그인 토큰: "acc.<회원>.<번호>" 만 맞는 토큰이다."""

    def verify(self, token):
        kind, who, number = (token.split(".") + ["", ""])[:3]
        if kind != "acc" or who not in ACCOUNT:
            raise ValueError("invalid_token")
        return {"accountId": ACCOUNT[who], "sessionId": f"shared-{who[-4:]}-{number}",
                "expiresAt": int(time.time()) + 900}

    async def user_id(self, request, token):
        try:
            return next(user for user, account in ACCOUNT.items() if account == self.verify(token)["accountId"])
        except ValueError as error:
            raise SharedAuthUnavailable("shared_auth_failed") from error


class Browser:
    """한 브라우저: 쿠키 보관함 하나와 이 서버."""

    def __init__(self, tmp_path, *, local, authority=True, also=None):
        self.settings = Settings.from_values(
            runtime_mode="mock", auth_mode="password", public_base_url=BASE, public_base_urls=also,
            session_secret="relogin-261225-session-secret-not-real-0000", local_verify_enabled=local)
        conn = connect(str(tmp_path / f"chat-{len(list(tmp_path.iterdir()))}.sqlite3"))
        for name in ("001_auth_history.sql", "007_control_plane_identity_shadow.sql", "087_auth_validation_cache.sql",
                     "088_shared_account_link_cache.sql", "106_shared_session_revoke_pending.sql"):
            conn.executescript((MIGRATIONS / name).read_text(encoding="utf-8"))
        for user, account in ACCOUNT.items():
            conn.execute(
                "INSERT INTO users (id, auth_provider, provider_subject, email, display_name, picture_url,"
                " created_at, updated_at) VALUES (?, 'google', ?, ?, 'Member', '', '2026-12-25', '2026-12-25')",
                (user, "shared:" + account, user[-4:] + "@example.test"))
        conn.commit()
        self.conn, self.local, self.tokens, self.who, self.issued = conn, local, Tokens(), MEMBER, 0
        self.authority = Authority() if authority else None
        self.cache = SqliteAuthValidationCache(SqliteD1(conn), ttl_seconds=30, session_ttl_seconds=300,
                                               link_ttl_seconds=600)

        async def exchange(url, data):
            self.issued += 1
            return {"access_token": f"acc.{self.who}.{self.issued}", "refresh_token": f"ref.{self.issued}"}

        async def issue(request, user, access, refresh):
            return await issue_login_session(request, user, access, refresh, verifier=self.tokens)

        flow = SharedLoginFlow(
            state_key=b"x" * 32, client_id="b62", kid="test", public_base_url=BASE,
            client_jwk={"kty": "EC", "crv": "P-256", "x": "x", "y": "y", "d": "d"},
            operator_guard=lambda request: False, legacy_user=lambda request: None,
            comparator=lambda *args: None, exchange=exchange, crypto=SimpleNamespace(sign=self._sign),
            resolve_account=self.tokens.user_id, issue_session=issue, revoke_session=lambda data: None)
        flow.auth = SimpleNamespace(verifier=self.tokens, user_id=self.tokens.user_id)

        async def whoami(request: Request):
            user = current_user_id(request)
            return JSONResponse({"user": user}, status_code=200 if user else 401)

        async def kept(request: Request):  # 답에 붙는 캐시 표시를 시험이 고른다
            return Response("x", headers=dict(pair.split("=", 1) for pair in request.query_params.getlist("h")))

        app = Starlette(routes=[Route("/api/whoami", whoami), Route("/kept", kept),
                                Route("/api/auth/logout", logout, methods=["POST"]), *flow.login_routes()])
        self.app = app
        app.state.settings, app.state.auth_validation_cache = self.settings, self.cache
        app.state.local_token_verifier, app.state.shared_login_flow = self.tokens, flow
        app.state.control_plane_identity_authority = self.authority
        app.state.identity_shadow_store = SimpleNamespace(save_projection=self._saved) if authority else None
        app.state.account_data_db = SqliteD1(conn)
        app.add_middleware(SessionRevocationGuardMiddleware)
        app.add_middleware(SharedSessionMiddleware, flow=flow)
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE)

    @staticmethod
    async def _sign(key, data):
        return b"x" * 64

    @staticmethod
    async def _saved(bridged):
        return None

    async def chat_cookie(self, user, *, ended=False, domain=HOST):
        """그 회원의 Chat 쿠키를 보관함에 넣는다. ended: 그 세션은 이미 끝났다."""
        now = datetime.now(timezone.utc)
        session = await self.authority.establish_auth_session(
            product_id="b62", subject=CanonicalSubjectRef(subject_type=SubjectType.USER, subject_id=ACCOUNT[user]),
            authenticated_at=now, not_after=now + timedelta(hours=1)) if self.authority else None
        sid = session.session_id if session else None
        if ended:
            await self.authority.revoke_auth_session(product_id="b62", session_id=sid)
            await self.cache.record_revocation(session_ids=(sid,), account_ids=(), user_ids=())
        self.http.cookies.set(SESSION_COOKIE, create_session_token(self.settings, user, canonical_session_id=sid),
                              domain=domain, path="/")

    def shared_login(self, user):
        self.http.cookies.set(ACCESS_COOKIE, f"acc.{user}.seed", domain=HOST, path="/")
        self.http.cookies.set(MARKER_COOKIE, "1", domain=HOST, path="/")

    def held(self, name=SESSION_COOKIE):
        return [(cookie.domain, cookie.value) for cookie in self.http.cookies.jar if cookie.name == name]

    async def ask(self):
        reply = await self.http.get("/api/whoami")
        return reply.status_code, reply.json().get("user"), reply

    async def login(self, user=MEMBER):
        """로그인 단추부터 돌아오기까지. (시작을 누른 횟수, 돌아온 답)"""
        self.who = user
        for presses in (1, 2):
            start = await self.http.get("/auth/shared/start")
            if start.status_code == 302:
                break
        state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
        return presses, await self.http.get(f"/auth/shared/callback?state={state}&code=synthetic")


@pytest.fixture
def browser(tmp_path):
    made = []

    def make(**options):
        made.append(Browser(tmp_path, **options))
        return made[-1]

    yield make
    for one in made:
        one.conn.close()


async def seed(b, case):
    if case in ("chat_only", "two_chat_cookies"):
        await b.chat_cookie(MEMBER)
    if case in ("ended_chat_cookie", "both_ended"):
        await b.chat_cookie(MEMBER, ended=True)
    if case == "other_members_chat_cookie":
        await b.chat_cookie(OTHER)
    if case == "two_chat_cookies":
        await b.chat_cookie(OTHER, domain="." + PARENT)  # 다른 범위에 심긴 같은 이름의 쿠키
    if case == "both_ended":  # 끝난 로그인의 쿠키가 둘 다 브라우저에 남아 있다
        b.http.cookies.set(ACCESS_COOKIE, "acc.ended.0", domain=HOST, path="/")
        b.http.cookies.set(MARKER_COOKIE, "1", domain=HOST, path="/")
    elif case != "chat_only":
        b.shared_login(MEMBER)


CASES = ("chat_only", "shared_only", "both_ended", "ended_chat_cookie", "other_members_chat_cookie",
         "two_chat_cookies")
LOGGED_IN_FIRST = ("chat_only", "shared_only")  # 나머지는 다시 로그인하기 전에 막혀 있다


@pytest.mark.parametrize("local", [True, False])
@pytest.mark.parametrize("asked_first", [True, False])
@pytest.mark.parametrize("case", CASES)
async def test_a_new_sign_in_always_opens_the_account(browser, case, asked_first, local):
    b = browser(local=local)
    await seed(b, case)
    if asked_first:
        first = (await b.ask())[:2]
        if local:
            assert first == ((200, MEMBER) if case in LOGGED_IN_FIRST else (401, None))
    presses, back = await b.login(MEMBER)
    assert back.status_code == 302, back.text
    # 중복 쿠키를 든 채 누른 첫 시작은 거절되며 그 답이 쿠키를 지운다. 두 번째는 통한다.
    assert presses == (2 if case == "two_chat_cookies" and not asked_first and not local else 1)
    assert (await b.ask())[:2] == (200, MEMBER)
    held = b.held()
    assert [domain for domain, _ in held] == [HOST], held  # 하나만, 주인 전용으로
    assert decode_session_claims(b.settings, held[0][1]).user_id == MEMBER


@pytest.mark.parametrize("case,then", [
    ("ended_chat_cookie", (200, MEMBER)),         # 공용 로그인은 그대로라 다음 요청부터 바로 통한다
    ("other_members_chat_cookie", (401, None)),   # 두 회원의 쿠키: 어느 쪽도 받지 않고 둘 다 지운다
    ("two_chat_cookies", (200, MEMBER)),
])
async def test_the_refusal_removes_the_cookie_it_refused(browser, case, then):
    b = browser(local=True)
    await seed(b, case)
    status, user, reply = await b.ask()
    assert (status, user) == (401, None)
    assert removed_scopes(reply) == [None, HOST, PARENT]  # 주인 전용과 Domain 지정 범위 모두
    assert b.held() == []
    assert bool(b.held(ACCESS_COOKIE)) is (case != "other_members_chat_cookie")
    assert (await b.ask())[:2] == then


async def test_nobody_becomes_the_member_whose_cookie_was_planted(browser):
    """다른 범위에 심긴 남의 쿠키는 받아들여지지 않고, 다시 로그인한 뒤에도 남지 않는다."""
    for local in (True, False):
        b = browser(local=local)
        await b.chat_cookie(MEMBER)
        await b.chat_cookie(OTHER, domain="." + PARENT)
        assert (await b.ask())[:2] == (401, None)
        assert (await b.login(MEMBER))[1].status_code == 302
        assert (await b.ask())[:2] == (200, MEMBER)
        assert all(decode_session_claims(b.settings, value).user_id == MEMBER for _, value in b.held())


@pytest.mark.parametrize("local", [True, False])
async def test_a_leftover_cookie_in_the_other_scope_does_not_lock_the_browser_out(browser, local):
    """다른 범위에 낡은 쿠키 하나만 남은 브라우저: 거절하는 답이 지우고, 지워지기 전에 로그인해도 하나만 남는다."""
    b = browser(local=local)
    await b.chat_cookie(OTHER, ended=True, domain="." + PARENT)
    assert (await b.ask())[:2] == (401, None) and b.held() == []
    await b.chat_cookie(OTHER, ended=True, domain="." + PARENT)
    _, back = await b.login(MEMBER)
    assert back.status_code == 302 and (await b.ask())[:2] == (200, MEMBER)
    assert [domain for domain, _ in b.held()] == [HOST]


@pytest.mark.parametrize("local", [True, False])
async def test_a_live_chat_cookie_is_kept_when_only_the_other_login_is_bad(browser, local):
    b = browser(local=local)
    await b.chat_cookie(MEMBER)
    b.http.cookies.set(ACCESS_COOKIE, "acc.nobody.1", domain=HOST, path="/")
    status, _, reply = await b.ask()
    assert status == (401 if local else 200)
    assert not reply.headers.get_list("set-cookie") and len(b.held()) == 1


@pytest.mark.parametrize("local", [True, False])
async def test_a_sign_in_that_cannot_make_the_chat_session_ends_retryable(browser, local):
    b = browser(local=local)
    await seed(b, "ended_chat_cookie")
    b.authority.down = True
    _, back = await b.login(MEMBER)
    assert back.status_code == 503 and "text/html" in back.headers["content-type"]
    assert back.headers["x-padiem-login-code"] == "issue_session.issue_session_failed"
    answered = back.headers.get_list("set-cookie")
    assert not [item for item in answered if item.startswith((ACCESS_COOKIE, REFRESH_COOKIE))]  # 반쪽 로그인을 주지 않는다
    assert b.held() == []  # 다음 시도를 막을 옛 쿠키는 이 답이 지웠다
    b.authority.down = False
    _, back = await b.login(MEMBER)
    assert back.status_code == 302 and (await b.ask())[:2] == (200, MEMBER)


async def test_a_deployment_without_canonical_sessions_signs_in_as_before(browser):
    b = browser(local=False, authority=False)
    _, back = await b.login(MEMBER)
    assert back.status_code == 302 and (await b.ask())[:2] == (200, MEMBER)


@pytest.mark.parametrize("local", [True, False])
async def test_sign_out_answers_exactly_as_before(browser, local):
    b = browser(local=local)
    await b.login(MEMBER)
    reply = await b.http.post("/api/auth/logout")
    assert reply.status_code == 200 and reply.json() == {"ok": True}
    removed = reply.headers.get_list("set-cookie")
    assert [item.split("=", 1)[0] for item in removed] == [
        ACCESS_COOKIE, REFRESH_COOKIE, MARKER_COOKIE, "__Host-padiem-shared-state",
        "__Host-padiem-login-return", SESSION_COOKIE]
    assert all("Max-Age=0" in item and "Domain=" not in item for item in removed)
    assert f"Path={REFRESH_PATH}" in removed[1]
    assert b.held() == [] and (await b.ask())[:2] == (401, None)


@pytest.mark.parametrize("local", [True, False])
async def test_an_ended_chat_cookie_alone_is_removed_by_the_answer_that_refuses_it(browser, local):
    b = browser(local=local)
    await b.chat_cookie(MEMBER, ended=True)
    assert (await b.ask())[:2] == (401, None) and b.held() == []


@pytest.mark.parametrize("local", [True, False])
async def test_a_cookie_that_could_not_be_checked_is_kept(browser, local):
    """확인하지 못한 것은 끝난 것이 아니다: 503 으로 답하고 쿠키는 그대로 둔다."""
    b = browser(local=local)
    await b.chat_cookie(MEMBER)
    b.authority.unreachable = True
    status, _, reply = await b.ask()
    assert status == 503 and not reply.headers.get_list("set-cookie") and len(b.held()) == 1
    b.authority.unreachable = False
    assert (await b.ask())[:2] == (200, MEMBER)


async def test_an_account_wide_denial_does_not_remove_a_cookie(browser):
    """계정 전체를 잠깐 막는 표시는 그 쿠키가 끝났다는 뜻이 아니다. 거절만 하고 지우지 않는다."""
    b = browser(local=True)
    await b.cache.record_revocation(session_ids=(), account_ids=(), user_ids=(MEMBER,))
    await b.chat_cookie(MEMBER)
    status, _, reply = await b.ask()
    assert status == 401 and not reply.headers.get_list("set-cookie") and len(b.held()) == 1


async def test_a_session_whose_persona_key_ended_is_removed(browser):
    b = browser(local=True)

    async def is_revoked(key_id):
        return True

    b.app.state.persona_key_store = SimpleNamespace(is_revoked=is_revoked)
    b.shared_login(MEMBER)
    b.http.cookies.set(SESSION_COOKIE, create_session_token(
        b.settings, MEMBER, canonical_session_id="sess_persona_0001", persona_key_id="pkey_" + "0" * 32),
        domain=HOST, path="/")
    assert (await b.ask())[:2] == (401, None) and b.held() == []
    assert (await b.ask())[:2] == (200, MEMBER)


@pytest.mark.parametrize("marks,removed", [
    ([], True),                                               # 캐시가 볼 표시가 없는 답
    (["cache-control=no-store"], True),
    (["cache-control=private, max-age=300"], True),
    (["cache-control=public, max-age=300"], False),           # 다른 브라우저에게 다시 줄 수 있는 답
    (["cache-control=no-cache", "etag=abc"], False),
    (["etag=abc"], False),
    (["last-modified=Fri, 25 Dec 2026 00:00:00 GMT"], False),
])
async def test_a_removal_never_rides_on_an_answer_a_shared_cache_may_keep(browser, marks, removed):
    b = browser(local=False)
    await b.chat_cookie(MEMBER, ended=True)
    reply = await b.http.get("/kept", params=[("h", mark) for mark in marks])
    assert bool(reply.headers.get_list("set-cookie")) is removed
    assert (b.held() == []) is removed
    assert (await b.ask())[0] == 401 and b.held() == []  # 지우기는 다음의 개인 답에 실린다


async def test_a_sign_in_that_gives_no_chat_cookie_does_not_leave_the_old_one(browser, monkeypatch):
    """세션을 묶지 않는 구성에서 새 Chat 쿠키를 못 줘도, 남의 옛 쿠키가 새 로그인 옆에 남지 않는다."""
    async def gives_nothing(response, request, **facts):
        return None

    monkeypatch.setattr("app.shared_login_flow.attach_chat_default_session", gives_nothing)
    b = browser(local=True, authority=False)
    await b.chat_cookie(OTHER)
    _, back = await b.login(MEMBER)
    assert back.status_code == 302 and b.held() == []
    assert (await b.ask())[:2] == (200, MEMBER)


def removed_scopes(reply):
    """답이 지운 Chat 쿠키의 범위들. None 은 주인 전용."""
    scopes = []
    for item in reply.headers.get_list("set-cookie"):
        if item.startswith(SESSION_COOKIE + "=") and "Max-Age=0" in item:
            named = [part.split("=", 1)[1] for part in item.split("; ") if part.startswith("Domain=")]
            scopes.append(named[0] if named else None)
    return scopes


async def test_the_scopes_come_from_the_configured_addresses_not_from_the_request(browser):
    """지울 범위는 설정된 주소가 정한다. 요청이 보낸 Host 는 답에 쓰이지 않는다."""
    b = browser(local=False, also="https://entry.pages.test")
    await b.chat_cookie(MEMBER, ended=True)
    reply = await b.http.get("/api/whoami", headers={"host": "a.b.c.d.e.f.somewhere-else.test"})
    assert reply.status_code == 401
    assert removed_scopes(reply) == [None, HOST, PARENT, "entry.pages.test", "pages.test"]


async def test_the_scopes_a_same_named_cookie_can_have():
    assert cookie_domains("chat.example.test:8443", "https://chat.example.test/") == (HOST, PARENT)
    assert cookie_domains("a.chat.example.test") == ("a.chat.example.test", HOST, PARENT)
    for no_domain in ("localhost", "127.0.0.1:8793", "[::1]:8793", "", None):
        assert cookie_domains(no_domain) == ()
