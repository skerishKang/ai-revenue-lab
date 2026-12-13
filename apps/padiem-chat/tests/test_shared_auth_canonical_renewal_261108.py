"""#7161 — the shared login session must carry its canonical sessions.

2026-11-08 13:00 운영 실측: Claw 실행·MCP pc_shell이 전부
canonical_auth_session_not_found. 원인은 정본(B62·B54 canonical) 세션을
만드는 경로가 레거시 로그인뿐(auth_routes.py:538·:805·:924)이고, 프론트
컷오버 이후 실제 로그인인 공용 플로우(/auth/shared/*)는 쿠키만 발급하며
(auth.user_id는 역방향 링크 조회만), /auth/shared/refresh도 재교환+쿠키
재발급이라는 것. 마지막 레거시 로그인 때 만들어진 정본 세션이 만료된 13시부터
조회가 전부 not_found이고, 재로그인(공용 플로우 경유)도 세션을 만들지 않아
소비처가 계속 실패했다.

이 계약은 어댑터의 경계 갱신을 고정한다:
- 검증된 요청(토큰·역방향 링크 모두 통과)에서 정본 세션이 없으면 서버 값
  (verifier claim 주체, 서버 시계, 배포 수명)으로 다시 확립한다.
- not_found 이외의 실패는 소비처의 fail-closed를 그대로 둔다.
- 기본 배선(수명 미지정)에서는 아무 RPC도 추가되지 않는다 — 기존 배포와
  동일.
- 실패·성공 저널은 고정 코드만 담는다.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import unittest
from datetime import datetime, timedelta, timezone

from types import SimpleNamespace

from app.chat_pc_drive import ChatPCDriveError, _pc_owner_journal
from app.control_plane_identity import IdentityBridgeError
from app.shared_auth_adapter import SharedChatAuth
from padiem_control_plane import (
    AuthSessionSnapshot, AuthSessionState, CanonicalSubjectRef, SubjectType,
)

LIFETIME = 3600
NOT_FOUND = "canonical_auth_session_not_found"


class Verifier:
    def __init__(self, amr=('pwd',)):
        self._amr = amr

    def verify(self, token):
        if token != 'valid':
            raise ValueError('bad signature')
        claims = {'accountId': 'sub_synthetic', 'expiresAt': 1100}
        if self._amr is not None:
            claims['amr'] = (list(self._amr) if isinstance(self._amr, (list, tuple))
                             else self._amr)
        return claims


class RenewalAuthority:
    """The bridge surface the renewal touches, with per-product answers.

    The B54 link and session state mirrors the real authority: a B54
    session can only be established for an ACTIVE B54 link row held here,
    and the expected-subject link creation below follows the same
    conflict rules (same pair returns the row, a different pair refuses).
    """

    def __init__(self, *, resolve_codes=(), fail_establish_with=None,
                 link_missing=False, product_user_id='existing-chat-user',
                 membership_tenant_ids=('tenant_synthetic',),
                 b54_links=(), provider_mismatch=False):
        # product -> code; a product absent from the dict resolves ok.
        self.resolve_codes = dict(resolve_codes)
        self.fail_establish_with = fail_establish_with
        self.link_missing = link_missing
        self.product_user_id = product_user_id
        self.membership_tenant_ids = tuple(membership_tenant_ids)
        self.b54_links = [dict(row) for row in b54_links]
        self.provider_mismatch = provider_mismatch
        self.resolve_calls = []
        self.establish_calls = []
        self.membership_calls = []
        self.ensure_calls = []
        self.link_create_calls = []
        self.sessions = {}
        self._session_seq = 0

    async def resolve_product_user_for_subject(self, *, product_id, canonical_subject_id):
        assert product_id == 'b62'
        if self.link_missing:
            raise IdentityBridgeError(
                404, 'identity_authority_link_missing', 'unavailable')
        return self.product_user_id

    async def resolve_current_auth_session(self, *, product_id, product_user_id):
        self.resolve_calls.append(product_id)
        code = self.resolve_codes.get(product_id)
        if code is not None:
            raise IdentityBridgeError(401, code, 'unavailable')
        if product_id in self.sessions:
            return self.sessions[product_id]
        return object()

    def _active_b54_link(self, product_user_id, subject_id):
        return any(
            row['product_user_id'] == product_user_id
            and row['canonical_subject_id'] == subject_id
            and row['state'] == 'active'
            for row in self.b54_links)

    async def establish_auth_session(self, *, product_id, subject,
                                     authenticated_at, not_after):
        self.establish_calls.append((product_id, subject.subject_id, not_after))
        if self.fail_establish_with is not None:
            raise IdentityBridgeError(503, self.fail_establish_with, 'unavailable')
        if product_id == 'b54-padiem-claw' and not self._active_b54_link(
                self.product_user_id, subject.subject_id):
            raise IdentityBridgeError(
                404, 'identity_authority_link_missing', 'unavailable')
        self._session_seq += 1
        tenant_id = (self.membership_tenant_ids[0]
                     if len(self.membership_tenant_ids) == 1 else None)
        snapshot = AuthSessionSnapshot(
            session_id=f'sess-synthetic-{self._session_seq}',
            product_id=product_id, subject=subject,
            issued_at=authenticated_at, expires_at=not_after,
            state=AuthSessionState.ACTIVE, revision=1, tenant_id=tenant_id)
        self.sessions[product_id] = snapshot
        return snapshot

    async def resolve_active_memberships(self, *, canonical_subject_id):
        self.membership_calls.append(canonical_subject_id)
        return tuple(self.membership_tenant_ids)

    async def ensure_personal_tenant_membership(self, *, canonical_subject_id,
                                                role=None):
        self.ensure_calls.append((canonical_subject_id, role))
        if len(self.membership_tenant_ids) > 1:
            raise IdentityBridgeError(
                409, 'canonical_tenant_membership_ambiguous', 'unavailable')
        if not self.membership_tenant_ids:
            self.membership_tenant_ids = ('tenant_synthetic',)
        tenant_id = self.membership_tenant_ids[0]
        return (tenant_id, SimpleNamespace(
            tenant_id=tenant_id, canonical_subject_id=canonical_subject_id,
            state='active', role='owner'))

    async def resolve_or_create_product_link_for_subject(
            self, *, product_id, source_product_id, product_user_id,
            canonical_subject_id, auth_provider):
        self.link_create_calls.append(
            (product_id, source_product_id, product_user_id,
             canonical_subject_id, auth_provider))
        assert product_id == 'b54-padiem-claw' and source_product_id == 'b62'
        for row in self.b54_links:
            if (row['product_user_id'] == product_user_id
                    and row['canonical_subject_id'] == canonical_subject_id):
                if row['state'] != 'active':
                    raise IdentityBridgeError(
                        409, 'canonical_product_identity_link_not_active',
                        'unavailable')
                return SimpleNamespace(
                    product_id=product_id, product_user_id=product_user_id,
                    canonical_subject_id=canonical_subject_id, state='active')
        for row in self.b54_links:
            if (row['product_user_id'] == product_user_id
                    or row['canonical_subject_id'] == canonical_subject_id):
                raise IdentityBridgeError(
                    403, 'identity_rebind_forbidden', 'unavailable')
        if self.provider_mismatch:
            raise IdentityBridgeError(
                403, 'identity_provider_mismatch', 'unavailable')
        self.b54_links.append({
            'product_user_id': product_user_id,
            'canonical_subject_id': canonical_subject_id, 'state': 'active'})
        return SimpleNamespace(
            product_id=product_id, product_user_id=product_user_id,
            canonical_subject_id=canonical_subject_id, state='active')


def _auth(authority, **kwargs):
    return SharedChatAuth(verifier=kwargs.pop('verifier', Verifier()),
                          authority=authority,
                          legacy=lambda _: None, clock=lambda: 1000,
                          canonical_session_lifetime_seconds=kwargs.pop(
                              'canonical_session_lifetime_seconds', LIFETIME),
                          **kwargs)


def test_the_missing_canonical_sessions_are_re_established_behind_a_verified_request():
    authority = RenewalAuthority(resolve_codes={'b62': NOT_FOUND, 'b54-padiem-claw': NOT_FOUND})
    user = asyncio.run(_auth(authority).user_id(None, 'valid'))
    assert user == 'existing-chat-user'
    assert [(p, s) for p, s, _ in authority.establish_calls] == [
        ('b62', 'sub_synthetic'), ('b54-padiem-claw', 'sub_synthetic')]
    # The window is server-derived: started at the server clock, sized by the
    # deployment lifetime — the token's own expiry never widens it.
    started = datetime.fromtimestamp(1000, tz=timezone.utc)
    for _, _, not_after in authority.establish_calls:
        assert not_after == started + timedelta(seconds=LIFETIME)


def test_a_live_canonical_session_is_never_established_again():
    authority = RenewalAuthority()
    asyncio.run(_auth(authority).user_id(None, 'valid'))
    assert authority.establish_calls == []
    assert authority.resolve_calls == ['b62', 'b54-padiem-claw']


def test_an_expired_session_renews_again_on_the_next_request():
    authority = RenewalAuthority()
    auth = _auth(authority)
    asyncio.run(auth.user_id(None, 'valid'))
    # The canonical session expires (the 13:00 incident): the same verified
    # subject now resolves not_found, and the next request renews it.
    authority.resolve_codes = {'b62': NOT_FOUND, 'b54-padiem-claw': NOT_FOUND}
    asyncio.run(auth.user_id(None, 'valid'))
    assert [p for p, _, _ in authority.establish_calls] == ['b62', 'b54-padiem-claw']


def test_a_failed_renewal_never_turns_a_verified_request_into_a_failure():
    authority = RenewalAuthority(
        resolve_codes={'b62': NOT_FOUND, 'b54-padiem-claw': NOT_FOUND},
        fail_establish_with='identity_authority_link_missing')
    user = asyncio.run(_auth(authority).user_id(None, 'valid'))
    assert user == 'existing-chat-user'
    # The renewal was attempted, not skipped.
    assert len(authority.establish_calls) == 2


def test_the_renewal_is_opt_in_and_the_default_wiring_stays_unchanged():
    authority = RenewalAuthority()
    auth = SharedChatAuth(verifier=Verifier(), authority=authority,
                          legacy=lambda _: None, clock=lambda: 1000)
    user = asyncio.run(auth.user_id(None, 'valid'))
    assert user == 'existing-chat-user'
    assert authority.resolve_calls == [] and authority.establish_calls == []


def test_a_non_positive_lifetime_is_a_configuration_error():
    for bad in (0, -1, True):
        try:
            SharedChatAuth(verifier=Verifier(), authority=RenewalAuthority(),
                           legacy=lambda _: None, clock=lambda: 1000,
                           canonical_session_lifetime_seconds=bad)
        except ValueError:
            continue
        raise AssertionError('a non-positive lifetime must not compose')


def test_the_renewal_journal_carries_closed_codes_only():
    authority = RenewalAuthority(
        resolve_codes={'b62': NOT_FOUND, 'b54-padiem-claw': NOT_FOUND},
        fail_establish_with='identity_authority_link_missing')
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        asyncio.run(_auth(authority).user_id(None, 'valid'))
    printed = buffer.getvalue()
    assert 'canonical_session_renewal product=b62 outcome=' in printed
    assert 'canonical_session_renewal product=b54-padiem-claw outcome=' in printed
    # No identity value travels: not the subject, not the product user.
    assert 'sub_synthetic' not in printed
    assert 'usr_' not in printed and 'existing-chat-user' not in printed


class _OwnerRequest:
    def __init__(self, authority):
        self.app = type('App', (), {'state': type('State', (), {
            'control_plane_identity_authority': authority})()})()


def test_the_pc_owner_journal_names_the_failing_stage_and_closed_code():
    authority = RenewalAuthority(resolve_codes={'b62': NOT_FOUND})
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        try:
            asyncio.run(_journaled_owner(authority))
        except ChatPCDriveError:
            pass
    printed = buffer.getvalue()
    assert 'pc_owner_identity stage=resolve_b62 outcome=canonical_auth_session_not_found' in printed


async def _journaled_owner(authority):
    from app.chat_pc_drive import _resolve_chat_owner
    await _resolve_chat_owner(_OwnerRequest(authority), 'usr_owner')


def test_the_pc_owner_journal_never_echoes_unsafe_labels():
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        _pc_owner_journal('resolve_b62', 'not a safe label 42')
        _pc_owner_journal('bad stage with spaces', NOT_FOUND)
    assert 'pc_owner_identity stage=resolve_b62 outcome=other' in buffer.getvalue()
    assert 'pc_owner_identity stage=other outcome=canonical_auth_session_not_found' in buffer.getvalue()


# ---------------------------------------------------------------------------
# CI 회귀(2026-11-08): test_shared_account_link_cache_261101 10건.
# get_or_load는 product_user_id "문자열"을 돌려주는데 갱신 배선이 튜플로
# 언팩해 ValueError → shared_auth_failed로 번졌다. 실제 캐시와 최소 authority
# 로 같은 모양을 고정한다.

import asyncio  # noqa: E402
from pathlib import Path  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from app.auth_validation_cache import SqliteAuthValidationCache  # noqa: E402
from app.d1_sqlite import SqliteD1, connect  # noqa: E402
from app.shared_auth_adapter import SharedAuthUnavailable  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
CACHE_CLOCK = [1_800_000_000.0]


class MinimalAuthority:
    """The CI shape: the link lookup only — no canonical-session surface."""

    def __init__(self):
        self.calls = 0

    async def resolve_product_user_for_subject(self, *, product_id, canonical_subject_id):
        assert product_id == 'b62'
        self.calls += 1
        return 'usr_cache-user'


class CacheVerifier:
    async def verify(self, token):
        if token != 'valid':
            raise ValueError('bad signature')
        return {'accountId': 'sub_cacheuser', 'sessionId': 'sid-1',
                'expiresAt': int(CACHE_CLOCK[0] + 900)}


def _cache_request(cache):
    from starlette.requests import Request as StarletteRequest
    return StarletteRequest({'type': 'http', 'method': 'GET', 'path': '/x',
                             'query_string': b'', 'headers': [],
                             'app': SimpleNamespace(state=SimpleNamespace(
                                 auth_validation_cache=cache))})


def _sqlite_cache(tmp_path):
    connection = connect(str(tmp_path / 'auth.sqlite3'))
    migrations = REPO / 'migrations'
    for name in ('087_auth_validation_cache.sql', '088_shared_account_link_cache.sql'):
        connection.executescript((migrations / name).read_text())
    return SqliteAuthValidationCache(SqliteD1(connection), ttl_seconds=30,
                                     link_ttl_seconds=600, clock=lambda: CACHE_CLOCK[0])


def test_the_cached_session_branch_keeps_its_original_contract_with_renewal_on(tmp_path):
    cache = _sqlite_cache(tmp_path)
    authority = MinimalAuthority()
    auth = SharedChatAuth(verifier=CacheVerifier(), authority=authority,
                          legacy=lambda _: None, clock=lambda: CACHE_CLOCK[0],
                          canonical_session_lifetime_seconds=LIFETIME)
    request = _cache_request(cache)
    user = asyncio.run(auth.user_id(request, 'valid'))
    # The branch answers the authority's own product user id, as before.
    assert user == 'usr_cache-user'
    assert asyncio.run(auth.user_id(request, 'valid')) == 'usr_cache-user'


def test_the_renewal_containment_holds_for_any_authority_exception(tmp_path):
    cache = _sqlite_cache(tmp_path)

    class BrokenAuthority(MinimalAuthority):
        async def resolve_current_auth_session(self, **_kwargs):
            raise RuntimeError('authority exploded without a code attribute')

        async def establish_auth_session(self, **_kwargs):
            raise RuntimeError('establish exploded without a code attribute')

    auth = SharedChatAuth(verifier=CacheVerifier(), authority=BrokenAuthority(),
                          legacy=lambda _: None, clock=lambda: CACHE_CLOCK[0],
                          canonical_session_lifetime_seconds=LIFETIME)
    user = asyncio.run(auth.user_id(_cache_request(cache), 'valid'))
    assert user == 'usr_cache-user'


def test_the_renewal_containment_holds_even_when_its_own_window_overflows(tmp_path):
    cache = _sqlite_cache(tmp_path)
    # A lifetime no timedelta can represent blows up inside the renewal's own
    # scaffolding — the verified request still answers exactly as before.
    auth = SharedChatAuth(verifier=CacheVerifier(), authority=MinimalAuthority(),
                          legacy=lambda _: None, clock=lambda: CACHE_CLOCK[0],
                          canonical_session_lifetime_seconds=10 ** 18)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        user = asyncio.run(auth.user_id(_cache_request(cache), 'valid'))
    assert user == 'usr_cache-user'
    assert 'canonical_session_renewal product=none outcome=OverflowError' in buffer.getvalue()


# ---------------------------------------------------------------------------
# Worker assembly: the production Worker caller must hand the adapter the
# same renewal lifetime the operational host hands it
# (settings.session_max_age_seconds). Before this wiring the Worker-built
# adapter always ran with no lifetime, so its renewal never fired there.

def _worker_env():
    import json

    from app.shared_auth_compare_flow import _b64

    return {
        'PADIEM_CHAT_SHARED_LOGIN_ENABLED': 'true',
        'PADIEM_CHAT_SHARED_AUTH_CLIENT_PRIVATE_JWK': json.dumps(
            {'kty': 'EC', 'crv': 'P-256', 'x': 'x', 'y': 'y', 'd': 'd'}),
        'PADIEM_CHAT_SHARED_AUTH_COMPARE_STATE_KEY': _b64(b'x' * 32),
        'PADIEM_CHAT_SHARED_AUTH_CLIENT_KID': 'synthetic-kid',
    }


async def _worker_auth(authority):
    # Assemble exactly as worker.py does, then swap only the verifier and
    # clock seams for the synthetic ones: the lifetime under test was fixed
    # at assembly time, before the swap.
    from app.shared_login_flow import create_worker_shared_login_flow

    flow = await create_worker_shared_login_flow(
        _worker_env(), authority,
        canonical_session_lifetime_seconds=LIFETIME)
    assert flow is not None
    flow.auth._verifier = Verifier()
    flow.auth._clock = lambda: 1000
    return flow.auth


def test_the_worker_assembly_passes_the_renewal_lifetime_to_the_adapter():
    async def scenario():
        auth = await _worker_auth(RenewalAuthority())
        assert auth._canonical_lifetime == LIFETIME
        worker_source = (REPO / 'worker.py').read_text(encoding='utf-8')
        assert ('canonical_session_lifetime_seconds='
                'settings.session_max_age_seconds') in worker_source

    asyncio.run(asyncio.wait_for(scenario(), timeout=30))


def test_the_worker_assembly_renews_expired_sessions_on_the_next_request():
    async def scenario():
        authority = RenewalAuthority()
        auth = await _worker_auth(authority)
        user = await auth.user_id(None, 'valid')
        assert user == 'existing-chat-user'
        # A live session costs two renewal lookups per verified request
        # (one per product) and no establishment.
        assert authority.resolve_calls == ['b62', 'b54-padiem-claw']
        assert authority.establish_calls == []
        # The canonical sessions expire: the next verified request renews
        # both, with the server-clock window the assembly was given.
        authority.resolve_codes = {
            'b62': NOT_FOUND, 'b54-padiem-claw': NOT_FOUND}
        user = await auth.user_id(None, 'valid')
        assert user == 'existing-chat-user'
        assert authority.resolve_calls == [
            'b62', 'b54-padiem-claw', 'b62', 'b54-padiem-claw']
        assert [p for p, _, _ in authority.establish_calls] == [
            'b62', 'b54-padiem-claw']
        started = datetime.fromtimestamp(1000, tz=timezone.utc)
        for _, _, not_after in authority.establish_calls:
            assert not_after == started + timedelta(seconds=LIFETIME)

    asyncio.run(asyncio.wait_for(scenario(), timeout=30))


def test_the_worker_renewal_failure_never_fails_the_verified_request():
    async def scenario():
        authority = RenewalAuthority(
            resolve_codes={'b62': NOT_FOUND, 'b54-padiem-claw': NOT_FOUND},
            fail_establish_with='identity_authority_link_missing')
        auth = await _worker_auth(authority)
        user = await auth.user_id(None, 'valid')
        assert user == 'existing-chat-user'
        # The renewal was attempted for both products, not skipped, and
        # its failure stayed behind the verified request.
        assert authority.resolve_calls == ['b62', 'b54-padiem-claw']
        assert len(authority.establish_calls) == 2

    asyncio.run(asyncio.wait_for(scenario(), timeout=30))


def test_the_worker_assembly_skips_renewal_without_a_canonical_link():
    async def scenario():
        authority = RenewalAuthority(link_missing=True)
        auth = await _worker_auth(authority)
        try:
            await auth.user_id(None, 'valid')
        except SharedAuthUnavailable:
            pass
        else:
            raise AssertionError('a missing canonical link must not verify')
        # No link, no renewal: the adapter never creates one and never
        # reaches the canonical-session lookups.
        assert authority.resolve_calls == []
        assert authority.establish_calls == []

    asyncio.run(asyncio.wait_for(scenario(), timeout=30))


# ---------------------------------------------------------------------------
# #9820: a shared-login-only user has the B62 product link but no B54 link.
# The renewal must create that B54 link only from the verified token's
# account claim and its single reviewed amr value, after the tenant check,
# and only for the pair the B62 reverse lookup already proved.

def test_b54_link_conflicts_never_create_or_establish():
    async def scenario():
        for existing in (
                {'product_user_id': 'existing-chat-user',
                 'canonical_subject_id': 'sub_other_synthetic', 'state': 'active'},
                {'product_user_id': 'usr_other_synthetic',
                 'canonical_subject_id': 'sub_synthetic', 'state': 'active'}):
            authority = RenewalAuthority(
                resolve_codes={'b54-padiem-claw': NOT_FOUND},
                b54_links=[existing])
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                user = await _auth(authority).user_id(None, 'valid')
            assert user == 'existing-chat-user'
            assert len(authority.link_create_calls) == 1
            assert authority.b54_links == [existing]
            assert 'b54-padiem-claw' not in authority.sessions
            assert 'outcome=identity_rebind_forbidden' in buffer.getvalue()

    asyncio.run(asyncio.wait_for(scenario(), timeout=30))


def test_b54_link_creation_requires_exactly_one_reviewed_amr():
    async def scenario():
        for amr in (None, [], ['pwd', 'google'], ['unknown'], 'pwd'):
            authority = RenewalAuthority(
                resolve_codes={'b54-padiem-claw': NOT_FOUND})
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                user = await _auth(
                    authority, verifier=Verifier(amr)).user_id(None, 'valid')
            assert user == 'existing-chat-user'
            assert authority.link_create_calls == []
            assert authority.b54_links == []
            assert 'b54-padiem-claw' not in authority.sessions
            assert 'outcome=auth_provider_missing' in buffer.getvalue()

    asyncio.run(asyncio.wait_for(scenario(), timeout=30))


def test_b54_creation_stops_on_multiple_memberships_before_link_and_session():
    async def scenario():
        authority = RenewalAuthority(
            resolve_codes={'b54-padiem-claw': NOT_FOUND},
            membership_tenant_ids=('tenant_one_synthetic',
                                   'tenant_two_synthetic'))
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            user = await _auth(authority).user_id(None, 'valid')
        assert user == 'existing-chat-user'
        assert len(authority.membership_calls) == 1
        assert authority.ensure_calls == []
        assert authority.link_create_calls == []
        assert authority.b54_links == []
        assert 'b54-padiem-claw' not in authority.sessions
        assert 'outcome=canonical_tenant_membership_ambiguous' in buffer.getvalue()

    asyncio.run(asyncio.wait_for(scenario(), timeout=30))


def test_existing_b54_link_keeps_the_same_subject_and_only_establishes():
    async def scenario():
        authority = RenewalAuthority(
            resolve_codes={'b54-padiem-claw': NOT_FOUND},
            b54_links=[{'product_user_id': 'existing-chat-user',
                        'canonical_subject_id': 'sub_synthetic',
                        'state': 'active'}])
        user = await _auth(authority).user_id(None, 'valid')
        assert user == 'existing-chat-user'
        assert len(authority.b54_links) == 1
        assert [p for p, _, _ in authority.establish_calls] == ['b54-padiem-claw']
        session = authority.sessions['b54-padiem-claw']
        assert session.subject.subject_id == 'sub_synthetic'
        assert session.tenant_id == 'tenant_synthetic'

    asyncio.run(asyncio.wait_for(scenario(), timeout=30))


def test_reissued_b54_session_keeps_the_same_link_pair():
    async def scenario():
        authority = RenewalAuthority(
            resolve_codes={'b54-padiem-claw': NOT_FOUND})
        auth = _auth(authority)
        await auth.user_id(None, 'valid')
        assert len(authority.b54_links) == 1
        authority.resolve_codes = {'b54-padiem-claw': NOT_FOUND}
        await auth.user_id(None, 'valid')
        assert authority.b54_links == [{
            'product_user_id': 'existing-chat-user',
            'canonical_subject_id': 'sub_synthetic', 'state': 'active'}]
        assert [p for p, _, _ in authority.establish_calls] == [
            'b54-padiem-claw', 'b54-padiem-claw']
        assert authority.sessions['b54-padiem-claw'].tenant_id == 'tenant_synthetic'

    asyncio.run(asyncio.wait_for(scenario(), timeout=30))


def test_a_shared_only_new_user_passes_the_claw_preflight():
    async def scenario():
        authority = RenewalAuthority(
            resolve_codes={'b54-padiem-claw': NOT_FOUND},
            product_user_id='usr_syntheticuser', membership_tenant_ids=())
        auth = await _worker_auth(authority)
        user = await auth.user_id(None, 'valid')
        assert user == 'usr_syntheticuser'
        authority.resolve_codes = {}
        from padiem_control_plane.b54_identity_bridge import (
            resolve_current_b54_canonical_session,
        )
        from app.claw_general_preflight import _claw_general_authority_context

        now = datetime.fromtimestamp(1000, tz=timezone.utc)
        try:
            bridged = await resolve_current_b54_canonical_session(
                authority, 'usr_syntheticuser', now=now)
        except Exception:
            bridged = None
        error, context = await _claw_general_authority_context(
            'conv_synthetic', True, bridged, ({}, {}))
        assert error is None
        assert context['subject_id'] == 'sub_synthetic'
        assert context['authorized_workspace_id'] == 'tenant_synthetic'
        assert authority.b54_links == [{
            'product_user_id': 'usr_syntheticuser',
            'canonical_subject_id': 'sub_synthetic', 'state': 'active'}]
        assert authority.link_create_calls == [(
            'b54-padiem-claw', 'b62', 'usr_syntheticuser', 'sub_synthetic',
            'password')]
        # One more verified request with the session alive adds only the
        # two per-product session lookups: no membership, link or
        # establishment calls.
        counts = (len(authority.membership_calls), len(authority.ensure_calls),
                  len(authority.link_create_calls),
                  len(authority.establish_calls), len(authority.resolve_calls))
        await auth.user_id(None, 'valid')
        assert authority.resolve_calls[-2:] == ['b62', 'b54-padiem-claw']
        assert (len(authority.membership_calls), len(authority.ensure_calls),
                len(authority.link_create_calls),
                len(authority.establish_calls)) == counts[:4]

    asyncio.run(asyncio.wait_for(scenario(), timeout=30))


LINK_NOT_FOUND = "canonical_product_identity_link_not_found"


def test_a_shared_only_new_user_without_b54_link_row_creates_it_and_passes_preflight():
    # Production store contract (identity_authority_durable.py
    # resolve_current_auth_session_for_product_user): when the product link
    # row itself is absent the answer is
    # canonical_product_identity_link_not_found; canonical_auth_session_not_found
    # means the link is ACTIVE but its session is gone. A shared-login-only
    # user has no B54 link row at all, so the #9820 creation path must proceed
    # from the link-not-found code too.
    async def scenario():
        authority = RenewalAuthority(
            resolve_codes={'b62': NOT_FOUND,
                           'b54-padiem-claw': LINK_NOT_FOUND},
            product_user_id='usr_syntheticuser', membership_tenant_ids=())
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            user = await _auth(authority).user_id(None, 'valid')
        assert user == 'usr_syntheticuser'
        assert authority.link_create_calls == [(
            'b54-padiem-claw', 'b62', 'usr_syntheticuser', 'sub_synthetic',
            'password')]
        assert [p for p, _, _ in authority.establish_calls] == [
            'b62', 'b54-padiem-claw']
        assert ('canonical_session_renewal product=b54-padiem-claw '
                'outcome=established') in buffer.getvalue()
        authority.resolve_codes = {}
        from padiem_control_plane.b54_identity_bridge import (
            resolve_current_b54_canonical_session,
        )
        from app.claw_general_preflight import _claw_general_authority_context

        now = datetime.fromtimestamp(1000, tz=timezone.utc)
        try:
            bridged = await resolve_current_b54_canonical_session(
                authority, 'usr_syntheticuser', now=now)
        except Exception:
            bridged = None
        error, context = await _claw_general_authority_context(
            'conv_synthetic', True, bridged, ({}, {}))
        assert error is None
        assert context['subject_id'] == 'sub_synthetic'
        assert context['authorized_workspace_id'] == 'tenant_synthetic'

    asyncio.run(asyncio.wait_for(scenario(), timeout=30))


def test_other_resolve_codes_never_create_a_b54_link():
    async def scenario():
        # B62 without a link row: no session to renew, nothing established.
        authority = RenewalAuthority(resolve_codes={'b62': LINK_NOT_FOUND})
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            user = await _auth(authority).user_id(None, 'valid')
        assert user == 'existing-chat-user'
        assert authority.establish_calls == []
        assert ('product=b62 outcome=' + LINK_NOT_FOUND) in buffer.getvalue()
        # A revoked B54 link answers not-active, never a fresh creation.
        authority = RenewalAuthority(resolve_codes={
            'b54-padiem-claw': 'canonical_product_identity_link_not_active'})
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            user = await _auth(authority).user_id(None, 'valid')
        assert user == 'existing-chat-user'
        assert authority.link_create_calls == []
        assert 'b54-padiem-claw' not in authority.sessions

    asyncio.run(asyncio.wait_for(scenario(), timeout=30))


def test_concurrent_first_requests_leave_one_b54_link():
    async def scenario():
        authority = RenewalAuthority(
            resolve_codes={'b54-padiem-claw': NOT_FOUND})
        users = await asyncio.gather(
            _auth(authority).user_id(None, 'valid'),
            _auth(authority).user_id(None, 'valid'))
        assert users == ['existing-chat-user', 'existing-chat-user']
        assert authority.b54_links == [{
            'product_user_id': 'existing-chat-user',
            'canonical_subject_id': 'sub_synthetic', 'state': 'active'}]

    asyncio.run(asyncio.wait_for(scenario(), timeout=30))


def test_identity_client_creates_and_deactivates_the_expected_subject_link():
    async def scenario():
        from app.control_plane_identity_worker import (
            CloudflareControlPlaneIdentityAuthority,
        )

        class Binding:
            def __init__(self):
                self.calls = []

            async def resolve_or_create_product_link_for_subject(self, payload):
                self.calls.append(('create', dict(payload)))
                if payload['auth_provider'] == 'password':
                    return {'ok': False, 'error': {
                        'code': 'identity_rebind_forbidden',
                        'message': 'rejected'}}
                return {'ok': True, 'link': {
                    'product_id': payload['product_id'],
                    'product_user_id': payload['product_user_id'],
                    'canonical_subject_id': payload['canonical_subject_id'],
                    'state': 'active'}}

            async def deactivate_product_link(self, payload):
                self.calls.append(('deactivate', dict(payload)))
                return {'ok': True, 'revoked_sessions': 2, 'link': {
                    'product_id': payload['product_id'],
                    'product_user_id': payload['product_user_id'],
                    'canonical_subject_id': payload['canonical_subject_id'],
                    'state': 'revoked'}}

        binding = Binding()
        client = CloudflareControlPlaneIdentityAuthority(binding)
        link = await client.resolve_or_create_product_link_for_subject(
            product_id='b54-padiem-claw', source_product_id='b62',
            product_user_id='usr_synthetic',
            canonical_subject_id='sub_synthetic', auth_provider='google')
        assert binding.calls[0] == ('create', {
            'product_id': 'b54-padiem-claw', 'source_product_id': 'b62',
            'product_user_id': 'usr_synthetic',
            'canonical_subject_id': 'sub_synthetic',
            'auth_provider': 'google'})
        assert link.product_id == 'b54-padiem-claw'
        assert link.state == 'active'
        try:
            await client.resolve_or_create_product_link_for_subject(
                product_id='b54-padiem-claw', source_product_id='b62',
                product_user_id='usr_synthetic',
                canonical_subject_id='sub_synthetic', auth_provider='password')
        except IdentityBridgeError as exc:
            assert exc.code == 'identity_rebind_forbidden'
        else:
            raise AssertionError('a conflict code must propagate')
        link, revoked = await client.deactivate_product_link(
            product_id='b54-padiem-claw', product_user_id='usr_synthetic',
            canonical_subject_id='sub_synthetic')
        assert binding.calls[-1] == ('deactivate', {
            'product_id': 'b54-padiem-claw',
            'product_user_id': 'usr_synthetic',
            'canonical_subject_id': 'sub_synthetic'})
        assert link.state == 'revoked' and revoked == 2

    asyncio.run(asyncio.wait_for(scenario(), timeout=30))


def test_cached_authority_delegates_deactivation():
    async def scenario():
        from app.identity_call_cache import CachedIdentityAuthority

        calls = []

        class Inner:
            async def deactivate_product_link(self, **kwargs):
                calls.append(kwargs)
                return ('revoked-link', 3)

        cached = CachedIdentityAuthority(Inner())
        result = await cached.deactivate_product_link(
            product_id='b54-padiem-claw', product_user_id='usr_synthetic',
            canonical_subject_id='sub_synthetic')
        assert result == ('revoked-link', 3)
        assert calls == [{
            'product_id': 'b54-padiem-claw',
            'product_user_id': 'usr_synthetic',
            'canonical_subject_id': 'sub_synthetic'}]

    asyncio.run(asyncio.wait_for(scenario(), timeout=30))
