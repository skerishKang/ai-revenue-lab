"""Explicit canonical-session doubles for the isolated #4139 route tests.

The real strict crosscheck still compares these independently resolved subjects
and tenants and reads the connector scope from the test's Identity authority.
"""
from types import SimpleNamespace

import pytest

from _support.pc_recovery_pairing import active_owner_pairing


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
