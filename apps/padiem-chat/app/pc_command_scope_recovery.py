"""Owner-scoped link checks for command scope recovery."""
from __future__ import annotations

import asyncio
import json
import logging
import os.path
import traceback
from typing import Any

from padiem_control_plane.b54_identity_bridge import resolve_current_b54_canonical_session

from .pc_work_context import _resolve_connector_scope_crosscheck, _resolve_owner_session

_LOG = logging.getLogger(__name__)
#: Denials callers already expect from a stored row of the wrong shape; the refusal
#: stands for these without a log line. Anything else escaping a source call is a fault
#: and is logged by kind and place only (#10021). A TypeError or AttributeError is what a
#: code fault raises - a call whose arguments no longer match, a renamed method - so it is
#: logged too: one such TypeError was hidden behind "pc_connection_required" (409).
_EXPECTED_ALIAS_ERRORS = (KeyError, ValueError)


def _alias_failure_at(exc: BaseException) -> str:
    """Where an exception was raised: source file, line and function, never its text."""
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames:
        return "unknown"
    last = frames[-1]
    return "%s:%s:%s" % (os.path.basename(last.filename), last.lineno, last.name)


def _log_alias_failure(exc: BaseException) -> None:
    # #10021: the kind and place only — never the message, an account, a device or a SID.
    _LOG.warning(json.dumps({
        "event": "pc_command_scope_recovery", "stage": "verified_alias",
        "exception": type(exc).__name__, "at": _alias_failure_at(exc),
    }, separators=(",", ":")))


async def active_owner_link(request: Any, *, owner_id: str, device_id: str | None) -> str:
    """Read the owner's active, unpaused links; distinguish absence from store failure."""
    state = getattr(getattr(request, "app", None), "state", None)
    store = getattr(state, "pc_device_pairing_store", None)
    reader = getattr(store, "list_helper_update_preferences", None)
    if not callable(reader):
        return "unavailable"
    try:
        rows = await reader(user_id=owner_id)
    except Exception:
        return "unavailable"
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or not isinstance(row.get("link_id"), str)
        or not row["link_id"] or not isinstance(row.get("mesh_node_id"), str)
        or not row["mesh_node_id"] for row in rows
    ):
        return "unavailable"
    if not rows:
        return "empty"
    if any(device_id is None or row["mesh_node_id"] == device_id for row in rows):
        return "active"
    return "absent"


def recovery_error(reason: str) -> tuple[int, str]:
    return {
        "no_link": (409, "pc_connection_required"),
        "forbidden": (403, "connector_owner_forbidden"),
        "target_forbidden": (403, "oracle_mesh_command_unverified"),
    }.get(reason, (503, "oracle_mesh_device_directory_unavailable"))


async def verified_command_run(history: Any, *, owner_id: str, workspace_id: str, run_id: str):
    """Validate run ownership before any recovery may create a context."""
    try:
        row = await history.get_claw_run(owner_id, run_id)
    except Exception:
        return None, (503, "oracle_mesh_run_unavailable")
    if (not isinstance(row, dict) or row.get("run_id") != run_id
            or row.get("workspace_id") != workspace_id
            or not isinstance(row.get("conversation_id"), str) or not row["conversation_id"]):
        return None, (404, "oracle_mesh_run_unavailable")
    return row, None


async def missing_target_denial(request: Any, *, owner_id: str, device_id: str | None, recovered: bool):
    link = await active_owner_link(request, owner_id=owner_id, device_id=device_id)
    if link == "unavailable":
        return 503, "oracle_mesh_device_directory_unavailable"
    if link == "empty" or (recovered and link == "absent"):
        return 409, "pc_connection_required"
    return 403, "oracle_mesh_command_unverified"


def _verified_alias(source: Any, *, owner_id: str, account_ref: str | None,
                    device_id: str, node_id: str) -> bool:
    """A unique command grant must bind this owner's linked identity to this node."""
    target_for = getattr(source, "command_target", None)
    node_for = getattr(source, "mesh_node_ref_for_device", None)
    device_scope = getattr(source, "device_scope", None)
    if not all(callable(method) for method in (target_for, node_for, device_scope)):
        return False
    try:
        if node_for(device_id=device_id) != node_id:
            return False
        scope = device_scope(device_id=node_id)
        for ref in (account_ref, owner_id):
            if not isinstance(ref, str) or not ref:
                continue
            mapped = target_for(account_ref=ref, device_id=device_id)
            if (isinstance(mapped, dict) and mapped.get("device_id") == device_id
                    and mapped.get("node_ref") == node_id and mapped.get("command_exec") is True
                    and isinstance(scope, dict) and scope.get("account_ref") == ref
                    and scope.get("device_id") == device_id):
                return True
    except Exception as exc:
        if not isinstance(exc, _EXPECTED_ALIAS_ERRORS):
            _log_alias_failure(exc)
        return False
    return False


async def final_link_denial(
    request: Any, *, owner_id: str, target: dict, required: bool,
    source: Any = None, account_ref: str | None = None,
):
    """Reread the linked execution node; require an explicit grant for aliases."""
    if not required:
        return None
    node = target.get("node_ref")
    device = target.get("device_id")
    if not isinstance(node, str) or not node:
        return 409, "pc_connection_required"
    link = await active_owner_link(request, owner_id=owner_id, device_id=node)
    if link == "unavailable":
        return 503, "oracle_mesh_device_directory_unavailable"
    if link == "active":
        if device is None or device == node:
            return None
        if isinstance(device, str) and device and _verified_alias(
            source, owner_id=owner_id, account_ref=account_ref, device_id=device, node_id=node,
        ):
            return None
        return 409, "pc_connection_required"
    if isinstance(device, str) and device and device != node:
        link = await active_owner_link(request, owner_id=owner_id, device_id=device)
        if link == "unavailable":
            return 503, "oracle_mesh_device_directory_unavailable"
        if link == "active" and _verified_alias(
            source, owner_id=owner_id, account_ref=account_ref, device_id=device, node_id=node,
        ):
            return None
    return 409, "pc_connection_required"


async def _subjects_mismatch(request: Any, *, owner_id: str, workspace_id: str) -> bool:
    authority = getattr(request.app.state, "control_plane_identity_authority", None)
    b62, b54 = await asyncio.gather(
        _resolve_owner_session(request, owner_id),
        resolve_current_b54_canonical_session(authority, owner_id),
        return_exceptions=True,
    )
    if not isinstance(b62, tuple) or len(b62) != 2 or isinstance(b54, BaseException):
        return False
    tenant, first = b62
    second = getattr(b54, "auth_session", None)
    a = getattr(getattr(first, "subject", None), "subject_id", None)
    b = getattr(getattr(second, "subject", None), "subject_id", None)
    return (tenant == workspace_id and getattr(second, "tenant_id", None) == workspace_id
            and isinstance(a, str) and bool(a) and isinstance(b, str) and bool(b) and a != b)


async def validate_established_scope(
    request: Any, *, owner_id: str, workspace_id: str, account_ref: str, connector_workspace: str,
) -> str | None:
    """The normal ready path must satisfy the same strict subject/tenant gate as repair."""
    try:
        strict = await _resolve_connector_scope_crosscheck(
            request, owner_id=owner_id, workspace_id=workspace_id, pc_scope_tenant_only=False,
        )
    except Exception:
        return "unavailable"
    if strict.ready:
        if strict.account_ref == account_ref and strict.workspace_ref == connector_workspace:
            return None
        return "forbidden"
    if await _subjects_mismatch(request, owner_id=owner_id, workspace_id=workspace_id):
        return "forbidden"
    return "unavailable"


async def owner_scope_failure(request: Any, *, owner_id: str, workspace_id: str, code: str | None) -> str:
    """Distinguish a proven subject mismatch from an unavailable key-mode proof."""
    if code == "canonical_auth_session_not_found" and await _subjects_mismatch(
        request, owner_id=owner_id, workspace_id=workspace_id,
    ):
        return "forbidden"
    return "unavailable"


async def recover_command_scope(
    request: Any, *, owner_id: str, workspace_id: str, device_id: str | None,
):
    """Strictly cross-check both subjects before repairing a missing scope."""
    async def crosscheck():
        return await _resolve_connector_scope_crosscheck(
            request, owner_id=owner_id, workspace_id=workspace_id, pc_scope_tenant_only=False,
        )

    try:
        scope = await crosscheck()
    except Exception:
        return None, "unavailable"
    if scope.ready:
        return scope, None
    if scope.status != "not_established":
        if await _subjects_mismatch(request, owner_id=owner_id, workspace_id=workspace_id):
            return None, "forbidden"
        return None, "unavailable"
    link = await active_owner_link(request, owner_id=owner_id, device_id=device_id)
    if link == "unavailable":
        return None, "unavailable"
    if link == "empty":
        return None, "no_link"
    if link != "active":
        return None, "target_forbidden"
    authority = getattr(request.app.state, "control_plane_identity_authority", None)
    ensure = getattr(authority, "ensure_connector_context_for_product_user", None)
    if not callable(ensure):
        return None, "unavailable"
    try:
        await ensure(product_user_id=owner_id)
        scope = await crosscheck()
    except Exception:
        return None, "unavailable"
    return (scope, None) if scope.ready else (None, "unavailable")
