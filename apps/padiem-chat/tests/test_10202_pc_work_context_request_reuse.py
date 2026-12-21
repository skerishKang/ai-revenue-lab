"""#10202: one Chat request reuses its PC work context instead of re-asking identity.

The same request asked ``resolve_pc_work_context`` from several pre-dispatch
helpers; with a missing connector scope every ask repeated the authority reads.
The answer is shared only inside that request object and exact input key, and a
new request asks the authority again.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app import pc_work_context as pcx
from app.control_plane_identity import IdentityBridgeError

TENANT = "tenant-fixture-10202"
SID = "session-fixture-10202"
OWNER = "usr_fixture_10202"


class _Authority:
    def __init__(self) -> None:
        self.scope_calls = 0

    async def resolve_connector_owner_scope(self, *, session_id):
        self.scope_calls += 1
        raise IdentityBridgeError(503, "canonical_scope_not_established", "fixture")


def _request(authority):
    state = SimpleNamespace(
        control_plane_identity_authority=authority,
        pc_device_pairing_store=None,
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


async def _b62(_request, _owner_id):
    return TENANT, SimpleNamespace(
        session_id=SID, subject=SimpleNamespace(subject_id="subject-10202"),
    )


async def _b54(_authority, _owner_id):
    return SimpleNamespace(auth_session=SimpleNamespace(
        session_id=SID, tenant_id=TENANT,
        subject=SimpleNamespace(subject_id="subject-10202"),
    ))


@pytest.mark.asyncio
async def test_repeated_context_reads_in_one_request_share_one_authority_answer():
    authority = _Authority()
    request = _request(authority)
    with (
        patch("app.pc_work_context._resolve_owner_session", side_effect=_b62),
        patch(
            "padiem_control_plane.b54_identity_bridge.resolve_current_b54_canonical_session",
            side_effect=_b54,
        ),
    ):
        contexts = [
            await pcx.resolve_pc_work_context(
                request, owner_id=OWNER, workspace_id=TENANT, session_id=SID,
                selected_device_id=None,
            )
            for _ in range(4)
        ]
        assert authority.scope_calls == 1
        assert len({id(context) for context in contexts}) == 1

        fresh_request = _request(authority)
        await pcx.resolve_pc_work_context(
            fresh_request, owner_id=OWNER, workspace_id=TENANT, session_id=SID,
        )
        assert authority.scope_calls == 2, "a new request must ask the authority again"
