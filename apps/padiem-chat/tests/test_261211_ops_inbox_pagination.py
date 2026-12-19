"""받은함 페이지네이션 — 운영센터 받은함이 페이지 단위로만 읽는다.

기존 호출(파라미터 없음)은 그대로 두고, limit·offset를 더하면 그 구간만
돌려주며, 두 경우 모두 필터에 맞는 전체 건수(total)를 함께 돌려준다.
커서와 offset를 함께 주면 잘못된 요청이다.
"""
import asyncio
import hashlib
import json
import secrets
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.feedback_routes import admin_feedback
from app.site_feedback_routes import admin_site_feedback
from app.site_feedback_store import D1SiteFeedbackStore
from _support.feedback_store import OWNER, OTHER, database
from _support.feedback_route_fixtures import payload as chat_payload
from _support.feedback_route_fixtures import request as chat_request

BASE = 'https://chat.example.test'
_SITE_SECRET = secrets.token_urlsafe(32)
SITE_SETTINGS = Settings(auth_mode='password', public_base_url=BASE,
                         session_secret=_SITE_SECRET)


class _SiteAdminAuthority:
    async def is_global_model_admin(self, *, user_id):
        return user_id == OTHER


def _site_request(store, *, query='', user=OTHER):
    state = SimpleNamespace(settings=SITE_SETTINGS, history_store=object(),
                            site_feedback_store=store,
                            central_model_admin_authorizer=_SiteAdminAuthority())
    headers = [(b'content-type', b'application/json'),
               (b'origin', b'https://councillor-prototype-v2.pages.dev'),
               (b'cf-connecting-ip', b'203.0.113.9'), (b'user-agent', b'fixture')]
    token = create_session_token(SITE_SETTINGS, user,
                                 canonical_session_id='session_test_a')
    headers.append((b'cookie', (SESSION_COOKIE + '=' + token).encode()))

    async def receive():
        return {'type': 'http.request', 'body': b'{}', 'more_body': False}

    return Request({'type': 'http', 'method': 'GET', 'path': '/api/admin/site-feedback',
                    'query_string': query.encode(), 'headers': headers,
                    'app': SimpleNamespace(state=state), 'path_params': {},
                    'client': ('203.0.113.9', 12345)}, receive)


def _payload(response):
    return json.loads(response.body)


async def _seed_chat(store, db):
    ids = []
    for i in range(7):
        record = await store.submit(OWNER, f'page-fixture-{i}', daily_limit=100)
        ids.append(record.id)
    for i, fid in enumerate(ids):
        db.execute("UPDATE product_feedback SET created_at=?, updated_at=? WHERE id=?",
                   (f'2026-12-0{i + 1}T00:00:00.000Z', f'2026-12-0{i + 1}T00:00:00.000Z', fid))
    db.execute("UPDATE product_feedback SET status='fixed' WHERE id IN (?, ?)",
               (ids[0], ids[1]))
    return list(reversed(ids))  # newest first


def test_chat_inbox_limit_offset_and_total():
    async def scenario():
        db, store = database()
        try:
            newest = await _seed_chat(store, db)
            # 파라미터 없음: 기존처럼 전부를 돌려주되 total을 더한다.
            whole = chat_payload(await admin_feedback(chat_request(store, user=OTHER)))
            assert [item['id'] for item in whole['feedback']] == newest
            assert whole['total'] == 7 and whole['next_cursor'] is None
            first = chat_payload(await admin_feedback(
                chat_request(store, user=OTHER, query='limit=3&offset=0')))
            assert [item['id'] for item in first['feedback']] == newest[:3]
            assert first['total'] == 7 and first['next_cursor'] is None
            second = chat_payload(await admin_feedback(
                chat_request(store, user=OTHER, query='limit=3&offset=3')))
            assert [item['id'] for item in second['feedback']] == newest[3:6]
            assert second['total'] == 7
            tail = chat_payload(await admin_feedback(
                chat_request(store, user=OTHER, query='limit=3&offset=6')))
            assert [item['id'] for item in tail['feedback']] == newest[6:]
            past = chat_payload(await admin_feedback(
                chat_request(store, user=OTHER, query='limit=3&offset=7')))
            assert past['feedback'] == [] and past['total'] == 7
            fixed = chat_payload(await admin_feedback(
                chat_request(store, user=OTHER, query='status=fixed&limit=2&offset=0')))
            assert fixed['total'] == 2
            assert {item['status'] for item in fixed['feedback']} == {'fixed'}
            # 커서 방식은 그대로다: 세 번째 다음부터 온다.
            cursor = chat_payload(await admin_feedback(
                chat_request(store, user=OTHER, query=f'cursor={newest[2]}')))
            assert [item['id'] for item in cursor['feedback']] == newest[3:]
            assert cursor['total'] == 7
        finally:
            db.close()
    asyncio.run(scenario())


def test_chat_inbox_rejects_bad_pagination():
    async def scenario():
        db, store = database()
        try:
            newest = await _seed_chat(store, db)
            for query in ('limit=0', 'limit=101', 'limit=abc', 'limit=3.5',
                          'offset=-1', 'offset=abc',
                          f'limit=3&offset=1&cursor={newest[0]}'):
                response = await admin_feedback(
                    chat_request(store, user=OTHER, query=query))
                assert response.status_code == 400, query
                assert chat_payload(response)['error']['code'] == 'feedback_invalid_request'
        finally:
            db.close()
    asyncio.run(scenario())


async def _seed_site(store):
    ids = []
    plan = [('lovetree', 0), ('lovetree', 1), ('council', 2),
            ('lovetree', 3), ('council', 4), ('lovetree', 5)]
    for site, day in plan:
        rate_hash = hashlib.sha256(f'page-site-{day}'.encode()).hexdigest()
        record = await store.submit(
            site, f'site-page-{day}', rate_hash=rate_hash, daily_limit=100,
            site_daily_limit=100, now=f'2026-12-0{day + 1}T00:00:00+00:00')
        ids.append(record.id)
    await store.set_status(ids[5], 'fixed')
    return list(reversed(ids))


def test_site_inbox_limit_offset_and_total():
    async def scenario():
        db, _ = database(full=True)
        try:
            store = D1SiteFeedbackStore(SqliteD1(db))
            newest = await _seed_site(store)
            whole = _payload(await admin_site_feedback(_site_request(store)))
            assert [item['id'] for item in whole['feedback']] == newest
            assert whole['total'] == 6 and whole['next_cursor'] is None
            page = _payload(await admin_site_feedback(
                _site_request(store, query='site=lovetree&limit=2&offset=2')))
            assert page['total'] == 4
            assert all(item['site'] == 'lovetree' for item in page['feedback'])
            assert len(page['feedback']) == 2
            first = _payload(await admin_site_feedback(
                _site_request(store, query='limit=4&offset=0')))
            rest = _payload(await admin_site_feedback(
                _site_request(store, query='limit=4&offset=4')))
            assert [i['id'] for i in first['feedback']] == newest[:4]
            assert [i['id'] for i in rest['feedback']] == newest[4:]
            fixed = _payload(await admin_site_feedback(
                _site_request(store, query='status=fixed&limit=10&offset=0')))
            assert fixed['total'] == 1 and fixed['feedback'][0]['id'] == newest[0]
            cursor = _payload(await admin_site_feedback(
                _site_request(store, query=f'cursor={newest[1]}')))
            assert [i['id'] for i in cursor['feedback']] == newest[2:]
        finally:
            db.close()
    asyncio.run(scenario())


def test_site_inbox_rejects_bad_pagination():
    async def scenario():
        db, _ = database(full=True)
        try:
            store = D1SiteFeedbackStore(SqliteD1(db))
            newest = await _seed_site(store)
            for query in ('limit=0', 'limit=101', 'limit=abc', 'offset=-1',
                          'offset=abc', f'limit=3&cursor={newest[0]}', 'bogus=1'):
                response = await admin_site_feedback(_site_request(store, query=query))
                assert response.status_code == 400, query
                assert _payload(response)['error']['code'] == 'feedback_invalid_request'
        finally:
            db.close()
    asyncio.run(scenario())
