"""Opt-in, not yet wired: map a verified common session to an existing Chat user.

The caller must supply the shared ES256 verifier, and the legacy resolver. This
adapter creates no canonical subject and no B62 link. For B54 only, under
#9820, it may bind the already-proved B62 pair to the B54 product through the
authority's expected-subject operation; it must not be enabled until real
account continuity and the Worker verifier runtime have been independently
confirmed.

2026-11-08 · the adapter now also owns one bounded renewal: when the deployment
configures a canonical-session lifetime, a verified request whose product has
no ACTIVE canonical session re-establishes it (#7161 incident). The shared
login flow issues cookies only and ``/auth/shared/refresh`` re-exchanges and
re-issues — neither ever established the canonical B62/B54 session that the
Claw/MCP consumers resolve, so the last legacy login's canonical session
expiring left those consumers failing closed on every request. The renewal is
server-derived exactly like every other identity fact here: the subject comes
from the verifier's own claim, the product user from the authority's reverse
lookup, the clock and lifetime from the server — no request content can name
any of them. Failures are journaled with closed codes and never turn a
verified request into a failure.
"""
from __future__ import annotations

import asyncio
import inspect
import hmac
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .auth_validation_cache import cache_for_request, cache_configured_for_request
from .shared_login_access_claims import verified_access_claims
from .shared_login_timing import record_login_timing
from .connector_account_subject import _remember_verified_login, forget_verified_login, note_legacy_session_only
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: The products whose canonical session the Claw/MCP consumers resolve. Both
#: links already exist for a signed-in owner; only the session rows expire.
_CANONICAL_SESSION_PRODUCTS = ("b62", "b54-padiem-claw")

#: The one authority code that means "re-establishing is the fix". Every other
#: failure stays fail-closed for the consumers that resolve it.
_CANONICAL_SESSION_NOT_FOUND = "canonical_auth_session_not_found"

#: The store's answer when the product link row itself is absent, as opposed
#: to an ACTIVE link whose session expired. For B54 this is the exact state
#: the #9820 creation path exists for, so it proceeds like the session code;
#: every other product and code stays fail-closed below.
_CANONICAL_LINK_NOT_FOUND = "canonical_product_identity_link_not_found"

#: #9820: the B54 product whose link a shared-only user may not have yet, and
#: the B62 product whose ACTIVE link the reverse lookup already proved. The
#: closed provider list stays password/google; the token's single amr value
#: maps onto it and nothing else is accepted as creation evidence.
_B54_PRODUCT = "b54-padiem-claw"
_B62_PRODUCT = "b62"
_AMR_PROVIDERS = {"pwd": "password", "google": "google"}
_TENANT_AMBIGUOUS = "canonical_tenant_membership_ambiguous"
_AUTH_PROVIDER_MISSING = "auth_provider_missing"
_TENANT_MISMATCH = "b54_control_plane_session_tenant_mismatch"
_LINK_INVALID = "control_plane_rpc_invalid"


class SharedAuthUnavailable(Exception):
    """Shared credentials were present but could not be verified or mapped."""


class IdentityAuthorityReverseLookup:
    """Adapt the existing identity authority's read-only RPC wire contract."""

    def __init__(self, rpc: Any):
        self._rpc = rpc

    async def resolve_product_user_for_subject(self, *, product_id: str, canonical_subject_id: str) -> str:
        response = await self._rpc.resolve_product_user_for_subject({
            'product_id': product_id, 'canonical_subject_id': canonical_subject_id,
        })
        if not isinstance(response, dict) or response.get('ok') is not True:
            raise ValueError('reverse_lookup_failed')
        user = response.get('product_user_id')
        if not isinstance(user, str) or not user:
            raise ValueError('reverse_lookup_invalid')
        return user


class SharedChatAuth:
    def __init__(self, *, verifier: Any, authority: Any, legacy: Callable, clock=time.time,
                 cache_seconds=300, canonical_session_lifetime_seconds: int | None = None):
        if not callable(getattr(verifier, 'verify', None)) or not callable(legacy) or cache_seconds <= 0:
            raise ValueError('invalid_shared_auth_configuration')
        if canonical_session_lifetime_seconds is not None and (
                isinstance(canonical_session_lifetime_seconds, bool)
                or canonical_session_lifetime_seconds < 1):
            raise ValueError('invalid_shared_auth_configuration')
        self._verifier, self._authority, self._legacy = verifier, authority, legacy
        self._clock, self._cache_seconds = clock, cache_seconds
        self._canonical_lifetime = canonical_session_lifetime_seconds
        self._mapping: dict[str, tuple[str, float]] = {}

    @property
    def verifier(self):
        """The composed shared-token verifier this adapter authenticates with.

        The common-login refresh re-attachment (#7381) re-verifies the renewed
        access token through the same verifier instance the login used, so it
        reads the adapter's composition instead of reaching into private state.
        """
        return self._verifier

    @staticmethod
    def _provider_from_amr(amr: Any) -> str | None:
        """Map the token's single amr value onto the closed provider list."""
        if not isinstance(amr, (list, tuple)) or len(amr) != 1:
            return None
        value = amr[0]
        return _AMR_PROVIDERS.get(value) if isinstance(value, str) else None

    @staticmethod
    def _journal(product: str, outcome: str) -> None:
        print('canonical_session_renewal product=%s outcome=%s' % (product, outcome),
              flush=True)

    @staticmethod
    def _journal_code(product: str, exc: Exception) -> None:
        print('canonical_session_renewal product=%s outcome=%s' % (
            product, getattr(exc, 'code', '') or type(exc).__name__), flush=True)

    async def _resolve_b54_tenant(self, account_id: str) -> str | None:
        """Resolve the one tenant for a B54 creation, or journal and stop.

        Membership is judged before any link creation: zero memberships
        are provisioned by the existing personal-tenant guarantee, one
        is used as-is, and more than one stops the creation entirely.
        """
        try:
            memberships = await self._authority.resolve_active_memberships(
                canonical_subject_id=account_id)
        except Exception as exc:
            self._journal_code(_B54_PRODUCT, exc)
            return None
        if (not isinstance(memberships, (tuple, list))
                or not all(isinstance(item, str) and item for item in memberships)
                or len(set(memberships)) != len(memberships)):
            self._journal(_B54_PRODUCT, _LINK_INVALID)
            return None
        if len(memberships) > 1:  # tier-limit-keep: 2 개수 검사, 등급 한도 아님
            self._journal(_B54_PRODUCT, _TENANT_AMBIGUOUS)
            return None
        try:
            ensured = await self._authority.ensure_personal_tenant_membership(
                canonical_subject_id=account_id, role='owner')
            tenant_id = ensured[0] if isinstance(ensured, (tuple, list)) else None
        except Exception as exc:
            self._journal_code(_B54_PRODUCT, exc)
            return None
        if not isinstance(tenant_id, str) or not tenant_id:
            self._journal(_B54_PRODUCT, _LINK_INVALID)
            return None
        if len(memberships) == 1 and tenant_id != memberships[0]:
            self._journal(_B54_PRODUCT, _TENANT_MISMATCH)
            return None
        return tenant_id

    async def _ensure_canonical_sessions(
            self, account_id: str, user_id: str, amr: Any = None) -> None:
        """Re-establish the expired canonical sessions behind a verified request.

        Strictly an aside: the whole body is contained, so ANY exception it can
        raise — an authority outage, a missing contract, a broken clock — is
        journaled and dropped. The verified request's outcome never changes
        because of the renewal. Fires when the authority answers
        ``canonical_auth_session_not_found`` for a product, and — for B54
        only — when it answers ``canonical_product_identity_link_not_found``
        (no B54 link row yet, the state the creation path below exists for).
        A subject whose link is gone or an
        authority that is unreachable leaves every consumer exactly where it
        was: fail-closed. The subject is the verifier's own claim; the product
        user came from the authority's reverse lookup; nothing here is taken
        from the request.

        #9820: when B54 has no session and the authority offers the
        expected-subject operation, the tenant is judged first and the
        B54 link for the already-proved pair is created from the token's
        single reviewed amr value. No subject is minted and no pair is
        rebound; an existing pair is returned unchanged by the authority.
        """

        if not self._canonical_lifetime:
            return
        try:
            from padiem_control_plane import CanonicalSubjectRef, SubjectType

            started = datetime.fromtimestamp(int(self._clock()), tz=timezone.utc)
            not_after = started + timedelta(seconds=int(self._canonical_lifetime))
            async def _establish(product, tenant_id=None):
                try:
                    session = await self._authority.establish_auth_session(
                        product_id=product,
                        subject=CanonicalSubjectRef(
                            subject_type=SubjectType.USER, subject_id=account_id,
                        ),
                        authenticated_at=started, not_after=not_after,
                    )
                except Exception as exc:
                    return exc
                if tenant_id is not None and getattr(session, 'tenant_id', None) != tenant_id:
                    self._journal(product, _TENANT_MISMATCH)
                    return None
                self._journal(product, 'established')
                return None

            # #261223: the two product reads do not use each other's answer, so
            # they travel together and cost the longer one instead of the sum.
            # Only the reads are sent together: return_exceptions keeps both
            # answers (or refusals) here before anything is written, and every
            # session or link written below still happens in the same product
            # order as before.
            probes = await asyncio.gather(
                *(self._authority.resolve_current_auth_session(
                    product_id=product, product_user_id=user_id)
                  for product in _CANONICAL_SESSION_PRODUCTS),
                return_exceptions=True)
            for product, outcome in zip(_CANONICAL_SESSION_PRODUCTS, probes):
                if not isinstance(outcome, BaseException):
                    continue
                exc = outcome
                code = getattr(exc, 'code', '')
                if code != _CANONICAL_SESSION_NOT_FOUND and not (
                        product == _B54_PRODUCT
                        and code == _CANONICAL_LINK_NOT_FOUND):
                    self._journal_code(product, exc)
                    continue
                if product != _B54_PRODUCT:
                    failure = await _establish(product)
                    if failure is not None:
                        self._journal_code(product, failure)
                    continue
                create_link = getattr(
                    self._authority,
                    'resolve_or_create_product_link_for_subject', None)
                if not callable(create_link):
                    # An authority without the #9820 operation keeps the
                    # bounded renewal exactly as it was: try to establish
                    # and let its own link check decide.
                    failure = await _establish(product)
                    if failure is not None:
                        self._journal_code(product, failure)
                    continue
                tenant_id = await self._resolve_b54_tenant(account_id)
                if tenant_id is None:
                    continue
                provider = self._provider_from_amr(amr)
                if provider is None:
                    # Creation evidence is missing, but an existing B54
                    # link can still renew its session. The authority's
                    # own link check decides; a refusal is journaled as
                    # the missing evidence, never as a new link.
                    failure = await _establish(product, tenant_id)
                    if failure is not None:
                        self._journal(product, _AUTH_PROVIDER_MISSING)
                    continue
                try:
                    link = await create_link(
                        product_id=_B54_PRODUCT, source_product_id=_B62_PRODUCT,
                        product_user_id=user_id, canonical_subject_id=account_id,
                        auth_provider=provider)
                except Exception as exc:
                    self._journal_code(product, exc)
                    continue
                if (getattr(link, 'product_id', None) != _B54_PRODUCT
                        or getattr(link, 'product_user_id', None) != user_id
                        or getattr(link, 'canonical_subject_id', None) != account_id
                        or getattr(link, 'state', None) != 'active'):
                    self._journal(product, _LINK_INVALID)
                    continue
                failure = await _establish(product, tenant_id)
                if failure is not None:
                    self._journal_code(product, failure)
        except Exception as exc:
            # The renewal's own scaffolding (the contract import, the clock)
            # failing is still not the request's failure.
            print('canonical_session_renewal product=none outcome=%s' % type(exc).__name__,
                  flush=True)

    async def user_id(self, request: Any, shared_token: str | None) -> str | None:
        forget_verified_login()
        if shared_token is None:
            note_legacy_session_only()
            result = self._legacy(request)
            return await result if inspect.isawaitable(result) else result
        if not isinstance(shared_token, str) or not shared_token:
            raise SharedAuthUnavailable('invalid_shared_credential')
        try:
            verify_started = time.perf_counter()
            try:
                verified = await verified_access_claims(request, self._verifier, shared_token)
            finally:
                record_login_timing('account_token_verify', (time.perf_counter() - verify_started) * 1000)
            account_id, expires = verified['accountId'], verified['expiresAt']
            amr = verified.get('amr') if isinstance(verified, dict) else None
            if not isinstance(account_id, str) or not account_id.startswith('sub_') or type(expires) is not int or expires <= self._clock():
                raise ValueError('invalid_verified_claims')
            cache = cache_for_request(request)
            if cache_configured_for_request(request):
                # COM2's explicit None is cache-off, not permission to fall
                # back to the old process-local mapping on a different worker.
                self._mapping.clear()
                async def load_mapping():
                    identity_started = time.perf_counter()
                    try:
                        user_id = await self._authority.resolve_product_user_for_subject(
                            product_id='b62', canonical_subject_id=account_id)
                    finally:
                        record_login_timing('identity_rpc', (time.perf_counter() - identity_started) * 1000)
                    if not isinstance(user_id, str) or not user_id:
                        raise ValueError('missing_product_link')
                    return user_id, expires
                async def load_link():
                    # A session key is new on every login, so the authority was
                    # re-asked which account this subject is even though the link
                    # it answers with had not changed.
                    if cache is None:
                        link_started = time.perf_counter()
                        try:
                            return await load_mapping()
                        finally:
                            record_login_timing('shared_account_link_lookup',
                                                (time.perf_counter() - link_started) * 1000)
                    link_started = time.perf_counter()
                    try:
                        user_id = await cache.get_or_load_account_link(account_id, load_mapping)
                    finally:
                        record_login_timing('shared_account_link_lookup',
                                            (time.perf_counter() - link_started) * 1000)
                    return user_id, expires
                session_id = verified.get('sessionId')
                if cache is not None and isinstance(session_id, str) and session_id:
                    lookup_started = time.perf_counter()
                    try:
                        user_id = await cache.get_or_load('shared', account_id, session_id, load_link)
                    finally:
                        record_login_timing('shared_session_result_lookup',
                                            (time.perf_counter() - lookup_started) * 1000)
                    _remember_verified_login(verified, user_id)
                    if self._canonical_lifetime:
                        await self._ensure_canonical_sessions(account_id, user_id, amr)
                    return user_id
                # Disabled caching and verifier contracts without a signed
                # session ID fall back to the subject's own cache, or to a fresh
                # authority lookup when even that is switched off.
                user_id = (await load_link())[0]
                _remember_verified_login(verified, user_id)
                if self._canonical_lifetime:
                    await self._ensure_canonical_sessions(account_id, user_id, amr)
                return user_id
            link_started = time.perf_counter()
            cached = self._mapping.get(account_id)
            if cached and cached[1] > self._clock():
                record_login_timing('shared_account_link_lookup',
                                    (time.perf_counter() - link_started) * 1000)
                _remember_verified_login(verified, cached[0])
                if self._canonical_lifetime:
                    await self._ensure_canonical_sessions(account_id, cached[0], amr)
                return cached[0]
            link_started = time.perf_counter()
            try:
                user_id = await self._authority.resolve_product_user_for_subject(
                    product_id='b62', canonical_subject_id=account_id)
            finally:
                record_login_timing('shared_account_link_lookup',
                                    (time.perf_counter() - link_started) * 1000)
            if not isinstance(user_id, str) or not user_id:
                raise ValueError('missing_product_link')
            self._mapping[account_id] = (user_id, min(expires, self._clock() + self._cache_seconds))
            _remember_verified_login(verified, user_id)
            await self._ensure_canonical_sessions(account_id, user_id, amr)
            return user_id
        except Exception as exc:
            forget_verified_login()
            raise SharedAuthUnavailable('shared_auth_failed') from exc

    async def invalidate_session(self, request, shared_token):
        """Called only after the authority confirmed a shared logout."""
        self._mapping.clear()
        cache = cache_for_request(request)
        if cache is None:
            return
        verified = None
        if isinstance(shared_token, str) and shared_token:
            try:
                verified = self._verifier.verify(shared_token)
                if inspect.isawaitable(verified):
                    verified = await verified
            except Exception as exc:
                log_swallowed_failure(_LOG, event="shared_auth_adapter", stage="invalidate_session_verify", exc=exc)
        if isinstance(verified, dict):
            account_id, session_id = verified.get('accountId'), verified.get('sessionId')
            if (isinstance(account_id, str) and account_id.startswith('sub_')
                    and isinstance(session_id, str) and session_id):
                await cache.invalidate_session('shared', account_id, session_id)
                return
        # Refresh-only/expired-access logout cannot prove a local cache key.
        # Drop this disposable cache rather than retaining unverifiable state.
        await cache.invalidate_all()

    async def compare_existing_account(self, request: Any, shared_token: str | None) -> str:
        """Compare two authenticated sessions; return only MATCH/MISMATCH/UNKNOWN.

        The caller supplies the verified legacy-session resolver and a common
        token obtained by the service's server-side OAuth code exchange. This
        method is deliberately not exposed as an HTTP route by itself.
        """
        if not isinstance(shared_token, str) or not shared_token:
            return 'UNKNOWN'
        try:
            legacy_user = self._legacy(request)
            if inspect.isawaitable(legacy_user):
                legacy_user = await legacy_user
            if not isinstance(legacy_user, str) or not legacy_user:
                return 'UNKNOWN'
            shared_user = await self.user_id(request, shared_token)
            if not isinstance(shared_user, str) or not shared_user:
                return 'UNKNOWN'
            return 'MATCH' if hmac.compare_digest(legacy_user.encode(), shared_user.encode()) else 'MISMATCH'
        except Exception:
            return 'UNKNOWN'
