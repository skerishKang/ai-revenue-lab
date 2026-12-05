"""#9377 AI 고객 전용 '키 로그인' — 발급·키로 로그인·끊기.

일반 API 키가 아니다. 키 하나로 그 AI 고객 계정의 보통 세션만 얻는다.

지키는 것:
  1. 맞는 키 → 기존 로그인과 같은 세션 쿠키(같은 속성·같은 수명);
  2. 틀린·끊긴·모양 틀린 키 → 이유를 구분하지 않는 같은 401;
  3. 같은 곳의 반복 실패 → 429(기존 로그인 실패 계량기와 그 숫자를 그대로 쓴다);
  4. AI 고객 역할이 아닌 계정에는 발급하지 않는다;
  5. 끊으면 그 키로 연 세션도 끝난다(보통 세션은 그대로);
  6. 키 세션에서 막는 것은 비밀번호 바꾸기·탈퇴·결제뿐;
  7. 키 원본은 발급 응답에 한 번만 — 목록·DB·로그·화면 출력에 없다;
  8. 관리자가 아니면 관리 주소를 못 쓴다.
"""
import asyncio
import base64
import hashlib
import json
import logging
import re
import secrets
from types import SimpleNamespace

from starlette.requests import Request
from starlette.responses import JSONResponse

from app.auth import (SESSION_COOKIE, create_session_token, decode_session_claims,
                      session_cookie_kwargs)
from app.auth_abuse import (IDENTIFIER_DAILY_FAILURE_LIMIT, AuthAbuseGate,
                            InMemoryAuthAbuseStore)
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.ops_audit_store import OpsAuditStore
from _support.ops_audit_helpers import AdminAuthority, OTHER, OWNER, database
from sid_session_helper import sid_session_token

BASE = 'https://chat.example.test'
# 서명 키는 실행 때 만든다 — 시험 파일에 비밀값처럼 보이는 글자를 두지 않는다.
SETTINGS = Settings(auth_mode='password', public_base_url=BASE,
                    session_secret=secrets.token_urlsafe(32),
                    password_rpc_secret=secrets.token_urlsafe(32),
                    auth_admin_secret=secrets.token_urlsafe(32))
AI = 'usr_' + 'c' * 32            # AI 고객 역할 계정
ADMIN, MEMBER = OTHER, OWNER      # 시험 관리자 판정: OTHER 만 관리자
LOGIN_PATH = '/api/auth/persona-key'
ADMIN_PATH = '/api/admin/persona-keys'
INVALID = {'error': {'code': 'persona_key_invalid'}}
FORBIDDEN_IN_KEY_SESSION = 'persona_key_session_forbidden'


def _routes():
    from app import persona_key_routes
    return persona_key_routes


async def _none(*_args, **_kwargs):
    return None


class World:
    """한 시험이 쓰는 DB·저장소·앱 상태."""

    def __init__(self):
        from app.persona_key_store import PersonaKeyStore
        self.db, _ = database(full=True)
        self.add_account(AI, name='시험 고객', ai_customer=True)
        adapter = SqliteD1(self.db)
        self.keys = PersonaKeyStore(adapter)
        self.audit = OpsAuditStore(adapter)
        self.gate = AuthAbuseGate(SETTINGS, InMemoryAuthAbuseStore())
        self.confirmation_failures = 0
        # 비밀번호 바꾸기 라우트가 요구하는 저장소 모양(시험에서는 자격 없음으로 답한다).
        self.history = SimpleNamespace(
            register_password_user=_none, find_password_credential=_none,
            find_password_credential_by_user_id=_none, update_password_credential=_none,
            record_password_failure=_none, reset_password_failures=_none)

    def add_account(self, user_id, *, name='', ai_customer=False):
        self.db.execute(
            "INSERT INTO users (id,auth_provider,provider_subject,email,display_name,"
            "picture_url,created_at,updated_at) VALUES (?,'google',?,'fixture@example.test',?,'','','')",
            (user_id, user_id, name))
        self.db.execute('UPDATE users SET ai_tester=? WHERE id=?', (1 if ai_customer else 0, user_id))

    async def confirm_email(self, **_kwargs):
        self.confirmation_calls = getattr(self, 'confirmation_calls', 0) + 1
        if self.confirmation_failures:
            self.confirmation_failures -= 1
            return SimpleNamespace(status_code=503, json=lambda: {})
        return SimpleNamespace(status_code=200, json=lambda: {'ok': True, 'updated': 1})

    def state(self):
        return SimpleNamespace(
            settings=SETTINGS, history_store=self.history, persona_key_store=self.keys,
            ops_audit_store=self.audit, central_model_admin_authorizer=AdminAuthority(),
            auth_abuse_gate=self.gate, persona_email_confirmation_transport=self.confirm_email)

    def request(self, *, path, method='POST', body=None, raw=None, user=None, cookie=None,
                ip='203.0.113.7', key_id=''):
        headers = [(b'content-type', b'application/json'), (b'origin', BASE.encode())]
        if ip:
            headers.append((b'cf-connecting-ip', ip.encode()))
        token = cookie or (sid_session_token(SETTINGS, user) if user else None)
        if token:
            headers.append((b'cookie', (SESSION_COOKIE + '=' + token).encode()))
        data = raw if raw is not None else json.dumps(body if body is not None else {}).encode()

        async def receive():
            return {'type': 'http.request', 'body': data, 'more_body': False}
        return Request({'type': 'http', 'method': method, 'path': path, 'query_string': b'',
                        'headers': headers, 'app': SimpleNamespace(state=self.state()),
                        'path_params': {'key_id': key_id}}, receive)

    def key_rows(self):
        return self.db.execute('SELECT COUNT(*) FROM persona_keys').fetchone()[0]


def payload(response):
    return json.loads(response.body)


def _cookies(response):
    return [value for name, value in response.raw_headers if name == b'set-cookie']


def _session_cookie(response):
    found = [raw.decode() for raw in _cookies(response) if raw.startswith(SESSION_COOKIE.encode() + b'=')]
    assert len(found) == 1
    return found[0].split(';', 1)[0].split('=', 1)[1], found[0]


async def _issue(world, account=AI, user=ADMIN, label="round runner"):
    response = await _routes().admin_persona_keys_issue(
        world.request(path=ADMIN_PATH, user=user, body={'account_id': account, 'label': label}))
    return response, payload(response)

async def _login(world, key, *, ip='203.0.113.7', raw=None, body=None):
    return await _routes().persona_key_login(world.request(
        path=LOGIN_PATH, body=body if body is not None else {'key': key}, raw=raw, ip=ip))


async def _revoke(world, key_id, user=ADMIN):
    return await _routes().admin_persona_keys_revoke(world.request(
        path=f'{ADMIN_PATH}/{key_id}/revoke', user=user, key_id=key_id))


async def _guarded_user(world, token):
    """요청마다 도는 세션 확인을 거친 뒤 라우트가 보게 되는 로그인 계정."""
    from app.auth_routes import current_user_id
    from app.session_revocation_guard import SessionRevocationGuardMiddleware
    seen = {}

    async def inner(scope, receive, send):
        seen['user'] = current_user_id(Request(scope, receive))
        await JSONResponse({})(scope, receive, send)

    async def receive():
        return {'type': 'http.request', 'body': b'', 'more_body': False}

    async def send(_message):
        return None
    scope = {'type': 'http', 'method': 'GET', 'path': '/api/chat/feedback', 'query_string': b'',
             'headers': [(b'cookie', f'{SESSION_COOKIE}={token}'.encode())],
             'app': SimpleNamespace(state=world.state())}
    await SessionRevocationGuardMiddleware(inner)(scope, receive, send)
    assert 'user' in seen      # 오류 응답이 아니라 라우트까지 갔다
    return seen['user']


def scenario(test):
    def wrapper(*args, **kwargs):
        world = World()
        try:
            asyncio.run(test(world, *args, **kwargs))
        finally:
            world.db.close()
    wrapper.__name__ = test.__name__
    wrapper.__doc__ = test.__doc__
    return wrapper


# ---- 1. 맞는 키 → 세션 -------------------------------------------------------

@scenario
async def test_correct_key_opens_the_accounts_ordinary_session(world):
    response, issued = await _issue(world)
    assert response.status_code == 200 and issued['ok'] is True
    key = issued['key']
    assert re.fullmatch(r'pak_[A-Za-z0-9_-]{43}', key)
    assert len(base64.urlsafe_b64decode(key[4:] + '=')) == 32
    assert issued['persona_key']['label'] == 'round runner'
    assert issued['persona_key']['key_prefix'] == key[:8]
    login = await _login(world, key)
    assert login.status_code == 200
    body = payload(login)
    assert body['ok'] is True
    assert body['account'] == {'display_name': '시험 고객', 'ai_customer': True}
    assert body['session_expires_at'].endswith('Z')
    assert key not in login.body.decode()
    value, raw = _session_cookie(login)
    claims = decode_session_claims(SETTINGS, value)
    assert claims is not None and claims.user_id == AI
    assert claims.persona_key_id == issued['persona_key']['id']
    # 기존 로그인과 같은 쿠키 속성·같은 수명.
    expected = session_cookie_kwargs(SETTINGS)
    reference = JSONResponse({})
    reference.set_cookie(SESSION_COOKIE, value, **expected)
    assert raw == _session_cookie(reference)[1]
    assert f"Max-Age={SETTINGS.session_max_age_seconds}" in raw
    # 그 세션은 보통 회원 세션으로 통한다.
    assert await _guarded_user(world, value) == AI


# ---- 2. 실패는 모두 같은 401 -------------------------------------------------

@scenario
async def test_every_failure_is_the_same_401(world):
    _, live = await _issue(world)
    _, cut = await _issue(world)
    assert (await _revoke(world, cut['persona_key']['id'])).status_code == 200
    former = 'usr_' + 'd' * 32
    world.add_account(former, ai_customer=True)
    _, demoted = await _issue(world, account=former)
    world.db.execute('UPDATE users SET ai_tester=0 WHERE id=?', (former,))
    attempts = [
        {'body': {'key': 'pak_' + secrets.token_urlsafe(32)}},   # 없는 키
        {'body': {'key': cut['key']}},                           # 끊긴 키
        {'body': {'key': demoted['key']}},                       # 이제 AI 고객이 아닌 계정의 키
        {'body': {'key': 'pak_short'}},                          # 모양 틀림
        {'body': {'key': live['key'][4:]}},                      # 앞머리 없음
        {'body': {'key': live['key'] + 'A'}},                    # 길이 틀림
        {'body': {'key': 12345}},
        {'body': {}},
        {'body': {'key': live['key'], 'account_id': AI}},        # 정해진 본문이 아님
        {'raw': b'not json'},
    ]
    seen = set()
    for index, attempt in enumerate(attempts):
        response = await _login(world, None, ip=f'198.51.100.{index + 1}', **attempt)
        assert response.status_code == 401
        assert payload(response) == INVALID
        assert _cookies(response) == []
        seen.add(response.body)
    assert len(seen) == 1
    # 살아 있는 키는 그 사이에도 그대로 통한다.
    assert (await _login(world, live['key'])).status_code == 200


# ---- 3. 반복 실패 → 429 ------------------------------------------------------

@scenario
async def test_repeated_failures_from_one_place_become_429(world):
    _, issued = await _issue(world)
    wrong = 'pak_' + secrets.token_urlsafe(32)
    for _ in range(IDENTIFIER_DAILY_FAILURE_LIMIT):
        assert (await _login(world, wrong, ip='192.0.2.10')).status_code == 401
    limited = await _login(world, wrong, ip='192.0.2.10')
    assert limited.status_code == 429
    assert payload(limited) == {'error': {'code': 'persona_key_rate_limited'}}
    assert _cookies(limited) == []
    # 다른 곳에서 온 실패는 따로 센다.
    assert (await _login(world, wrong, ip='192.0.2.11')).status_code == 401
    assert issued['key'] not in limited.body.decode()


# ---- 4. AI 고객 역할 계정에만 발급 -------------------------------------------

@scenario
async def test_issue_refuses_accounts_without_the_ai_customer_role(world):
    for account in (MEMBER, ADMIN, 'usr_' + 'e' * 32, 'not-an-account', None):
        response, body = await _issue(world, account=account)
        assert response.status_code == 400
        assert body == {'ok': False, 'error': {'code': 'persona_key_account_not_ai_customer'}}
    assert world.key_rows() == 0


@scenario
async def test_auth_confirmation_failure_revokes_the_new_key_instead_of_failing_open(world):
    world.confirmation_failures = 1
    response, body = await _issue(world)
    assert response.status_code == 503
    assert body == {'ok': False, 'error': {'code': 'persona_email_confirmation_failed'}}
    assert 'key' not in body and 'pak_' not in response.body.decode()
    assert world.key_rows() == 1
    assert world.db.execute('SELECT revoked_at IS NOT NULL FROM persona_keys').fetchone()[0] == 1
    assert world.db.execute('SELECT COUNT(*) FROM persona_keys WHERE revoked_at IS NULL').fetchone()[0] == 0


# ---- 5. 끊으면 그 키의 세션도 끝난다 -----------------------------------------

@scenario
async def test_revoking_a_key_ends_its_sessions(world):
    _, issued = await _issue(world)
    _, other = await _issue(world)
    session, _ = _session_cookie(await _login(world, issued['key']))
    other_session, _ = _session_cookie(await _login(world, other['key']))
    assert await _guarded_user(world, session) == AI
    revoked = await _revoke(world, issued['persona_key']['id'])
    assert revoked.status_code == 200
    assert payload(revoked)['persona_key']['revoked'] is True
    assert issued['key'] not in revoked.body.decode()
    assert await _guarded_user(world, session) is None          # 그 키의 세션은 끝
    assert (await _login(world, issued['key'])).status_code == 401
    # 다른 키의 세션과 키 없이 연 보통 세션은 그대로.
    assert await _guarded_user(world, other_session) == AI
    assert await _guarded_user(
        world, create_session_token(SETTINGS, AI, canonical_session_id=None)) == AI
    # 없는 키를 끊으려 하면 404, 두 번 끊어도 같은 답.
    assert (await _revoke(world, 'pkey_' + 'f' * 32)).status_code == 404
    assert (await _revoke(world, issued['persona_key']['id'])).status_code == 200


# ---- 6. 키 세션에서 막는 세 가지 ---------------------------------------------

@scenario
async def test_key_session_blocks_password_change_and_account_deletion(world):
    from app.account_deletion import account_delete, shared_account_delete
    from app.auth_routes import password_change
    _, issued = await _issue(world)
    session, _ = _session_cookie(await _login(world, issued['key']))
    targets = (
        (password_change, '/api/auth/password/change',
         {'current_password': 'a', 'new_password': 'b'}),
        (account_delete, '/api/account/delete', {'confirm': 'fixture@example.test'}),
        (shared_account_delete, '/api/account/shared-delete', {'confirm': 'fixture@example.test'}),
    )
    for handler, path, body in targets:
        refused = await handler(world.request(path=path, cookie=session, body=body))
        assert refused.status_code == 403
        assert payload(refused)['error']['code'] == FORBIDDEN_IN_KEY_SESSION
        # 같은 계정의 보통 세션은 이 이유로 막히지 않는다.
        ordinary = await handler(world.request(path=path, user=AI, body=body))
        assert payload(ordinary)['error']['code'] != FORBIDDEN_IN_KEY_SESSION
    assert world.db.execute('SELECT COUNT(*) FROM users WHERE id=?', (AI,)).fetchone()[0] == 1


@scenario
async def test_payment_uses_the_one_shared_refusal(world):
    """결제 라우트는 아직 없다. 생기면 이 한 함수를 부른다 — 막는 것은 셋뿐."""
    from app.persona_key_session import (PERSONA_KEY_BLOCKED_ACTIONS,
                                         refuse_in_persona_key_session)
    assert PERSONA_KEY_BLOCKED_ACTIONS == ('password_change', 'account_delete', 'payment')
    _, issued = await _issue(world)
    session, _ = _session_cookie(await _login(world, issued['key']))
    refused = refuse_in_persona_key_session(world.request(path='/api/any', cookie=session))
    assert refused.status_code == 403
    assert payload(refused)['error']['code'] == FORBIDDEN_IN_KEY_SESSION
    assert refuse_in_persona_key_session(world.request(path='/api/any', user=AI)) is None
    assert refuse_in_persona_key_session(world.request(path='/api/any')) is None


# ---- 7. 키 원본은 어디에도 남지 않는다 ---------------------------------------

def test_raw_key_is_never_stored_listed_or_logged(caplog, capsys):
    async def run(world):
        _, issued = await _issue(world)
        key, key_id = issued['key'], issued['persona_key']['id']
        assert (await _login(world, key)).status_code == 200
        assert (await _login(world, key + 'A', ip='192.0.2.50')).status_code == 401
        listing = await _routes().admin_persona_keys_list(
            world.request(path=ADMIN_PATH, method='GET', user=ADMIN))
        assert listing.status_code == 200
        rows = payload(listing)['persona_keys']
        assert [set(row) for row in rows] == [
            {'id', 'account_id', 'account_name', 'created_at', 'last_used_at',
             'revoked', 'revoked_at', 'label', 'key_prefix'}]
        assert rows[0]['id'] == key_id and rows[0]['account_id'] == AI
        assert rows[0]['label'] == 'round runner' and rows[0]['key_prefix'] == key[:8]
        assert rows[0]['created_at'] and rows[0]['last_used_at']
        assert rows[0]['revoked'] is False
        revoked = await _revoke(world, key_id)
        after = payload(await _routes().admin_persona_keys_list(
            world.request(path=ADMIN_PATH, method='GET', user=ADMIN)))['persona_keys']
        assert after[0]['revoked'] is True and after[0]['revoked_at']
        dump = '\n'.join(world.db.iterdump())
        assert hashlib.sha256(key.encode()).hexdigest() in dump     # 해시만 저장
        for text in (listing.body.decode(), revoked.body.decode(), json.dumps(after), dump):
            assert key not in text and key[4:] not in text
        # 발급·끊기는 운영 기록에 남는다(누가·언제·어느 키).
        actions = [row[0] for row in world.db.execute(
            "SELECT action FROM ops_audit_log WHERE target_id=? ORDER BY created_at, id", (key_id,))]
        assert sorted(actions) == ['persona_key_issue', 'persona_key_login', 'persona_key_revoke']
        return key

    world = World()
    try:
        with caplog.at_level(logging.DEBUG):
            key = asyncio.run(run(world))
    finally:
        world.db.close()
    out, err = capsys.readouterr()
    for text in (caplog.text, out, err):
        assert key not in text and key[4:] not in text


# ---- 8. 관리자가 아니면 거절 -------------------------------------------------

@scenario
async def test_admin_addresses_refuse_everyone_but_the_administrator(world):
    routes = _routes()
    _, issued = await _issue(world)
    key_id = issued['persona_key']['id']
    session, _ = _session_cookie(await _login(world, issued['key']))
    calls = (
        (routes.admin_persona_keys_issue, {'path': ADMIN_PATH, 'body': {'account_id': AI}}),
        (routes.admin_persona_keys_list, {'path': ADMIN_PATH, 'method': 'GET'}),
        (routes.admin_persona_keys_revoke,
         {'path': f'{ADMIN_PATH}/{key_id}/revoke', 'key_id': key_id}),
    )
    for handler, kwargs in calls:
        member = await handler(world.request(user=MEMBER, **kwargs))
        assert member.status_code == 403
        assert payload(member)['error']['code'] == 'global_model_admin_forbidden'
        guest = await handler(world.request(**kwargs))
        assert guest.status_code == 401
        assert payload(guest)['error']['code'] == 'authentication_required'
        by_key = await handler(world.request(cookie=session, **kwargs))    # 키 세션도 관리자가 아니다
        assert by_key.status_code == 403
        for response in (member, guest, by_key):
            assert 'pak_' not in response.body.decode()
    assert world.key_rows() == 1
    assert await _guarded_user(world, session) == AI      # 거절된 끊기는 아무것도 끊지 않았다


# ---- 세션 표시 ---------------------------------------------------------------

def test_session_marks_the_key_it_came_from():
    plain = decode_session_claims(SETTINGS, create_session_token(SETTINGS, AI, canonical_session_id=None))
    assert plain is not None and plain.persona_key_id is None
    key_id = 'pkey_' + '1' * 32
    marked = decode_session_claims(
        SETTINGS, create_session_token(
            SETTINGS, AI, canonical_session_id=None, persona_key_id=key_id))
    assert marked is not None and marked.user_id == AI and marked.persona_key_id == key_id
    # 모양이 틀린 표시는 보통 세션으로 낮춰 읽지 않고 쿠키 전체를 버린다.
    assert decode_session_claims(
        SETTINGS, create_session_token(
            SETTINGS, AI, canonical_session_id=None, persona_key_id='anything')) is None


# ---- 9. 상태 응답: 키 세션일 때만 키 식별자 ---------------------------------------

@scenario
async def test_status_names_the_key_only_on_a_key_session(world):
    from app.auth_routes import auth_status
    from app.history_types import UserProfile

    async def get_user(uid):
        row = world.db.execute('SELECT id,email,display_name,picture_url FROM users WHERE id=?',
                               (uid,)).fetchone()
        return UserProfile(id=row[0], email=row[1], display_name=row[2], picture_url=row[3])
    world.history.get_user = get_user

    async def status(token):
        return json.loads((await auth_status(world.request(
            path='/api/auth/status', method='GET', cookie=token))).body)

    _, issued = await _issue(world)
    key, key_id = issued['key'], issued['persona_key']['id']
    token, _ = _session_cookie(await _login(world, key))
    data = await status(token)
    assert data['authenticated'] is True and data['persona_key_id'] == key_id
    # #9482: 화면은 이 불린 하나로 계정 탭을 가린다.
    assert data['persona_key_session'] is True
    text = json.dumps(data)
    assert key not in text and hashlib.sha256(key.encode()).hexdigest() not in text
    ordinary = create_session_token(SETTINGS, AI, canonical_session_id=None)
    data = await status(ordinary)
    assert data['authenticated'] is True and 'persona_key_id' not in data
    assert data['persona_key_session'] is False
    # 키 관련으로 실리는 것은 그 둘뿐이다: 이름·라벨·접두 같은 다른 정보 없음.
    assert {k for k in data if k.startswith('persona')} == {'persona_key_session'}


# ---- 10. #9482 화면이 쓰는 불린과 서버 403 유지 --------------------------------

@scenario
async def test_status_carries_the_boolean_for_both_kinds_of_session(world):
    """#9482: 계정 탭은 이 불린 하나만 보고, 키 이름·라밸·접두는 싣지 않는다."""
    from app.auth_routes import auth_status
    from app.history_types import UserProfile

    async def get_user(uid):
        row = world.db.execute('SELECT id,email,display_name,picture_url FROM users WHERE id=?',
                               (uid,)).fetchone()
        return UserProfile(id=row[0], email=row[1], display_name=row[2], picture_url=row[3])
    world.history.get_user = get_user

    async def status(token):
        return json.loads((await auth_status(world.request(
            path='/api/auth/status', method='GET', cookie=token))).body)

    _, issued = await _issue(world)
    key_session, _ = _session_cookie(await _login(world, issued['key']))
    data = await status(key_session)
    assert data['authenticated'] is True and data['persona_key_session'] is True
    assert set(data['user']) == {'email', 'name', 'picture'}
    assert not {k for k in data if k.startswith('persona')} - {'persona_key_session',
                                                              'persona_key_id'}
    text = json.dumps(data, ensure_ascii=False)
    assert issued['persona_key']['label'] not in text
    assert issued['persona_key']['key_prefix'] not in text

    ordinary = create_session_token(SETTINGS, AI, canonical_session_id=None)
    data = await status(ordinary)
    assert data['authenticated'] is True and data['persona_key_session'] is False
    assert {k for k in data if k.startswith('persona')} == {'persona_key_session'}
    assert data['user'] is not None and 'persona_key_id' not in data


@scenario
async def test_the_three_routes_keep_refusing_a_key_session(world):
    """화면이 감추는 것과 무관하게 서버는 그대로 막는다(안내는 권한이 아니다)."""
    from app.account_deletion import account_delete, shared_account_delete
    from app.auth_routes import password_change
    _, issued = await _issue(world)
    session, _ = _session_cookie(await _login(world, issued['key']))
    targets = (
        (password_change, '/api/auth/password/change',
         {'current_password': 'a', 'new_password': 'b'}),
        (account_delete, '/api/account/delete', {'confirm': 'fixture@example.test'}),
        (shared_account_delete, '/api/account/shared-delete',
         {'confirm': 'fixture@example.test'}),
    )
    for handler, path, body in targets:
        refused = await handler(world.request(path=path, cookie=session, body=body))
        assert refused.status_code == 403
        assert payload(refused)['error']['code'] == FORBIDDEN_IN_KEY_SESSION
        ordinary = await handler(world.request(path=path, user=AI, body=body))
        assert payload(ordinary)['error']['code'] != FORBIDDEN_IN_KEY_SESSION
    assert world.db.execute('SELECT COUNT(*) FROM users WHERE id=?',
                            (AI,)).fetchone()[0] == 1


@scenario
async def test_admin_role_cannot_be_combined_with_persona_key_login(world):
    world.db.execute("UPDATE users SET ai_tester=1 WHERE id=?", (ADMIN,))
    refused, _ = await _issue(world, account=ADMIN)
    assert refused.status_code == 400
    # Even a key issued before the admin grant must stop authenticating.
    _, issued = await _issue(world)
    session, _ = _session_cookie(await _login(world, issued['key']))
    world.db.execute(
        "INSERT INTO platform_admin_roles VALUES (?,'ADMIN',?,'','')", (AI, ADMIN))
    assert (await _login(world, issued['key'])).status_code == 401
    assert await _guarded_user(world, session) is None


@scenario
async def test_metadata_legacy_rows_and_no_list_truncation(world):
    # Legacy hash-only rows cannot be assigned an invented key prefix.
    world.db.executemany(
        "INSERT INTO persona_keys (id,user_id,key_hash,created_by,created_at) VALUES (?,?,?,?,?)",
        [(f"pkey_{i:032x}", AI, f"{i:064x}", ADMIN, "2026-01-01T00:00:00Z")
         for i in range(201)])
    listing = payload(await _routes().admin_persona_keys_list(
        world.request(path=ADMIN_PATH, method='GET', user=ADMIN)))['persona_keys']
    assert len(listing) == 201
    assert all(row['key_prefix'] is None and row['label'] == '' for row in listing)
    refused, _ = await _issue(world, label=123)
    assert refused.status_code == 400
    _, issued = await _issue(world)
    session, _ = _session_cookie(await _login(world, issued['key']))
    world.db.execute("UPDATE users SET ai_tester=0 WHERE id=?", (AI,))
    assert await _guarded_user(world, session) is None


# ---- Production regression: migrated DB + bound canonical/shared session ----

def test_key_login_uses_existing_password_identity_for_canonical_session(monkeypatch):
    """#9438: an issued key must not invent a password subject from usr_<id>."""
    from app import auth_routes

    world = World()  # full migrated schema, including persona_key_metadata
    try:
        username = "fixture@example.test"
        world.db.execute(
            "INSERT INTO password_credentials "
            "(user_id,username,password_hash,failed_attempts,locked_until,created_at,updated_at)"
            " VALUES (?,?,?,0,NULL,?,?)",
            (AI, username, "irrelevant-fixture-hash", "2026-12-05", "2026-12-05"),
        )
        assert world.db.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name='persona_key_metadata'"
        ).fetchone()[0] == 1
        seen = []
        canonical_sid = "canonical-session-persona-test"

        async def canonical_bridge(_authority, evidence, *, now, ensure_personal_tenant=False):
            assert evidence.product_user_id == AI
            assert evidence.provider == "password"
            assert evidence.provider_subject == username
            assert evidence.provider_subject != AI
            seen.append("bridge")
            return SimpleNamespace(auth_session=SimpleNamespace(session_id=canonical_sid))

        async def save_projection(_bridged):
            seen.append("shadow")

        monkeypatch.setattr(auth_routes, "bridge_trusted_product_auth", canonical_bridge)
        original_state = world.state

        def bound_state():
            state = original_state()
            state.control_plane_identity_authority = object()
            state.identity_shadow_store = SimpleNamespace(save_projection=save_projection)
            state.shared_login_flow = object()
            return state

        world.state = bound_state
        _, issued = asyncio.run(_issue(world))
        login = asyncio.run(_login(world, issued["key"]))
        assert login.status_code == 200
        assert seen == ["bridge", "shadow"]
        token, _ = _session_cookie(login)
        claims = decode_session_claims(SETTINGS, token)
        assert claims is not None
        assert claims.canonical_session_id == canonical_sid
        assert claims.persona_key_id == issued["persona_key"]["id"]
        assert claims.user_id == AI
    finally:
        world.db.close()


def test_key_login_uses_original_google_identity_when_no_password_credential(monkeypatch):
    """Google-only key accounts retain the original server-verified subject."""
    from app import auth_routes

    world = World()
    try:
        seen = []

        async def canonical_bridge(_authority, evidence, *, now, ensure_personal_tenant=False):
            assert evidence.product_user_id == AI
            assert evidence.provider == "google"
            assert evidence.provider_subject == AI
            seen.append("bridge")
            return SimpleNamespace(auth_session=SimpleNamespace(session_id="canonical-persona-google"))

        async def save_projection(_bridged):
            seen.append("shadow")

        monkeypatch.setattr(auth_routes, "bridge_trusted_product_auth", canonical_bridge)
        original_state = world.state

        def bound_state():
            state = original_state()
            state.control_plane_identity_authority = object()
            state.identity_shadow_store = SimpleNamespace(save_projection=save_projection)
            state.shared_login_flow = object()
            return state

        world.state = bound_state
        _, issued = asyncio.run(_issue(world))
        login = asyncio.run(_login(world, issued["key"]))
        assert login.status_code == 200
        assert seen == ["bridge", "shadow"]
        token, _ = _session_cookie(login)
        claims = decode_session_claims(SETTINGS, token)
        assert claims is not None and claims.canonical_session_id == "canonical-persona-google"
        assert claims.persona_key_id == issued["persona_key"]["id"]
    finally:
        world.db.close()
