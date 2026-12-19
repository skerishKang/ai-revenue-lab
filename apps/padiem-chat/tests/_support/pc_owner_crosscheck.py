"""Shared canonical owner fixtures for PC command tests.

The production composition gives the app both a canonical identity authority
and an identity shadow store, plus the owner's active PC link. Tests that
exercise the strict owner cross-check must carry the same state instead of
leaving either store absent.
"""
from __future__ import annotations

import inspect
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from padiem_control_plane.auth_sessions import AuthSessionSnapshot
from padiem_control_plane.contracts import CanonicalSubjectRef, SubjectType

from _support.pc_recovery_pairing import active_owner_pairing


class MemoryIdentityShadowStore:
    """In-memory IdentityShadowStore with the production projection shape."""

    def __init__(self, record):
        self.record = record

    async def save_projection(self, bridged):
        session = bridged.auth_session
        now = datetime.now(timezone.utc)
        fields = dict(
            product_user_id=bridged.product_user_id,
            canonical_subject_id=bridged.canonical_subject.subject_id,
            auth_session_id=session.session_id,
            session_revision=session.revision,
            session_state=session.state.value,
            session_expires_at=session.expires_at,
            observed_at=now,
        )
        try:
            from app.control_plane_identity_shadow import IdentityShadowRecord
            self.record = IdentityShadowRecord(**fields)
        except Exception:
            self.record = SimpleNamespace(**fields)

    async def load_projection(self, product_user_id):
        if self.record is not None and self.record.product_user_id == product_user_id:
            return self.record
        return None


def owner_shadow_store(*, owner, subject, session_id):
    """One active shadow projection for the test owner."""
    now = datetime.now(timezone.utc)
    fields = dict(
        product_user_id=owner,
        canonical_subject_id=subject,
        auth_session_id=session_id,
        session_revision=1,
        session_state="active",
        session_expires_at=now + timedelta(hours=1),
        observed_at=now,
    )
    try:
        from app.control_plane_identity_shadow import IdentityShadowRecord
        record = IdentityShadowRecord(**fields)
    except Exception:
        record = SimpleNamespace(**fields)
    return MemoryIdentityShadowStore(record)


class CanonicalOwnerAuthority:
    """Delegate to a test authority and add the canonical session reads."""

    def __init__(self, inner, *, owner, subject, tenant, session_id):
        self._inner = inner
        self._owner = owner
        self._subject = subject
        self._tenant = tenant
        self._session_id = session_id

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def _snapshot(self, *, product_id, session_id):
        now = datetime.now(timezone.utc)
        return AuthSessionSnapshot(
            session_id=session_id,
            product_id=product_id,
            subject=CanonicalSubjectRef(
                subject_type=SubjectType.USER, subject_id=self._subject,
            ),
            issued_at=now - timedelta(minutes=1),
            expires_at=now + timedelta(hours=1),
            tenant_id=self._tenant,
        )

    async def resolve_auth_session(self, *, session_id):
        inner = getattr(self._inner, "resolve_current_auth_session", None)
        if callable(inner):
            try:
                result = inner(product_id="b62", product_user_id=self._owner)
                if inspect.isawaitable(result):
                    result = await result
                if isinstance(result, AuthSessionSnapshot) and result.product_id == "b62":
                    return result
            except Exception:
                pass
        return self._snapshot(product_id="b62", session_id=session_id)

    async def resolve_current_auth_session(self, *, product_id, product_user_id):
        inner = getattr(self._inner, "resolve_current_auth_session", None)
        if callable(inner):
            result = inner(product_id=product_id, product_user_id=product_user_id)
            if inspect.isawaitable(result):
                result = await result
            return result
        session_id = self._session_id if product_id == "b62" else "session.b54-padiem-claw"
        return self._snapshot(product_id=product_id, session_id=session_id)


def attach_owner_identity(
    state, *, owner, subject, tenant,
    session_id="session.canonical.owner.1", authority=None,
):
    """Give a test state the canonical identity authority and shadow store."""
    inner = authority if authority is not None else getattr(
        state, "control_plane_identity_authority", None,
    )
    state.control_plane_identity_authority = CanonicalOwnerAuthority(
        inner, owner=owner, subject=subject, tenant=tenant, session_id=session_id,
    )
    state.identity_shadow_store = owner_shadow_store(
        owner=owner, subject=subject, session_id=session_id,
    )
    return state


@pytest.fixture(autouse=True)
def verified_4139_owner(monkeypatch):
    from app import pc_work_context
    from padiem_control_plane import b54_identity_bridge

    owner = "product-user-1"
    tenant = "tenant-ws-1"

    def session():
        return SimpleNamespace(
            session_id="session.canonical.owner.1", tenant_id=tenant,
            subject=SimpleNamespace(subject_id=owner),
        )

    async def b62(request, owner_id):
        if owner_id != owner:
            return None, None
        return tenant, session()

    async def b54(authority, owner_id):
        if owner_id != owner or authority is None:
            return SimpleNamespace(auth_session=None)
        return SimpleNamespace(auth_session=session())

    monkeypatch.setattr(pc_work_context, "_resolve_owner_session", b62)
    monkeypatch.setattr(b54_identity_bridge, "resolve_current_b54_canonical_session", b54)
