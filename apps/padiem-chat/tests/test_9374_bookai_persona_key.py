"""#9374 AI 고객 키로 북AI 로그인 — 컴2 확인 통로.

지키는 것:
  1. 살아 있는 키 → 그 계정의 북AI 계정 번호(sub_)와 키 식별자. 키 원본은 응답·기록 어디에도 없다;
  2. 틀린·끊긴·모양 틀린 키, 관리자·일반 회원 계정 → 이유를 구분하지 않는 같은 401;
  3. 같은 곳의 반복 실패 → 429 (Chat 키 로그인과 별도로 센다);
  4. 서명·시각·경로·주체·본문이 맞지 않으면 키 저장소를 보기 전에 거절 (기록 서명 돌려 쓰기 포함);
  5. 북AI 계정이 하나로 확정되지 않으면 401 이고 반복 실패에 세지 않으며 원인은 기록에만 남는다;
  6. check 는 끊기·역할 변경을 바로 반영한다;
  7. 로그인은 기록을 남기고(키 원문 없음) 마지막 사용 시각을 갱신한다.
"""
import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import time
from types import SimpleNamespace

import httpx
from starlette.applications import Starlette

from app.auth_abuse import (IDENTIFIER_DAILY_FAILURE_LIMIT, AuthAbuseGate,
                            InMemoryAuthAbuseStore)
from app.bookai_persona_key import (CHECK_PATH, GATE_SUBJECT, LOGIN_PATH,
                                    install_bookai_persona_key_routes)
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.ops_audit_store import OpsAuditStore
from app.persona_key_store import PersonaKeyStore, issue_persona_key
from _support.ops_audit_helpers import AdminAuthority, OTHER, database

SECRET = 'synthetic-' + secrets.token_hex(16)
SETTINGS = Settings(auth_mode='password', public_base_url='https://chat.example.test',
                    session_secret=secrets.token_urlsafe(32))
AI = 'usr_' + 'c' * 32
AI2 = 'usr_' + 'd' * 32
ADMIN = OTHER
SUBJECT = 'sub_bookai_fixture_ai'
SUBJECT2 = 'sub_bookai_fixture_ai2'
IP = '203.0.113.9'


class Authority:
    """북AI 계정 번호 → 그 번호에 연결된 Chat 계정들(신원 권한의 활성 연결)."""

    def __init__(self):
        self.links = {SUBJECT: [AI], SUBJECT2: [AI2]}

    async def list_active_product_links_for_subject(self, *, canonical_subject_id):
        return [{'product_id': 'b62', 'product_user_id': uid}
                for uid in self.links.get(canonical_subject_id, [])]


class World:
    def __init__(self):
        self.db, _ = database(full=True)
        self.adapter = SqliteD1(self.db)
        self.store = PersonaKeyStore(self.adapter)
        self.audit = OpsAuditStore(self.adapter)
        self.authority = Authority()
        self.add_account(AI, provider_subject='shared:' + SUBJECT, ai_customer=True)
        self.app = Starlette()
        self.app.state.account_data_db = self.adapter
        self.app.state.persona_key_store = self.store
        self.app.state.ops_audit_store = self.audit
        self.app.state.auth_abuse_gate = AuthAbuseGate(SETTINGS, InMemoryAuthAbuseStore())
        self.app.state.central_model_admin_authorizer = AdminAuthority()
        self.app.state.control_plane_identity_authority = self.authority
        install_bookai_persona_key_routes(self.app, env={'BOOKAI_COM2_SYNC_SECRET': SECRET})

    def add_account(self, user_id, *, provider_subject, ai_customer=False):
        self.db.execute(
            "INSERT INTO users (id,auth_provider,provider_subject,email,display_name,"
            "picture_url,created_at,updated_at) VALUES (?,'google',?,?,'시험 고객','','','')",
            (user_id, provider_subject, user_id[-6:] + '@example.test'))
        self.db.execute('UPDATE users SET ai_tester=? WHERE id=?', (1 if ai_customer else 0, user_id))

    async def issue(self, account=AI):
        row, key = await issue_persona_key(self.store, self.audit, account_id=account, actor=ADMIN,
                                           label='round runner', admin_authority=AdminAuthority())
        return row, key

    async def call(self, path, payload, *, headers=None, raw=None, **signing):
        body = raw if raw is not None else json.dumps(payload).encode()
        merged = {**sign(path, body, **signing), **(headers or {})}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url='https://chat.example.test') as client:
            return await client.post(path, content=body, headers=merged)

    async def login(self, key, *, ip=IP, **kwargs):
        return await self.call(LOGIN_PATH, {'key': key, 'ip': ip}, **kwargs)

    def audit_rows(self):
        return [dict(r) for r in self.db.execute(
            'SELECT actor_user_id, action, target_type, target_id, detail_json FROM ops_audit_log').fetchall()]


def sign(path, body, *, subject=GATE_SUBJECT, ts=None, secret=SECRET, signed_path=None):
    ts = str(int(time.time())) if ts is None else str(ts)
    canonical = '\n'.join(('POST', signed_path or path, ts, subject, hashlib.sha256(body).hexdigest()))
    return {'x-bookai-subject': subject, 'x-bookai-timestamp': ts, 'content-type': 'application/json',
            'x-bookai-signature': hmac.new(secret.encode(), canonical.encode(), hashlib.sha256).hexdigest()}


INVALID = {'error': {'code': 'persona_key_invalid'}}


def run(coro):
    # 끝나는 조건: 한 장면이 60초 안에 끝나지 않으면 시험이 실패한다(걸려 있는 채로 두지 않는다).
    return asyncio.run(asyncio.wait_for(coro, 60))


def test_live_key_returns_the_bookai_account_and_leaves_no_key_text(caplog):
    async def scenario():
        world = World()
        row, key = await world.issue()
        with caplog.at_level(logging.DEBUG):
            response = await world.login(key)
        assert response.status_code == 200
        assert response.json() == {'ok': True, 'subject': SUBJECT, 'key_id': row['id'],
                                   'display_name': '시험 고객'}
        assert key not in response.text and key not in str(dict(response.headers))
        assert response.headers['cache-control'].startswith('private, no-store')
        logins = [r for r in world.audit_rows() if r['action'] == 'persona_key_login']
        assert logins == [{'actor_user_id': AI, 'action': 'persona_key_login', 'target_type': 'persona_key',
                           'target_id': row['id'], 'detail_json': '{"product":"bookai"}'}]
        dump = json.dumps(world.audit_rows()) + caplog.text + json.dumps(
            [dict(r) for r in world.db.execute('SELECT * FROM persona_keys').fetchall()])
        assert key not in dump, 'the raw key is stored nowhere'
        used = world.db.execute('SELECT last_used_at FROM persona_keys WHERE id=?', (row['id'],)).fetchone()[0]
        assert used, 'last_used_at is touched'
    run(scenario())


def test_every_refusal_is_the_same_401_and_never_names_the_reason():
    async def scenario():
        world = World()
        row, key = await world.issue()
        other_key = 'pak_' + secrets.token_urlsafe(32)
        await world.store.revoke(row['id'])
        results = []
        for candidate in (other_key, key, 'pak_short', 'nope', '', 7, None):
            results.append(await world.login(candidate, ip='198.51.100.%d' % (len(results) + 1)))
        assert [r.status_code for r in results] == [401] * 7
        assert all(r.json() == INVALID for r in results)
    run(scenario())


def test_an_account_that_stops_being_an_ai_customer_or_becomes_an_admin_is_refused():
    async def scenario():
        world = World()
        _row, key = await world.issue()
        world.db.execute('UPDATE users SET ai_tester=0 WHERE id=?', (AI,))
        assert (await world.login(key)).json() == INVALID
        world.db.execute('UPDATE users SET ai_tester=1 WHERE id=?', (AI,))
        assert (await world.login(key)).status_code == 200
        world.db.execute("INSERT INTO platform_admin_roles VALUES (?,'ADMIN',?,'','')", (AI, ADMIN))
        assert (await world.login(key, ip='198.51.100.50')).json() == INVALID
    run(scenario())


def test_admin_authority_decision_also_blocks_a_key_login():
    async def scenario():
        world = World()
        _row, key = await world.issue()
        world.app.state.central_model_admin_authorizer = SimpleNamespace(
            is_global_model_admin=lambda *, user_id: _true())
        assert (await world.login(key)).json() == INVALID
    run(scenario())


async def _true():
    return True


def test_repeated_failures_from_one_origin_get_429_and_count_separately_from_chat():
    async def scenario():
        world = World()
        _row, key = await world.issue()
        bad = 'pak_' + secrets.token_urlsafe(32)
        statuses = [(await world.login(bad)).status_code for _ in range(IDENTIFIER_DAILY_FAILURE_LIMIT + 2)]
        assert statuses[:IDENTIFIER_DAILY_FAILURE_LIMIT] == [401] * IDENTIFIER_DAILY_FAILURE_LIMIT
        assert statuses[IDENTIFIER_DAILY_FAILURE_LIMIT:] == [429, 429]
        assert (await world.login(bad)).json() == {'error': {'code': 'persona_key_rate_limited'}}
        # 다른 곳의 로그인은 영향이 없다.
        assert (await world.login(key, ip='198.51.100.77')).status_code == 200
        # Chat 쪽 키 로그인 계량기와 식별자가 다르다.
        gate = world.app.state.auth_abuse_gate
        chat_window = await gate.record_failure_window(identifier='persona-key:' + IP, raw_ip=IP)
        assert chat_window.identifier_failures == 1
    run(scenario())


def test_signature_time_path_subject_and_body_are_all_checked_before_the_key_store():
    async def scenario():
        world = World()
        row, key = await world.issue()
        original = world.store.find_live_by_key
        looked_up = []

        async def spy(candidate):
            looked_up.append(candidate)
            return await original(candidate)
        world.store.find_live_by_key = spy
        payload = {'key': key, 'ip': IP}
        body = json.dumps(payload).encode()
        cases = {
            'wrong secret': dict(secret='x' * 32),
            'stale': dict(ts=int(time.time()) - 3600),
            'records signature replayed': dict(signed_path='/api/bookai/records'),
            'other path': dict(signed_path=CHECK_PATH),
            'user subject': dict(subject=SUBJECT),
        }
        for name, kwargs in cases.items():
            response = await world.call(LOGIN_PATH, payload, **kwargs)
            assert response.status_code == 401, name
        tampered = sign(LOGIN_PATH, body)
        response = await world.call(LOGIN_PATH, None, raw=json.dumps({'key': key, 'ip': '198.51.100.1'}).encode(),
                                    headers=tampered)
        assert response.status_code == 401
        missing = await world.call(LOGIN_PATH, payload, headers={'x-bookai-signature': ''})
        assert missing.status_code == 401
        wrong_type = await world.call(LOGIN_PATH, payload, headers={'content-type': 'text/plain'})
        assert wrong_type.status_code == 415
        assert looked_up == [], 'a request that fails the signature never reaches the key store'
        assert (await world.login(key)).status_code == 200 and looked_up == [key]
        # 같은 서명으로 check 경로를 부를 수 없다(경로가 서명에 들어 있다).
        crossed = await world.call(CHECK_PATH, {'key_id': row['id']}, signed_path=LOGIN_PATH)
        assert crossed.status_code == 401
    run(scenario())


def test_body_shape_and_size_are_bounded():
    async def scenario():
        world = World()
        _row, key = await world.issue()
        for payload in ({'key': key}, {'key': key, 'ip': IP, 'extra': 1}, ['x'], 'x'):
            assert (await world.call(LOGIN_PATH, payload)).status_code == 400
        assert (await world.call(LOGIN_PATH, None, raw=b'not json')).status_code == 400
        assert (await world.call(LOGIN_PATH, None, raw=b'x' * 4096)).status_code == 413
        # 주소가 이상하면 'unavailable' 한곳으로 묶어 센다(입력을 신뢰해 키를 만들지 않는다).
        assert (await world.call(LOGIN_PATH, {'key': key, 'ip': '\x00' * 5})).status_code == 200
    run(scenario())


def test_missing_secret_or_store_is_a_503_not_a_pass():
    async def scenario():
        world = World()
        _row, key = await world.issue()
        world.app.state.bookai_persona_key_service._secret = ''
        assert (await world.login(key)).status_code == 503
        world.app.state.bookai_persona_key_service._secret = SECRET
        world.app.state.persona_key_store = None
        assert (await world.login(key)).status_code == 503

        class Broken:
            async def find_live_by_key(self, _key):
                raise RuntimeError('db down')
        world.app.state.persona_key_store = Broken()
        assert (await world.login(key)).status_code == 503
    run(scenario())


def test_a_live_key_without_exactly_one_bookai_account_is_refused_quietly():
    async def scenario():
        world = World()
        row, key = await world.issue()
        # 연결이 없다: 신원 권한이 이 번호에 Chat 계정을 연결해 두지 않았다.
        world.authority.links[SUBJECT] = []
        for _ in range(IDENTIFIER_DAILY_FAILURE_LIMIT + 3):
            assert (await world.login(key)).json() == INVALID, 'same body, never a 429'
        refused = [r for r in world.audit_rows() if r['action'] == 'persona_key_login_refused']
        assert refused and json.loads(refused[0]['detail_json']) == {
            'product': 'bookai', 'reason': 'no_bookai_account'}
        assert not [r for r in world.audit_rows() if r['action'] == 'persona_key_login']
        # 다른 Chat 계정이 같은 번호에 묶여 있으면(모호) 그대로 거절한다.
        world.authority.links[SUBJECT] = [AI, AI2]
        assert (await world.login(key)).json() == INVALID
        # 표시가 둘이면(모호) 거절한다: provider_subject 와 연결 캐시가 서로 다른 번호를 가리킨다.
        world.authority.links[SUBJECT] = [AI]
        world.db.execute("INSERT INTO auth_account_link_cache (owner_id, product_user_id, valid_until) "
                         "VALUES (?,?,?)", (SUBJECT2, AI, time.time() + 600))
        assert (await world.login(key)).json() == INVALID
        world.db.execute('DELETE FROM auth_account_link_cache')
        assert (await world.login(key)).status_code == 200
    run(scenario())


def test_the_account_number_may_come_from_the_link_cache_or_the_identity_shadow():
    async def scenario():
        world = World()
        world.add_account(AI2, provider_subject=AI2, ai_customer=True)  # 'shared:' 표시 없음
        row, key = await world.issue(AI2)
        assert (await world.login(key)).json() == INVALID  # 어디에도 번호가 없다
        world.db.execute("INSERT INTO auth_account_link_cache (owner_id, product_user_id, valid_until) "
                         "VALUES (?,?,?)", (SUBJECT2, AI2, time.time() + 600))
        response = await world.login(key)
        assert response.status_code == 200 and response.json()['subject'] == SUBJECT2
        # 신원 그림자(과거 공통 로그인 세션의 기록)도 같은 번호를 가리킬 때 한 개로 센다.
        world.db.execute('DELETE FROM auth_account_link_cache')
        world.db.execute("INSERT INTO control_plane_identity_shadow VALUES (?,?,?,1,'expired','','')",
                         (AI2, SUBJECT2, 'sess_fixture'))
        shadow = await world.login(key)
        assert shadow.status_code == 200 and shadow.json()['subject'] == SUBJECT2
    run(scenario())


def test_authority_outage_is_a_503_and_not_a_login():
    async def scenario():
        world = World()
        _row, key = await world.issue()

        class Down:
            async def list_active_product_links_for_subject(self, **_kwargs):
                raise RuntimeError('authority down')
        world.app.state.control_plane_identity_authority = Down()
        assert (await world.login(key)).status_code == 503
    run(scenario())


def test_check_follows_revocation_and_role_changes_immediately():
    async def scenario():
        world = World()
        row, key = await world.issue()
        live = await world.call(CHECK_PATH, {'key_id': row['id']})
        assert live.status_code == 200 and live.json() == {'live': True}
        unknown = await world.call(CHECK_PATH, {'key_id': 'pkey_' + '0' * 32})
        assert unknown.json() == {'live': False}
        for bad in ({'key_id': 'nope'}, {'key_id': row['id'], 'extra': 1}, {}):
            assert (await world.call(CHECK_PATH, bad)).status_code == 400
        world.db.execute('UPDATE users SET ai_tester=0 WHERE id=?', (AI,))
        assert (await world.call(CHECK_PATH, {'key_id': row['id']})).json() == {'live': False}
        world.db.execute('UPDATE users SET ai_tester=1 WHERE id=?', (AI,))
        assert (await world.call(CHECK_PATH, {'key_id': row['id']})).json() == {'live': True}
        world.app.state.central_model_admin_authorizer = SimpleNamespace(
            is_global_model_admin=lambda *, user_id: _true())
        assert (await world.call(CHECK_PATH, {'key_id': row['id']})).json() == {'live': False}
        world.app.state.central_model_admin_authorizer = AdminAuthority()
        await world.store.revoke(row['id'])
        assert (await world.call(CHECK_PATH, {'key_id': row['id']})).json() == {'live': False}
        assert (await world.login(key)).json() == INVALID
    run(scenario())


def test_the_same_key_serves_chat_and_bookai_without_a_second_store():
    async def scenario():
        world = World()
        row, key = await world.issue()
        tables = {r[0] for r in world.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert not any('bookai_persona' in name for name in tables), 'no new key table'
        # Chat 쪽 로그인이 쓰는 같은 저장소 조회가 이 키를 그대로 찾는다.
        assert (await world.store.find_live_by_key(key))['id'] == row['id']
        assert (await world.login(key)).json()['key_id'] == row['id']
    run(scenario())
