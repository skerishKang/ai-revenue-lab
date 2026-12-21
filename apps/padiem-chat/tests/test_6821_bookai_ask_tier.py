"""#6821 BookAI AI ask — PADIEM grade route, Chat daily limit, signed ingress.

All accounts, keys, IPs and model/provider labels here are synthetic fixtures.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import time
from datetime import datetime, timezone

import httpx
import pytest
from starlette.applications import Starlette

from app.bookai_ask import (
    GUEST_SUBJECT,
    PATH,
    TIER_LABELS,
    install_bookai_ask_routes,
)
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.ops_audit_store import OpsAuditStore
from app.persona_key_store import PersonaKeyStore, issue_persona_key
from app.usage_exemption import make_usage_exempt_check
from app.usage_gate import D1UsageCounterStore, UsageGate
from _support.ops_audit_helpers import database

SECRET = 'synthetic-' + secrets.token_hex(16)
QUOTA_SALT = 'synthetic-quota-salt-not-a-real-secret-0123456789'
NOW = datetime(2026, 12, 21, 3, 0, tzinfo=timezone.utc)
CP = {'boundary_disposition': 'permitted', 'context_filtered_count': 0, 'context_allowed_count': 1,
      'context_candidate_count': 1, 'filter_reason_codes': [], 'policy_version': 'v1'}
FAKE_MODEL = 'fixture-route-alpha'
FAKE_PROVIDER = 'fixture-provider-alpha'
FAKE_ADMIN_MODEL = 'fixture-route-admin'


def _uid(tag: str) -> str:
    return 'usr_' + (tag * 32)[:32]


FREE = _uid('1')
PLUS = _uid('2')
PRO = _uid('3')
MAX = _uid('4')
ADMIN = _uid('5')
AI = _uid('6')
AI2 = _uid('7')


def _subject(tag: str) -> str:
    return 'sub_bookai_ask_' + tag


class Authority:
    def __init__(self):
        self.links: dict[str, list[str]] = {}

    async def list_active_product_links_for_subject(self, *, canonical_subject_id):
        return [{'product_id': 'b62', 'product_user_id': uid}
                for uid in self.links.get(canonical_subject_id, [])]


class MemberStore:
    def __init__(self, tiers):
        self.tiers = tiers

    async def runtime_access(self, user_id):
        tier = self.tiers.get(user_id)
        if tier is None:
            return None
        return {'status': 'approved', 'tier': tier}

    async def is_google_admin(self, user_id):
        return False


class AdminAuthority:
    async def is_global_model_admin(self, *, user_id):
        return user_id == ADMIN


class FakeEngine:
    def __init__(self):
        self.calls: list[dict] = []
        self.error: Exception | None = None

    async def execute(self, payload):
        self.calls.append(json.loads(json.dumps(payload)))
        if self.error is not None:
            raise self.error
        tier = payload['agent']['model_policy'].get('product_tier')
        model = FAKE_ADMIN_MODEL if tier == 'admin' else FAKE_MODEL
        return {
            'ok': True,
            'answer': '범위 안의 답변입니다.',
            'context_permission': CP,
            'route': {'selected_model': model, 'selected_provider': FAKE_PROVIDER},
            'metadata': {'model': model, 'provider': FAKE_PROVIDER,
                         'usage': {'input_tokens': 3, 'output_tokens': 5, 'total_tokens': 8}},
        }

    async def stream_run(self, payload):
        self.calls.append(json.loads(json.dumps(payload)))

        async def events():
            yield {'delta_content': '범위 안의 ', 'done': False}
            yield {'done': True, 'answer': '범위 안의 답변입니다.', 'context_permission': CP,
                   'metadata': {'model': FAKE_MODEL, 'provider': FAKE_PROVIDER,
                                'usage': {'output_tokens': 5}},
                   'route': {'selected_model': FAKE_MODEL}, 'finish_reason': 'stop'}
        return type('Stream', (), {'events': events()})()


class World:
    def __init__(self, *, limits=None):
        self.db, _ = database(full=True)
        self.adapter = SqliteD1(self.db)
        self.store = PersonaKeyStore(self.adapter)
        self.authority = Authority()
        self.engine = FakeEngine()
        self.app = Starlette()
        self.app.state.account_data_db = self.adapter
        self.app.state.persona_key_store = self.store
        self.app.state.ops_audit_store = OpsAuditStore(self.adapter)
        self.app.state.control_plane_identity_authority = self.authority
        self.member_store = MemberStore({FREE: 'free', PLUS: 'plus', PRO: 'pro', MAX: 'max'})
        self.app.state.b66_member_admin_store = self.member_store
        self.app.state.central_model_admin_authorizer = AdminAuthority()
        self.settings = Settings.from_values(
            runtime_mode='b14', b14_base_url='https://b14.example.test',
            quota_salt=QUOTA_SALT)
        self.app.state.settings = self.settings
        self.gate = UsageGate(
            self.settings, D1UsageCounterStore(self.adapter), clock=lambda: NOW,
            exempt_check=make_usage_exempt_check(
                self.adapter, None, member_store=self.member_store))
        self.app.state.usage_gate = self.gate
        self.add_account(FREE, _subject('free'), ai_customer=False)
        self.add_account(PLUS, _subject('plus'), ai_customer=False)
        self.add_account(PRO, _subject('pro'), ai_customer=False)
        self.add_account(MAX, _subject('max'), ai_customer=False)
        self.add_account(ADMIN, _subject('admin'), ai_customer=False)
        self.add_account(AI, _subject('ai'), ai_customer=True)
        self.add_account(AI2, _subject('ai2'), ai_customer=True)
        install_bookai_ask_routes(
            self.app, env={'BOOKAI_COM2_SYNC_SECRET': SECRET},
            clock=lambda: NOW.timestamp(), engine=self.engine, daily_limits=limits)

    def add_account(self, user_id, subject, *, ai_customer=False):
        self.db.execute(
            "INSERT INTO users (id,auth_provider,provider_subject,email,display_name,"
            "picture_url,created_at,updated_at) VALUES (?,'google',?,?,?,'','','')",
            (user_id, 'shared:' + subject, user_id[-6:] + '@example.test', '시험 계정'))
        self.db.execute('UPDATE users SET ai_tester=? WHERE id=?', (1 if ai_customer else 0, user_id))
        self.authority.links[subject] = [user_id]
        return user_id

    async def call(self, payload=None, *, subject=_subject('free'), headers=None, raw=None,
                   ts=None, secret=SECRET, signed_path=None, ip=None):
        body = raw if raw is not None else json.dumps(payload or self.payload()).encode()
        ts = str(int(NOW.timestamp())) if ts is None else str(ts)
        canonical = '\n'.join(('POST', signed_path or PATH, ts, subject, hashlib.sha256(body).hexdigest()))
        merged = {'x-bookai-subject': subject, 'x-bookai-timestamp': ts, 'content-type': 'application/json',
                  'accept': 'application/json',
                  'x-bookai-signature': hmac.new(secret.encode(), canonical.encode(), hashlib.sha256).hexdigest()}
        if ip is not None:
            merged['client-ip'] = ip
        merged.update(headers or {})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url='https://chat.example.test') as client:
            return await client.post(PATH, content=body, headers=merged)

    @staticmethod
    def ask_request(**overrides):
        request = {
            'app_id': 'b61',
            'agent': {
                'id': 'storymemory-reader', 'title': 'Reader', 'description': 'Fixture',
                'system_instruction': '범위 안에서만 답하세요.', 'task_type': 'korean',
                'optimize_for': 'korean', 'max_tokens': 4096, 'required_capabilities': [],
            },
            'messages': [{'role': 'user', 'content': '질문입니다.'}],
            'trace_id': 'trace-fixture-6821',
            'context_permission_required': True,
            'context_permission': {'envelope': {'app_id': 'b61', 'request_id': 'trace-fixture-6821',
                                                'candidates': []},
                                   'boundary': {'policy_version': 'fixture-v1', 'required': True,
                                                'allowed_refs': []}},
        }
        request.update(overrides)
        return request

    def payload(self, *, persona_key_id=None, client_ip=None, **request_overrides):
        return {'request': self.ask_request(**request_overrides),
                'persona_key_id': persona_key_id, 'client_ip': client_ip}

    def rows(self, sql, *params):
        return [dict(row) for row in self.db.execute(sql, params).fetchall()]


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


def test_every_grade_routes_through_its_b14_registry_tier_and_returns_no_model(monkeypatch, caplog):
    async def scenario():
        world = World(limits={'free': 5, 'plus': 5, 'pro': 5, 'max': 5, 'admin': 5})
        accounts = [(_subject('free'), FREE), (_subject('plus'), PLUS), (_subject('pro'), PRO),
                    (_subject('max'), MAX), (_subject('admin'), ADMIN)]
        with caplog.at_level(logging.DEBUG):
            for subject, _uid_value in accounts:
                response = await world.call(subject=subject)
                assert response.status_code == 200, response.text
                expected_tier = subject.rsplit('_', 1)[-1]
                sent = world.engine.calls[-1]
                assert sent['agent']['model_policy'] == {'product_tier': expected_tier}
                body = response.json()
                assert body['answer'] == '범위 안의 답변입니다.'
                assert body['metadata']['usage'] == {'input_tokens': 3, 'output_tokens': 5, 'total_tokens': 8}
                assert 'route' not in body
                for forbidden in (FAKE_MODEL, FAKE_ADMIN_MODEL, FAKE_PROVIDER):
                    assert forbidden not in response.text
            assert FAKE_MODEL not in caplog.text and FAKE_PROVIDER not in caplog.text
            assert len(world.engine.calls) == 5
            assert world.rows('SELECT feature, count FROM feature_usage_daily WHERE feature=?', 'bookai_ask') == [
                {'feature': 'bookai_ask', 'count': 5}]
    run(scenario())


def test_default_bookai_ask_limits_follow_chat_daily_grade_table():
    from app.bookai_ask import BOOKAI_ASK_DAILY_LIMITS
    from app.config import _CONVERSION_DAILY_DEFAULTS
    for grade in ('free', 'plus', 'pro', 'max'):
        assert BOOKAI_ASK_DAILY_LIMITS[grade] == _CONVERSION_DAILY_DEFAULTS[grade]
    assert BOOKAI_ASK_DAILY_LIMITS['admin'] is None
    assert 'guest' not in BOOKAI_ASK_DAILY_LIMITS


def test_free_member_hits_the_daily_limit_and_gets_the_chat_tier_label():
    async def scenario():
        world = World(limits={'free': 1, 'plus': 5, 'pro': 5, 'max': 5, 'admin': 5})
        first = await world.call()
        assert first.status_code == 200
        second = await world.call()
        assert second.status_code == 429
        assert second.json() == {
            'ok': False,
            'error': {'code': 'bookai_ask_limit_reached',
                      'message': '오늘 AI 질문을 다 썼어요', 'retryable': False},
            'tier': 'free', 'tier_label': TIER_LABELS['free'],
        }
        assert len(world.engine.calls) == 1
        assert world.rows('SELECT count FROM feature_usage_daily WHERE feature=?', 'bookai_ask') == [{'count': 1}]
        buckets = world.rows("SELECT subject_key, bucket_type, request_count FROM live_usage_buckets")
        assert len(buckets) == 1 and buckets[0]['bucket_type'] == 'bookai_ask_day'
        assert buckets[0]['request_count'] == 1 and buckets[0]['subject_key'] == FREE
    run(scenario())


def test_ai_customer_key_session_is_unlimited_but_revocation_is_checked_each_request():
    async def scenario():
        world = World(limits={'free': 1, 'plus': 1, 'pro': 1, 'max': 1, 'admin': 1})
        row, raw_key = await issue_persona_key(
            world.store, world.app.state.ops_audit_store, account_id=AI,
            actor=ADMIN, label='fixture', admin_authority=AdminAuthority())
        assert raw_key not in json.dumps(world.rows('SELECT * FROM persona_keys'))
        payload = world.payload(persona_key_id=row['id'])
        first = await world.call(payload, subject=_subject('ai'))
        second = await world.call(payload, subject=_subject('ai'))
        assert first.status_code == 200 and second.status_code == 200
        assert len(world.engine.calls) == 2
        counts = world.rows("SELECT subject_key, request_count FROM live_usage_buckets WHERE bucket_type='bookai_ask_day'")
        assert counts == [{'subject_key': AI, 'request_count': 2}]

        await world.store.revoke(row['id'])
        revoked = await world.call(payload, subject=_subject('ai'))
        assert revoked.status_code == 401
        assert revoked.json() == {'ok': False, 'error': {'code': 'persona_key_invalid', 'retryable': False}}
        assert len(world.engine.calls) == 2, 'a revoked key never reaches the engine'

        missing = await world.call(world.payload(persona_key_id='pkey_' + '0' * 32), subject=_subject('ai'))
        assert missing.status_code == 401
        assert missing.json()['error']['code'] == 'persona_key_invalid'
    run(scenario())


def test_unlimited_grades_ai_customer_beta_and_admin_pass_beyond_the_table(monkeypatch):
    async def scenario():
        world = World(limits={'free': 1, 'plus': 1, 'pro': 1, 'max': 1, 'admin': 1})
        # AI customer through normal login: ai_tester=1 resolves exempt.
        for _ in range(2):
            response = await world.call(subject=_subject('ai'))
            assert response.status_code == 200
        # Beta test-period approved paid member: Chat's existing exemption resolver.
        for _ in range(2):
            response = await world.call(subject=_subject('plus'))
            assert response.status_code == 200
        # Verified administrator: admin grade and unlimited.
        for _ in range(2):
            response = await world.call(subject=_subject('admin'))
            assert response.status_code == 200
        assert len(world.engine.calls) == 6
        tiers = [call['agent']['model_policy']['product_tier'] for call in world.engine.calls]
        assert tiers == ['free', 'free', 'plus', 'plus', 'admin', 'admin']
        # The free member still stops at the configured cap.
        denied = await world.call(subject=_subject('free'))
        assert denied.status_code == 200
        denied = await world.call(subject=_subject('free'))
        assert denied.status_code == 429
    run(scenario())


def test_member_without_a_chat_account_is_free_and_guest_is_counted_by_hashed_ip():
    async def scenario():
        world = World(limits={'free': 1, 'plus': 5, 'pro': 5, 'max': 5, 'admin': 5})
        # A BookAI-only member subject with no product link is Free.
        orphan = _subject('orphan')
        first = await world.call(subject=orphan)
        assert first.status_code == 200
        sent = world.engine.calls[-1]
        assert sent['agent']['model_policy'] == {'product_tier': 'free'}
        denied = await world.call(subject=orphan)
        assert denied.status_code == 429 and denied.json()['tier_label'] == 'Padiem Free'

        # Guest is Free, keyed by a hashed IP and never stores the raw address.
        ip = '198.51.100.23'
        g1 = await world.call(world.payload(client_ip=ip), subject=GUEST_SUBJECT)
        assert g1.status_code == 200
        buckets = world.rows("SELECT subject_key FROM live_usage_buckets WHERE bucket_type='bookai_ask_day'")
        keys = [row['subject_key'] for row in buckets]
        assert all(key.startswith('anon_') for key in keys)
        assert all(ip not in key for key in keys)
        g2 = await world.call(world.payload(client_ip=ip), subject=GUEST_SUBJECT)
        assert g2.status_code == 429 and g2.json()['error']['code'] == 'bookai_ask_limit_reached'
    run(scenario())


@pytest.mark.parametrize(('change', 'expected'), [
    ('secret', 401),
    ('path', 401),
    ('timestamp', 401),
    ('shape', 401),
])
def test_bad_signature_or_replayed_path_is_401_before_any_identity_or_engine(change, expected):
    async def scenario():
        world = World()
        kwargs = {}
        payload = world.payload()
        if change == 'secret':
            kwargs['secret'] = 'wrong-' + secrets.token_hex(16)
        elif change == 'path':
            kwargs['signed_path'] = '/api/bookai/records'
        elif change == 'timestamp':
            kwargs['ts'] = int(NOW.timestamp()) - 1000
        elif change == 'shape':
            kwargs['raw'] = b'not-json'
            kwargs['headers'] = {'x-bookai-signature': 'not-a-signature'}
        response = await world.call(payload, **kwargs)
        assert response.status_code == expected, response.text
        assert response.json()['ok'] is False
        assert world.engine.calls == []
    run(scenario())


def test_body_cannot_supply_a_grade_or_a_model():
    async def scenario():
        world = World()
        forged = world.payload()
        forged['request']['agent']['model_policy'] = {'model': FAKE_MODEL}
        response = await world.call(forged)
        assert response.status_code == 400
        forged = world.payload()
        forged['tier'] = 'admin'
        response = await world.call(forged)
        assert response.status_code == 400
        response = await world.call(world.payload(app_id='other'))
        assert response.status_code == 400
        assert world.engine.calls == []
    run(scenario())


def test_guest_cannot_supply_a_persona_key_id():
    async def scenario():
        world = World()
        response = await world.call(world.payload(persona_key_id='pkey_' + 'a' * 32), subject=GUEST_SUBJECT)
        assert response.status_code == 400
        assert world.engine.calls == []
    run(scenario())


def test_streaming_frames_carry_no_model_or_provider_and_use_the_same_tier_policy():
    async def scenario():
        world = World(limits={'free': 5, 'plus': 5, 'pro': 5, 'max': 5, 'admin': 5})
        response = await world.call(headers={'accept': 'application/x-ndjson'})
        assert response.status_code == 200
        assert response.headers['content-type'].startswith('application/x-ndjson')
        assert world.engine.calls[-1]['agent']['model_policy'] == {'product_tier': 'free'}
        frames = [json.loads(line) for line in response.text.splitlines() if line.strip()]
        assert [frame['type'] for frame in frames] == ['delta', 'done']
        assert frames[0]['text'] == '범위 안의 '
        assert frames[1]['answer'] == '범위 안의 답변입니다.'
        assert frames[1]['context_permission'] == CP
        assert frames[1]['metadata'] == {'usage': {'output_tokens': 5}}
        text = response.text
        assert FAKE_MODEL not in text and FAKE_PROVIDER not in text
    run(scenario())


def test_engine_failure_is_bounded_and_never_logs_or_returns_model(monkeypatch, caplog):
    async def scenario():
        from padiem_ai_engine_client import PadiemAiEngineClientError
        world = World()
        world.engine.error = PadiemAiEngineClientError('upstream_timeout', 'fixture failure', retryable=True)
        with caplog.at_level(logging.DEBUG):
            response = await world.call()
        assert response.status_code == 502
        body = response.json()
        assert body == {'ok': False, 'error': {'code': 'upstream_timeout', 'retryable': True}}
        assert FAKE_MODEL not in response.text and FAKE_PROVIDER not in caplog.text
    run(scenario())
