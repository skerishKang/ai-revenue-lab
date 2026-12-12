"""#9554: council slug on the public feedback window.

Council submits for real (its origin is registered). cgi/narabid are not
registered here: their slugs are refused and no ops chips exist for them,
because each site uses its own ops center.
"""
import asyncio
import json
import secrets
from types import SimpleNamespace

from starlette.requests import Request

from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.site_feedback_routes import SITE_ORIGINS, admin_site_feedback, site_feedback
from app.site_feedback_store import SITE_KEYS, D1SiteFeedbackStore
from _support.feedback_store import database

BASE = 'https://chat.example.test'
_SECRET = secrets.token_urlsafe(32)
SETTINGS = Settings(auth_mode='password', public_base_url=BASE, session_secret=_SECRET)
ADMIN = 'usr_' + 'b' * 32
COUNCIL_ORIGIN = 'https://chat.padiem.net'
NOW_MS = 1_700_000_000_000


class AdminAuthority:
    async def is_global_model_admin(self, *, user_id):
        return user_id == ADMIN


def request(store, *, method='POST', user=None, body=None, path='/api/site-feedback',
            query='', origin=COUNCIL_ORIGIN, ip='203.0.113.9'):
    state = SimpleNamespace(settings=SETTINGS, history_store=object(),
                            site_feedback_store=store,
                            central_model_admin_authorizer=AdminAuthority())
    headers = [(b'content-type', b'application/json'), (b'origin', origin.encode()),
               (b'cf-connecting-ip', ip.encode()), (b'user-agent', b'fixture')]
    if user:
        token = create_session_token(SETTINGS, user, canonical_session_id="session_test_a")
        headers.append((b'cookie', (SESSION_COOKIE + '=' + token).encode()))
    data = json.dumps(body or {}, ensure_ascii=True).encode()

    async def receive():
        return {'type': 'http.request', 'body': data, 'more_body': False}

    return Request({'type': 'http', 'method': method, 'path': path,
                    'query_string': query.encode(), 'headers': headers,
                    'app': SimpleNamespace(state=state), 'path_params': {},
                    'client': (ip, 12345)}, receive)


def payload(response):
    return json.loads(response.body)


def council_body(**changes):
    body = {'site': 'council', 'body': '의원 도구 의견입니다',
            'screen': {'url': COUNCIL_ORIGIN + '/apps/council/', 'width': 390, 'height': 844},
            'rendered_at': NOW_MS - 2000, 'honeypot': ''}
    body.update(changes)
    return body


def test_new_slugs_are_registered_and_council_origin_is_open():
    assert 'council' in SITE_KEYS
    assert SITE_ORIGINS['council'] == (COUNCIL_ORIGIN,)
    # cgi/narabid는 받지 않는다: slug가 허용 목록에 없고 origin도 없다.
    assert 'cgi' not in SITE_KEYS and 'narabid' not in SITE_KEYS
    assert 'cgi' not in SITE_ORIGINS and 'narabid' not in SITE_ORIGINS


def test_council_public_submit_and_ops_chips(monkeypatch):
    async def scenario():
        db, _ = database(full=True)
        try:
            store = D1SiteFeedbackStore(SqliteD1(db))
            monkeypatch.setattr('app.site_feedback_routes._now_ms', lambda: NOW_MS)
            monkeypatch.setattr('app.site_feedback_routes._now_iso',
                                lambda: '2026-12-11T00:00:00Z')
            created = await site_feedback(request(store, body=council_body()))
            assert created.status_code == 201
            item = payload(created)['feedback']
            assert item['site'] == 'council' and item['status'] == 'new'
            assert created.headers['access-control-allow-origin'] == COUNCIL_ORIGIN

            admin = payload(await admin_site_feedback(
                request(store, method='GET', user=ADMIN)))
            assert 'council' in admin['sites']
            assert 'cgi' not in admin['sites'] and 'narabid' not in admin['sites']
            only_council = payload(await admin_site_feedback(
                request(store, method='GET', user=ADMIN, query='site=council')))
            assert [row['id'] for row in only_council['feedback']] == [item['id']]
            only_bookai = payload(await admin_site_feedback(
                request(store, method='GET', user=ADMIN, query='site=bookai')))
            assert only_bookai['feedback'] == []
        finally:
            db.close()

    asyncio.run(scenario())


def test_unknown_slug_and_unregistered_origin_are_refused(monkeypatch):
    async def scenario():
        db, _ = database(full=True)
        try:
            store = D1SiteFeedbackStore(SqliteD1(db))
            monkeypatch.setattr('app.site_feedback_routes._now_ms', lambda: NOW_MS)
            monkeypatch.setattr('app.site_feedback_routes._now_iso',
                                lambda: '2026-12-11T00:00:00Z')
            unknown = await site_feedback(request(store, body=council_body(site='nope')))
            assert unknown.status_code == 400
            # 등록 해제된 slug는 어떤 origin에서 와도 거절된다.
            cgi = await site_feedback(request(
                store, body=council_body(site='cgi'),
                origin='https://cgi.example.invalid'))
            assert cgi.status_code == 400
            narabid = await site_feedback(request(
                store, body=council_body(site='narabid'),
                origin='https://narabid.example.invalid'))
            assert narabid.status_code == 400
            honeypot = await site_feedback(request(store, body=council_body(honeypot='spam')))
            assert honeypot.status_code == 400
            too_fast = await site_feedback(request(
                store, body=council_body(rendered_at=NOW_MS - 100)))
            assert too_fast.status_code == 400
        finally:
            db.close()

    asyncio.run(scenario())


def test_council_rate_limit_is_unchanged(monkeypatch):
    async def scenario():
        db, _ = database(full=True)
        try:
            store = D1SiteFeedbackStore(SqliteD1(db))
            monkeypatch.setattr('app.site_feedback_routes._now_ms', lambda: NOW_MS)
            monkeypatch.setattr('app.site_feedback_routes._now_iso',
                                lambda: '2026-12-11T00:00:00Z')
            for _ in range(5):
                created = await site_feedback(request(store, body=council_body()))
                assert created.status_code == 201
            limited = await site_feedback(request(store, body=council_body()))
            assert limited.status_code == 429 and 'retry-after' in limited.headers
        finally:
            db.close()

    asyncio.run(scenario())
