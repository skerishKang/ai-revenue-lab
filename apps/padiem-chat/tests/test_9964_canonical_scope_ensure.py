"""#9964: a canonical session with no connector scope row.

Two halves:
- ``_verified_owner_request`` separates caller state (missing scope/link,
  permission) from a genuinely unreachable identity RPC instead of one 503.
- The PC scope resolution ensures the owner's scope row once, then
  re-resolves, but only when that owner holds an active PC link — the same
  condition the presence beat uses. No active link means no row is created.
"""
from __future__ import annotations

import pytest
from types import SimpleNamespace
from unittest.mock import patch

from app import pc_work_context as pcx
from app.claw_connector_enrollment_routes import _verified_owner_request
from app.control_plane_identity import IdentityBridgeError
from starlette.requests import Request

TENANT = "tenant-fixture-9964"
SID = "session-fixture-9964"
OWNER = "usr_fixture_9964"


def _bridge_error(code: str) -> IdentityBridgeError:
    return IdentityBridgeError(503, code, "fixture")


class _ScopeAuthority:
    """Fake identity authority: scope missing until ensure creates it."""

    def __init__(self, *, ensure_fails: bool = False):
        self.scope_ready = False
        self.ensure_calls: list[str] = []
        self.ensure_fails = ensure_fails

    async def resolve_connector_owner_scope(self, *, session_id):
        if not self.scope_ready:
            raise _bridge_error("canonical_scope_not_established")
        return {"account_ref": "acct-9964", "workspace_ref": TENANT,
                "owner_subject_id": "subject-9964"}

    async def ensure_connector_context_for_product_user(self, *, product_user_id):
        self.ensure_calls.append(product_user_id)
        if self.ensure_fails:
            raise _bridge_error("connector_context_ensure_rpc_disabled")
        self.scope_ready = True
        return None


class _Pairing:
    def __init__(self, *, has_link: bool):
        self.has_link = has_link

    async def list_helper_update_preferences(self, *, user_id):
        if self.has_link and user_id == OWNER:
            return [{"link_id": "link-9964", "mesh_node_id": "node-own"}]
        return []


def _request(authority, pairing):
    state = SimpleNamespace(
        control_plane_identity_authority=authority,
        pc_device_pairing_store=pairing,
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


async def _b54(_authority, _owner_id):
    return SimpleNamespace(auth_session=SimpleNamespace(
        session_id=SID, tenant_id=TENANT,
        subject=SimpleNamespace(subject_id="subject-9964")))


async def _b62(_request, _owner_id):
    return TENANT, SimpleNamespace(
        session_id=SID, subject=SimpleNamespace(subject_id="subject-9964"))


def _patches():
    return (
        patch("app.pc_work_context._resolve_owner_session", side_effect=_b62),
        patch(
            "padiem_control_plane.b54_identity_bridge.resolve_current_b54_canonical_session",
            side_effect=_b54,
        ),
        patch("app.pc_work_context.pc_scope_tenant_only_enabled", lambda: False),
        patch("app.pc_work_context.account_key_mode_enabled", lambda: False),
    )


@pytest.mark.asyncio
async def test_missing_scope_with_own_active_link_ensures_once_then_ready():
    authority = _ScopeAuthority()
    request = _request(authority, _Pairing(has_link=True))
    p1, p2, p3, p4 = _patches()
    with p1, p2, p3, p4:
        result = await pcx._resolve_connector_scope_now(
            request, owner_id=OWNER, workspace_id=TENANT,
        )
    assert result.ready is True
    assert result.account_ref == "acct-9964"
    assert authority.ensure_calls == [OWNER]


@pytest.mark.asyncio
async def test_missing_scope_without_active_link_creates_nothing():
    authority = _ScopeAuthority()
    request = _request(authority, _Pairing(has_link=False))
    p1, p2, p3, p4 = _patches()
    with p1, p2, p3, p4:
        result = await pcx._resolve_connector_scope_now(
            request, owner_id=OWNER, workspace_id=TENANT,
        )
    assert result.ready is False
    assert authority.ensure_calls == []


@pytest.mark.asyncio
async def test_failed_ensure_never_becomes_ready_and_tries_once():
    authority = _ScopeAuthority(ensure_fails=True)
    request = _request(authority, _Pairing(has_link=True))
    p1, p2, p3, p4 = _patches()
    with p1, p2, p3, p4:
        result = await pcx._resolve_connector_scope_now(
            request, owner_id=OWNER, workspace_id=TENANT,
        )
    assert result.ready is False
    assert authority.ensure_calls == [OWNER]


@pytest.mark.asyncio
async def test_other_owners_link_does_not_qualify():
    authority = _ScopeAuthority()
    request = _request(authority, _Pairing(has_link=True))
    p1, p2, p3, p4 = _patches()
    with p1, p2, p3, p4:
        result = await pcx._resolve_connector_scope_now(
            request, owner_id="usr_other_9964", workspace_id=TENANT,
        )
    assert result.ready is False
    assert authority.ensure_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["account-key", "tenant-only"])
async def test_relaxed_mode_never_ensures_without_b62_crosscheck(mode):
    authority = _ScopeAuthority()
    request = _request(authority, _Pairing(has_link=True))

    async def missing_b62(_request, _owner_id):
        return None, None

    with (patch("app.pc_work_context._resolve_owner_session", side_effect=missing_b62),
          patch("padiem_control_plane.b54_identity_bridge.resolve_current_b54_canonical_session",
                side_effect=_b54),
          patch("app.pc_work_context.pc_scope_tenant_only_enabled", lambda: mode == "tenant-only"),
          patch("app.pc_work_context.account_key_mode_enabled", lambda: mode == "account-key")):
        result = await pcx._resolve_connector_scope_now(request, owner_id=OWNER, workspace_id=TENANT)
    assert not result.ready
    assert authority.ensure_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["account-key", "tenant-only"])
async def test_command_scope_ready_still_requires_strict_b62_and_b54(mode):
    authority = _ScopeAuthority()
    authority.scope_ready = True
    request = _request(authority, _Pairing(has_link=True))

    async def missing_b62(_request, _owner_id):
        return None, None

    with (patch("app.pc_work_context._resolve_owner_session", side_effect=missing_b62),
          patch("padiem_control_plane.b54_identity_bridge.resolve_current_b54_canonical_session",
                side_effect=_b54),
          patch("app.pc_work_context.pc_scope_tenant_only_enabled", lambda: mode == "tenant-only"),
          patch("app.pc_work_context.account_key_mode_enabled", lambda: mode == "account-key")):
        result = await pcx.resolve_pc_connector_scope(
            request, owner_id=OWNER, workspace_id=TENANT, require_strict=True,
        )
    assert not result.ready
    assert authority.ensure_calls == []


@pytest.mark.asyncio
async def test_foreign_execution_target_never_ensures_even_with_own_active_link():
    authority = _ScopeAuthority()

    class Pairing(_Pairing):
        async def list_helper_update_preferences(self, *, user_id):
            return [{"link_id": "link-9964", "mesh_node_id": "node-own"}]

    request = _request(authority, Pairing(has_link=True))
    p1, p2, p3, p4 = _patches()
    with p1, p2, p3, p4:
        await pcx.resolve_pc_work_context(
            request, owner_id=OWNER, workspace_id=TENANT, session_id=SID,
            execution_device_id="node-foreign",
        )
    assert authority.ensure_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("selected,execution,expected", [
    ("node-foreign", None, 0),
    (None, "node-foreign", 0),
    ("node-own", None, 1),
    (None, "node-own", 1),
    (None, None, 1),
    ("node-foreign", "node-own", 0),
])
async def test_target_gates_ensure_with_or_without_scope_cache(selected, execution, expected):
    class Pairing(_Pairing):
        async def list_helper_update_preferences(self, *, user_id):
            return [{"link_id": "link-9964", "mesh_node_id": "node-own"}]

    for cached in (False, True):
        authority = _ScopeAuthority()
        request = _request(authority, Pairing(has_link=True))
        if cached:
            request.app.state.identity_shadow_store = object()
        p1, p2, p3, p4 = _patches()
        with p1, p2, p3, p4:
            await pcx.resolve_pc_connector_scope(
                request, owner_id=OWNER, workspace_id=TENANT,
                selected_device_id=selected, execution_device_id=execution,
            )
        assert len(authority.ensure_calls) == expected


@pytest.mark.asyncio
async def test_malformed_link_rows_never_authorize_scope_repair():
    class Malformed(_Pairing):
        async def list_helper_update_preferences(self, *, user_id):
            return [None]

    authority = _ScopeAuthority()
    p1, p2, p3, p4 = _patches()
    with p1, p2, p3, p4:
        result = await pcx._resolve_connector_scope_now(
            _request(authority, Malformed(has_link=True)), owner_id=OWNER, workspace_id=TENANT,
        )
    assert result.status == pcx._PC_SCOPE_OWNER_UNAVAILABLE
    assert authority.ensure_calls == []


@pytest.mark.asyncio
async def test_link_read_failure_differs_from_empty_links():
    class Broken(_Pairing):
        async def list_helper_update_preferences(self, *, user_id):
            raise RuntimeError("storage unavailable")

    statuses = []
    for pairing in (_Pairing(has_link=False), Broken(has_link=False)):
        authority = _ScopeAuthority()
        p1, p2, p3, p4 = _patches()
        with p1, p2, p3, p4:
            result = await pcx._resolve_connector_scope_now(
                _request(authority, pairing), owner_id=OWNER, workspace_id=TENANT,
            )
        statuses.append(result.status)
        assert authority.ensure_calls == []
    assert statuses == [pcx._PC_SCOPE_NOT_ESTABLISHED, pcx._PC_SCOPE_OWNER_UNAVAILABLE]


# --- _verified_owner_request error separation -------------------------------


class _Csrf:
    def __init__(self, verdict=True):
        self.verdict = verdict

    def verify(self, request):
        return self.verdict


def _owner_request(monkeypatch, *, resolve):
    import app.claw_connector_enrollment_routes as routes

    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(routes, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(routes, "resolve_current_b54_canonical_session", resolve)
    state = SimpleNamespace(
        connector_enrollment_browser_csrf=_Csrf(True),
    )
    scope = {"type": "http", "method": "POST", "path": "/x", "headers": [],
             "app": SimpleNamespace(state=state)}
    return Request(scope), state


@pytest.mark.asyncio
async def test_verified_owner_missing_scope_is_409_with_guidance(monkeypatch):
    async def resolve(request):
        raise _bridge_error("canonical_scope_not_established")

    request, _state = _owner_request(monkeypatch, resolve=resolve)
    session, denial = await _verified_owner_request(request)
    assert session is None
    assert denial.status_code == 409
    assert b"PC " in denial.body


@pytest.mark.asyncio
async def test_verified_owner_permission_code_is_403(monkeypatch):
    async def resolve(request):
        raise _bridge_error("canonical_scope_invalid")

    request, _state = _owner_request(monkeypatch, resolve=resolve)
    session, denial = await _verified_owner_request(request)
    assert session is None
    assert denial.status_code == 403


@pytest.mark.asyncio
async def test_verified_owner_rpc_outage_stays_503(monkeypatch):
    async def resolve(request):
        raise ConnectionError("identity rpc unreachable")

    request, _state = _owner_request(monkeypatch, resolve=resolve)
    session, denial = await _verified_owner_request(request)
    assert session is None
    assert denial.status_code == 503
