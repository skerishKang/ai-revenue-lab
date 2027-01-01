"""#5015: one server-verified PC work context for Chat and Claw model calls.

Two *different* authoritative sources answer two different questions, and the
context keeps them separate instead of collapsing them:

* the canonical Broker device directory (#4418) answers "what does this account
  have registered/online, and what would the UI show?";
* the deployment-owned Mesh ownership map answers "which PC may this verified
  connector account actually execute on?".

An empty Broker list therefore never demotes a working Mesh target to
"unregistered", and an online Broker badge never grants tool permission. The
context is a per-request observation, not an execution grant: every tool
dispatch still re-verifies the owner and the exact target at execution time.

A new conversation sees the account's current state because both reads happen
on the request, not from browser memory or a fixed "always connected" prompt.
No idle polling is added: one request makes at most one read of each authority.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import re
import time as _time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Mapping

from padiem_ai_core.pc_device_identity import is_pc_device_id

from .connector_account_shadow import mode_connector_read, note_pc_scope_check
from .connector_account_subject import (
    account_key_mode_enabled, pc_scope_tenant_only_enabled, shadow_context_enabled,
)
from .connector_token_account import granted_account
from .control_plane_identity import IdentityBridgeError
from .pc_helper_away import HELPER_AWAY_TEXT, helper_is_away
from .pc_scope_cache import KIND_CONNECTOR_SCOPE, cached_connector_scope
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

PC_WORK_CONTEXT_VERSION = "padiem-pc-work-context.v1"
PC_DRIVE_TOOL_ID = "claw.pc.query_drives"
PC_LIST_FILES_TOOL_ID = "claw.pc.list_files"
PC_READ_FILE_TOOL_ID = "claw.pc.read_file"
PC_DRIVE_TOOL_CAPABILITY = "읽기 전용 파일 시스템 드라이브 목록"
PC_TOOL_SUMMARY = (
    f"{PC_DRIVE_TOOL_ID} (드라이브 목록), {PC_LIST_FILES_TOOL_ID} "
    f"(승인된 폴더 목록), {PC_READ_FILE_TOOL_ID} (텍스트 파일 읽기), "
    "파일 검색·저장·수정·이동·삭제, 브라우저 작업 (이번 요청에서 허용된 범위)"
)
# #5895-D: the rendering is bounded by structure - 24 directory rows with
# 60-char names plus fixed guidance lines - not by a text slice: a hard
# [:1800] cut silently dropped the closing guidance lines exactly when many
# devices made the broker line long.
MAX_DEVICE_NAME_CHARS = 60
_MAX_RENDERED_DEVICES = 6  # summary shape: the total count is always named, the first 6 labels shown
_DEVICE_LIMIT = 24
#: Same closed grammar the Mesh ownership map accepts for device/node refs.
#: ``$`` is in the class because MeshCentral composes its node keys from an
#: alphabet that uses ``$`` and ``@`` where base64 uses ``/`` and ``+``: a real
#: ``id@domain`` reference can carry it, and refusing it here dropped the
#: device from every list that depended on the execution target.
_EXEC_REF_PATTERN = re.compile(r"^[A-Za-z0-9_.$:@+\-\\/]{1,1024}$")
_STATES = ("CONNECTED", "OFFLINE", "REVOKED")
_MESH_EXECUTION_MODE = "mesh"

# Broker directory status
_READY = "ready"
_NO_DEVICE = "no_device"
_OFFLINE = "offline"
_PAUSED = "paused"
_UNCONFIGURED = "unconfigured"
_READ_FAILED = "read_failed"
_UNVERIFIED_OWNER = "unverified_owner"

# Mesh execution-target status
_EXEC_READY = "ready"
_EXEC_UNCONFIGURED = "unconfigured"
_EXEC_OWNER_UNAVAILABLE = "owner_unavailable"
_EXEC_NO_TARGET = "no_target"

# Broker-device <-> Mesh-target correspondence
_MAPPING_CONFIRMED = "confirmed"
_MAPPING_UNMAPPED = "unmapped"
_MAPPING_IDENTITY_UNCONFIRMED = "identity_unconfirmed"
_MAPPING_MISMATCH = "mismatch"
_MAPPING_UNKNOWN = "unknown"

# Canonical connector owner scope (B54 session -> CP connector context)
_PC_SCOPE_READY = "ready"
_PC_SCOPE_OWNER_UNAVAILABLE = "owner_unavailable"
PC_SCOPE_OWNER_UNAVAILABLE = _PC_SCOPE_OWNER_UNAVAILABLE
_PC_SCOPE_NOT_ESTABLISHED = "not_established"


@dataclass(frozen=True, slots=True)
class PcConnectorScope:
    status: str
    account_ref: str | None = None
    workspace_ref: str | None = None
    session_id: str | None = None

    @property
    def ready(self) -> bool:
        return self.status == _PC_SCOPE_READY

# Saved target preference read status
SAVED_SELECTION_NONE = "none"
SAVED_SELECTION_SELECTED = "selected"
SAVED_SELECTION_UNCONFIGURED = "unconfigured"
SAVED_SELECTION_UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class SavedDeviceSelection:
    status: str
    device_id: str | None = None


@dataclass(frozen=True, slots=True)
class PcWorkDevice:
    device_id: str
    name: str | None
    state: str
    usable: bool


@dataclass(frozen=True, slots=True)
class PcExecutionTarget:
    """One verified Mesh command target; never chosen by the browser."""

    status: str
    device_id: str | None = None
    pinned: bool = False

    @property
    def ready(self) -> bool:
        return self.status == _EXEC_READY


@dataclass(frozen=True, slots=True)
class PcWorkContext:
    broker_status: str
    devices: tuple[PcWorkDevice, ...] = ()
    broker_target_device_id: str | None = None
    execution: PcExecutionTarget = PcExecutionTarget(status=_EXEC_UNCONFIGURED)
    mapping: str = _MAPPING_UNKNOWN
    selected_device_id: str | None = None
    saved_selection_status: str = SAVED_SELECTION_NONE
    selection_offline: bool = False
    selection_auto_switched: bool = False
    #: The offline selection is a direct-path PC whose helper fell silent (words only).
    offline_helper_away: bool = False

    @property
    def verified(self) -> bool:
        return self.broker_status in (_READY, _NO_DEVICE, _OFFLINE, _PAUSED)

    @property
    def usable_count(self) -> int:
        return sum(1 for device in self.devices if device.usable)

    @property
    def status(self) -> str:
        """Compatibility alias for the Broker directory status."""
        return self.broker_status

    @property
    def target_device_id(self) -> str | None:
        """Compatibility alias for the single usable Broker device hint."""
        return self.broker_target_device_id

    @property
    def execution_device_id(self) -> str | None:
        return self.execution.device_id if self.execution.ready else None

    @property
    def selected_confirmed(self) -> bool:
        """True when no device was selected, or the selection == the target."""
        return self.selected_device_id is None or self.mapping == _MAPPING_CONFIRMED

    @property
    def tool_available(self) -> bool:
        return (
            self.execution.ready
            and self.saved_selection_status != SAVED_SELECTION_UNAVAILABLE
            and not self.selection_offline
            and self.broker_status != _PAUSED
            and self.mapping in (
                _MAPPING_CONFIRMED, _MAPPING_UNMAPPED, _MAPPING_IDENTITY_UNCONFIRMED,
            )
        )


def _clean_name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = "".join(ch for ch in value if ch.isprintable() and ch not in "\r\n\t")
    cleaned = cleaned.strip()
    return cleaned[:MAX_DEVICE_NAME_CHARS] or None


def _device_label(device: PcWorkDevice) -> str:
    return device.name or device.device_id


def _state_label(device: PcWorkDevice) -> str:
    if device.state == "CONNECTED" and device.usable:
        return "온라인"
    if device.state == "REVOKED":
        return "연결 해제"
    return "오프라인"


def _safe_exec_ref(value: Any) -> str | None:
    if not isinstance(value, str) or not _EXEC_REF_PATTERN.fullmatch(value):
        return None
    return value


async def _resolve_owner_session(
    request: Any, owner_id: str,
) -> tuple[str | None, Any | None]:
    """Same fail-closed rules as ``_resolve_memory_workspace``, plus the session.

    Both identity components absent keeps the historical ``owner:<id>``
    compatibility namespace (no canonical session). Partial configuration or a
    failed/inactive session yields no workspace, never a fallback identity.
    """
    state = getattr(getattr(request, "app", None), "state", None)
    shadow_store = getattr(state, "identity_shadow_store", None)
    authority = getattr(state, "control_plane_identity_authority", None)
    if shadow_store is None and authority is None:
        return f"owner:{owner_id}", None
    if shadow_store is None or authority is None:
        return None, None
    from .control_plane_identity_shadow import resolve_refreshed_session

    try:
        session = await resolve_refreshed_session(
            authority=authority, store=shadow_store, product_user_id=owner_id,
        )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_work_context", stage="resolve_owner_session", exc=exc)
        return None, None
    workspace = getattr(session, "tenant_id", None)
    if not isinstance(workspace, str) or not workspace.strip():
        return None, None
    return workspace, session


async def _resolve_execution_target(
    request: Any, *, session_id: str | None, selected_device_id: str | None,
    account_ref: str | None = None, scope_missing: bool = False,
) -> PcExecutionTarget:
    """Resolve the deployment's single command-capable Mesh target.

    The optional selected device only narrows the existing map; it can never
    introduce a target. No target, an unconfigured Mesh lane and an unresolvable
    connector owner all stay distinct so callers can report the exact reason.
    """
    state = getattr(getattr(request, "app", None), "state", None)
    mesh_source = getattr(state, "oracle_mesh_return_source", None)
    if getattr(mesh_source, "configured", False) is not True:
        return PcExecutionTarget(status=_EXEC_UNCONFIGURED)
    if getattr(mesh_source, "execution_mode", None) != _MESH_EXECUTION_MODE:
        return PcExecutionTarget(status=_EXEC_UNCONFIGURED)
    command_target = getattr(mesh_source, "command_target", None)
    if not callable(command_target):
        return PcExecutionTarget(status=_EXEC_OWNER_UNAVAILABLE)
    if account_ref is None:
        if scope_missing:
            # #261223: this request already asked for this very session's scope
            # and the authority answered that there is none.
            return PcExecutionTarget(status=_EXEC_OWNER_UNAVAILABLE)
        identity = getattr(state, "control_plane_identity_authority", None)
        scope_port = getattr(identity, "resolve_connector_owner_scope", None)
        if (
            not isinstance(session_id, str) or not session_id
            or not callable(scope_port)
        ):
            return PcExecutionTarget(status=_EXEC_OWNER_UNAVAILABLE)
        try:
            scope = await mode_connector_read(identity, "owner_scope", session_id=session_id)
        except Exception:
            return PcExecutionTarget(status=_EXEC_OWNER_UNAVAILABLE)
        account_ref = scope.get("account_ref") if isinstance(scope, Mapping) else None
    if not isinstance(account_ref, str) or not account_ref:
        return PcExecutionTarget(status=_EXEC_OWNER_UNAVAILABLE)
    try:
        target = command_target(
            account_ref=account_ref, device_id=selected_device_id,
        )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_work_context",
            stage="resolve_execution_target_command_target", exc=exc)
        return PcExecutionTarget(status=_EXEC_NO_TARGET)
    if not isinstance(target, Mapping):
        return PcExecutionTarget(status=_EXEC_NO_TARGET)
    pinned_raw = target.get("device_id")
    pinned = _safe_exec_ref(pinned_raw) if pinned_raw is not None else None
    if pinned_raw is not None and pinned is None:
        return PcExecutionTarget(status=_EXEC_NO_TARGET)
    canonical = pinned or _safe_exec_ref(target.get("node_ref"))
    if canonical is None:
        return PcExecutionTarget(status=_EXEC_NO_TARGET)
    return PcExecutionTarget(
        status=_EXEC_READY, device_id=canonical, pinned=pinned is not None,
    )


async def resolve_pc_connector_scope(
    request: Any, *, owner_id: str, workspace_id: str,
    selected_device_id: str | None = None, execution_device_id: str | None = None,
    require_strict: bool = False,
) -> PcConnectorScope:
    """Resolve the B54 session and the canonical connector account/workspace.

    The Broker device binding is created by the connector under the canonical
    connector scope, not under the B62 product user id. Callers that read the
    Broker directory use these values; the B62 owner/workspace still scopes the
    product preference and authorization.

    #6460 4-1 third round: this answer is the same three authority reads on
    every Claw request (b62 -> b54 -> connector scope) and was 4.6 s of identity
    time per directory read, so a successful, READY result is shared inside a
    short, switchable, account-scoped window (``PADIEM_CHAT_SCOPE_CACHE_SECONDS``).
    A refusal is never stored, and Chat's own pairing/consent/logout paths drop
    the window explicitly; a revocation made in another service can be observed
    up to the window late, never forever.
    """
    granted = _connector_token_scope(owner_id, workspace_id)
    if granted is not None:
        return granted
    state = getattr(getattr(request, "app", None), "state", None)
    authority = getattr(state, "control_plane_identity_authority", None)
    # The window only exists for a canonically composed identity (authority and
    # shadow store together, which is what makes this answer canonical at all).
    # A partially composed app resolves per request, exactly as before.
    if require_strict or authority is None or getattr(state, "identity_shadow_store", None) is None:
        return await _resolve_connector_scope_now(
            request, owner_id=owner_id, workspace_id=workspace_id,
            selected_device_id=selected_device_id, execution_device_id=execution_device_id,
            require_strict=require_strict,
        )
    return await cached_connector_scope(
        state=state,
        authority=authority,
        owner_id=owner_id,
        workspace_id=workspace_id,
        kind=KIND_CONNECTOR_SCOPE,
        loader=lambda: _resolve_connector_scope_now(
            request, owner_id=owner_id, workspace_id=workspace_id,
            selected_device_id=selected_device_id, execution_device_id=execution_device_id,
        ),
    )


def _connector_token_scope(owner_id: str, workspace_id: str) -> PcConnectorScope | None:
    """The scope of a request a connector token proved, or None for a login.

    The authority checked both product links and the one tenant in that proof, so
    the login cross-check has nothing left to compare. It is never cached.
    """
    account = granted_account(owner_id=owner_id)
    if account is None:
        return None
    if account.tenant_id != workspace_id:
        return PcConnectorScope(status=_PC_SCOPE_OWNER_UNAVAILABLE)
    return PcConnectorScope(
        status=_PC_SCOPE_READY, account_ref=account.account_ref,
        workspace_ref=account.workspace_ref, session_id=account.session_id,
    )


_SCOPE_NOT_ESTABLISHED = "canonical_scope_not_established"


async def _ensure_scope_then_retry(
    request: Any, *, owner_id: str,
    resolve_scope: Any, selected_device_id: str | None = None,
    execution_device_id: str | None = None,
) -> PcConnectorScope | None:
    """#9964 A: when the owner scope row is missing, ensure it once and retry.

    Only an owner with at least one active, unpaused PC link qualifies —
    the same condition the presence beat uses (``pairing_owner_connector_context``).
    Every supplied device must also be among those owner-scoped active links.
    The read and ensure are separate operations, so a pause can race the ensure.
    One ensure and one re-resolve per request; any failure stays
    owner-unavailable. The link check reads the pairing store directly; the
    scope row itself is still created only by the identity authority.
    """
    pairing = getattr(
        getattr(getattr(request, "app", None), "state", None),
        "pc_device_pairing_store", None,
    )
    # Owner-scoped active-link read: the owner's own update-preference rows
    # exist only for that owner's active, unpaused links, so a non-empty
    # result is exactly the presence-beat condition. list_active_device_ids
    # is deployment-wide and must not stand in for ownership.
    reader = getattr(pairing, "list_helper_update_preferences", None)
    if pairing is None or not callable(reader):
        return PcConnectorScope(status=_PC_SCOPE_OWNER_UNAVAILABLE)
    try:
        rows = await reader(user_id=owner_id)
    except Exception:
        return PcConnectorScope(status=_PC_SCOPE_OWNER_UNAVAILABLE)
    if not isinstance(rows, list) or any(
        not isinstance(row, Mapping) or not isinstance(row.get("link_id"), str) or not row["link_id"]
        or not isinstance(row.get("mesh_node_id"), str) or not row["mesh_node_id"] for row in rows
    ):
        return PcConnectorScope(status=_PC_SCOPE_OWNER_UNAVAILABLE)
    if not rows:
        return None
    targets = (target for target in (selected_device_id, execution_device_id) if target is not None)
    if any(not any(isinstance(row, Mapping) and row.get("mesh_node_id") == target for row in rows)
           for target in targets):
        return None
    authority = getattr(
        getattr(getattr(request, "app", None), "state", None),
        "control_plane_identity_authority", None,
    )
    ensure = getattr(authority, "ensure_connector_context_for_product_user", None)
    if not callable(ensure):
        return None
    try:
        await ensure(product_user_id=owner_id)
    except Exception:
        return None
    return await resolve_scope()


async def _resolve_connector_scope_now(
    request: Any, *, owner_id: str, workspace_id: str,
    selected_device_id: str | None = None, execution_device_id: str | None = None,
    require_strict: bool = False,
) -> PcConnectorScope:
    """One uncached resolution; every check below still fails closed.

    Key mode (``PADIEM_CHAT_CONNECTOR_ACCOUNT_KEY_ENABLED``) uses the single
    tenant check: the owner's current B54 canonical session must sit on this
    one workspace. Off and shadow use today's cross-check (B62 and B54
    session rows forced to agree on subject and tenant); shadow mode
    additionally records, with closed codes only and no extra RPC, whether
    the single tenant check would have agreed with that verdict.
    """
    async def _run() -> PcConnectorScope:
        if pc_scope_tenant_only_enabled():
            # #7542: the dedicated switch returns the single tenant check's
            # verdict from the same reads, and keeps the cross-check comparison
            # journalled so a disagreement stays visible after the switch is on.
            return await _resolve_connector_scope_crosscheck(
                request, owner_id=owner_id, workspace_id=workspace_id,
                pc_scope_tenant_only=True,
            )
        if account_key_mode_enabled():
            return await _resolve_connector_scope_tenant_only(
                request, owner_id=owner_id, workspace_id=workspace_id,
            )
        return await _resolve_connector_scope_crosscheck(
            request, owner_id=owner_id, workspace_id=workspace_id,
        )

    # Command context and every repair require the strict B62/B54 verdict.
    async def strict_crosscheck() -> PcConnectorScope:
        return await _resolve_connector_scope_crosscheck(
            request, owner_id=owner_id, workspace_id=workspace_id, pc_scope_tenant_only=False,
        )

    # #261223: with both switches off the first resolution is already the strict
    # cross-check, so repeating it only re-read the same answers. Decided once,
    # before the first read, so the skipped repeat is always one that ran strict.
    strict_first = require_strict or not (
        pc_scope_tenant_only_enabled() or account_key_mode_enabled())
    first = await strict_crosscheck() if strict_first else await _run()
    if first.ready or first.status != _PC_SCOPE_NOT_ESTABLISHED:
        return first
    strict = first if strict_first else await strict_crosscheck()
    if strict.ready or strict.status != _PC_SCOPE_NOT_ESTABLISHED:
        return strict
    retried = await _ensure_scope_then_retry(
        request, owner_id=owner_id, resolve_scope=strict_crosscheck,
        selected_device_id=selected_device_id, execution_device_id=execution_device_id,
    )
    return retried if retried is not None else strict


async def _resolve_connector_scope_tenant_only(
    request: Any, *, owner_id: str, workspace_id: str,
) -> PcConnectorScope:
    """Key mode: the owner's current B54 canonical session (server-resolved
    for that user id only) must sit on exactly this workspace - the single
    tenant check. Any failure is the same owner-unavailable refusal."""
    state = getattr(getattr(request, "app", None), "state", None)
    authority = getattr(state, "control_plane_identity_authority", None)
    from padiem_control_plane.b54_identity_bridge import (
        resolve_current_b54_canonical_session,
    )
    try:
        b54_result = await resolve_current_b54_canonical_session(authority, owner_id)
    except Exception:
        return PcConnectorScope(status=_PC_SCOPE_OWNER_UNAVAILABLE)
    b54_session = getattr(b54_result, "auth_session", None)
    if b54_session is None:
        return PcConnectorScope(status=_PC_SCOPE_OWNER_UNAVAILABLE)
    # The single tenant check: the owner's current B54 session must sit on
    # exactly this workspace. The B54 resolution is already server-bound
    # to this user id and re-validated in the bridge, so no second-session
    # subject equality is consulted. Never accept a browser-provided
    # tenant or mint a replacement grant.
    if getattr(b54_session, "tenant_id", None) != workspace_id:
        return PcConnectorScope(status=_PC_SCOPE_OWNER_UNAVAILABLE)
    session_id = getattr(b54_session, "session_id", None)
    scope_port = getattr(authority, "resolve_connector_owner_scope", None)
    if not isinstance(session_id, str) or not session_id or not callable(scope_port):
        return PcConnectorScope(status=_PC_SCOPE_OWNER_UNAVAILABLE)
    try:
        scope = await mode_connector_read(authority, "owner_scope", session_id=session_id)
    except IdentityBridgeError as exc:
        if exc.code == _SCOPE_NOT_ESTABLISHED:
            return PcConnectorScope(status=_PC_SCOPE_NOT_ESTABLISHED)
        return PcConnectorScope(status=_PC_SCOPE_OWNER_UNAVAILABLE)
    except Exception:
        return PcConnectorScope(status=_PC_SCOPE_OWNER_UNAVAILABLE)
    account_ref = scope.get("account_ref") if isinstance(scope, Mapping) else None
    workspace_ref = scope.get("workspace_ref") if isinstance(scope, Mapping) else None
    if (
        not isinstance(account_ref, str) or not account_ref
        or not isinstance(workspace_ref, str) or not workspace_ref
    ):
        return PcConnectorScope(status=_PC_SCOPE_OWNER_UNAVAILABLE)
    return PcConnectorScope(
        status=_PC_SCOPE_READY, account_ref=account_ref,
        workspace_ref=workspace_ref, session_id=session_id,
    )


async def _resolve_connector_scope_crosscheck(
    request: Any, *, owner_id: str, workspace_id: str,
    pc_scope_tenant_only: bool = False,
) -> PcConnectorScope:
    """Shared B62/B54 reads; the switch only picks the verdict's gate.

    The two identity RPCs are keyed by the same owner id and neither consumes
    the other's result, so they run together; the connector-scope port stays
    sequential because only it needs the B54 session id. Off keeps today's
    cross-check. On answers from the single tenant check while the same
    cross-check comparison is still journalled. Any failure is the same
    owner-unavailable refusal.
    """
    granted = _connector_token_scope(owner_id, workspace_id)
    if granted is not None:
        return granted
    state = getattr(getattr(request, "app", None), "state", None)
    authority = getattr(state, "control_plane_identity_authority", None)
    from padiem_control_plane.b54_identity_bridge import (
        resolve_current_b54_canonical_session,
    )
    started = _time.monotonic()
    b62_result, b54_result = await asyncio.gather(
        _resolve_owner_session(request, owner_id),
        resolve_current_b54_canonical_session(authority, owner_id),
        return_exceptions=True,
    )
    b54_failed = isinstance(b54_result, BaseException)
    b54_session = None if b54_failed else getattr(b54_result, "auth_session", None)
    tenant_only_ready = (
        b54_session is not None
        and getattr(b54_session, "tenant_id", None) == workspace_id
    )
    # #7542: name the closed cross-check failure shape for the shadow journal.
    # Each shape below is read only from the values already resolved above;
    # the journal never invents a reason the check did not produce.
    crosscheck_failure: str | None = None
    if isinstance(b62_result, BaseException):
        crosscheck_failure = "b62_absent"
    elif isinstance(b62_result, tuple) and len(b62_result) == 2:
        resolved_workspace_early, b62_session_early = b62_result
        if resolved_workspace_early != workspace_id or b62_session_early is None:
            crosscheck_failure = "b62_absent"
        else:
            b62_subject_early = getattr(getattr(b62_session_early, "subject", None), "subject_id", None)
            b54_subject_early = getattr(getattr(b54_session, "subject", None), "subject_id", None)
            if (
                isinstance(b62_subject_early, str) and b62_subject_early
                and isinstance(b54_subject_early, str) and b54_subject_early
                and b62_subject_early != b54_subject_early
            ):
                crosscheck_failure = "subject_mismatch"
    else:
        crosscheck_failure = "b62_absent"

    if isinstance(b62_result, BaseException):
        resolved_workspace, b62_session = None, None
    else:
        resolved_workspace, b62_session = b62_result
    b62_ready = resolved_workspace == workspace_id and b62_session is not None
    # Both server-provided canonical sessions must still name the same
    # subject whenever both are present. The switch removes the need for the
    # B62 axis itself, never the subject or tenant rejection boundaries.
    b62_subject = getattr(getattr(b62_session, "subject", None), "subject_id", None)
    b54_subject = getattr(getattr(b54_session, "subject", None), "subject_id", None)
    subject_ok = (
        isinstance(b62_subject, str) and bool(b62_subject)
        and isinstance(b54_subject, str) and bool(b54_subject)
        and b62_subject == b54_subject
    )
    crosscheck_ready = (
        b62_ready and not b54_failed and subject_ok and tenant_only_ready
    )
    verdict_ready = (
        not b54_failed and tenant_only_ready and (not b62_ready or subject_ok)
        if pc_scope_tenant_only else crosscheck_ready
    )

    outcome = PcConnectorScope(status=_PC_SCOPE_OWNER_UNAVAILABLE)
    session_id = getattr(b54_session, "session_id", None) if b54_session is not None else None
    scope_port = getattr(authority, "resolve_connector_owner_scope", None)
    if verdict_ready and isinstance(session_id, str) and session_id and callable(scope_port):
        try:
            scope = await mode_connector_read(authority, "owner_scope", session_id=session_id)
            account_ref = scope.get("account_ref") if isinstance(scope, Mapping) else None
            workspace_ref = scope.get("workspace_ref") if isinstance(scope, Mapping) else None
            if (
                isinstance(account_ref, str) and account_ref
                and isinstance(workspace_ref, str) and workspace_ref
            ):
                outcome = PcConnectorScope(
                    status=_PC_SCOPE_READY, account_ref=account_ref,
                    workspace_ref=workspace_ref, session_id=session_id,
                )
        except IdentityBridgeError as exc:
            if exc.code == _SCOPE_NOT_ESTABLISHED:
                outcome = PcConnectorScope(
                    status=_PC_SCOPE_NOT_ESTABLISHED, session_id=session_id)
        except Exception:
            pass
    if shadow_context_enabled():
        note_pc_scope_check(
            tenant_only_ready=tenant_only_ready,
            crosscheck_ready=crosscheck_ready and outcome.ready,
            crosscheck_failure=crosscheck_failure,
            latency_seconds=_time.monotonic() - started,
        )
    return outcome


async def resolve_pc_mesh_target(
    request: Any, *, owner_id: str, workspace_id: str,
    connector: PcConnectorScope | None = None, device_id: str | None = None,
) -> PcExecutionTarget:
    """Read the existing owner-authorized Mesh target without inventing heartbeat."""
    scope = connector if connector is not None else await resolve_pc_connector_scope(
        request, owner_id=owner_id, workspace_id=workspace_id, selected_device_id=device_id,
        require_strict=True,
    )
    if not scope.ready:
        return PcExecutionTarget(status=_EXEC_OWNER_UNAVAILABLE)
    return await _resolve_execution_target(
        request, session_id=scope.session_id, selected_device_id=device_id,
        account_ref=scope.account_ref,
    )


def _broker_devices(
    result: Any,
) -> tuple[list[PcWorkDevice], set[bool]] | None:
    """Validate one directory read; ``None`` means fail closed."""
    if not isinstance(result, list) or len(result) > _DEVICE_LIMIT:
        return None
    devices: list[PcWorkDevice] = []
    paused_values: set[bool] = set()
    seen: set[str] = set()
    for row in result:
        if not isinstance(row, Mapping):
            return None
        device_id = row.get("deviceId")
        state = row.get("state")
        usable = row.get("usable")
        platform = row.get("platform")
        if isinstance(platform, str) and platform.strip().lower() in {
            "android", "phone", "휴대폰",
        }:
            # Phones are listed in the device directory, but PC-only work
            # (shell commands, browser, installed execution profile) has no
            # phone target. Leave them out of the PC work context.
            continue
        if (
            not is_pc_device_id(device_id)
            or device_id in seen
            or state not in _STATES
            or type(usable) is not bool
            or (state == "CONNECTED") != usable
        ):
            return None
        paused = row.get("usagePaused")
        if paused is not None:
            if type(paused) is not bool:
                return None
            paused_values.add(paused)
        seen.add(device_id)
        devices.append(PcWorkDevice(
            device_id=device_id,
            name=_clean_name(row.get("deviceName")),
            state=state,
            usable=usable,
        ))
    if len(paused_values) > 1:
        return None
    return devices, paused_values


def _mapping_for(
    devices: list[PcWorkDevice],
    execution: PcExecutionTarget,
    selected_device_id: str | None,
) -> str:
    if not execution.ready:
        return _MAPPING_UNKNOWN
    if selected_device_id is not None:
        # An unpinned Mesh row structurally matches any selection, so identity
        # is proven only by an exact id equality; everything else is a mismatch
        # that must be refused rather than silently retargeted.
        return (
            _MAPPING_CONFIRMED
            if selected_device_id == execution.device_id
            else _MAPPING_MISMATCH
        )
    usable = [device for device in devices if device.usable]
    if len(usable) == 1:
        return (
            _MAPPING_CONFIRMED
            if usable[0].device_id == execution.device_id
            else _MAPPING_IDENTITY_UNCONFIRMED
        )
    return _MAPPING_UNMAPPED


async def linked_pc_targets(request: Any, owner_id: str) -> list[dict[str, Any]] | None:
    """This account's linked PCs, from #5573's directory, or ``None``.

    ``None`` means the directory could not be asked at all (no store, migration
    072 not applied, a failed read), which is different from an empty list: only
    the empty list says "this account has no linked PC", and only that lets the
    deployment ownership map answer as it did before links existed.
    """
    state = getattr(getattr(request, "app", None), "state", None)
    store = getattr(state, "pc_device_pairing_store", None)
    reader = getattr(store, "links_for_owner", None)
    if not callable(reader):
        return None
    from .pc_links_once import read_links

    try:
        links = await read_links(request, reader, owner_id)
    except Exception:
        return None
    return links if isinstance(links, list) else None


def _link_devices(
    links: list[dict[str, Any]], *, online_ids: set[str] | None = None,
) -> list[PcWorkDevice]:
    """Directory rows for owner-linked PCs, with only verified liveness."""
    online_ids = online_ids or set()
    devices: list[PcWorkDevice] = []
    for link in links:
        if not isinstance(link, Mapping):
            continue
        node_ref = link.get("mesh_node_id")
        if not is_pc_device_id(node_ref):
            continue
        label = link.get("label")
        online = node_ref in online_ids
        devices.append(PcWorkDevice(
            device_id=node_ref,
            name=label if isinstance(label, str) and label else None,
            state="CONNECTED" if online else "OFFLINE",
            usable=online,
        ))
    return devices


async def _mesh_presence_probe(
    request: Any, *, device_id: str, now: datetime,
) -> tuple[bool | None, Any, str]:
    """The execution rule's answer, the receipt it read, and how that read went.

    The answer is exactly what the gate has always been given. The receipt and the
    load state exist only for the diagnostic reason tokens (ok, failed, no_store).
    """
    from .mesh_presence_diagnostics import LOAD_FAILED, LOAD_NO_STORE, LOAD_OK

    state = getattr(getattr(request, "app", None), "state", None)
    store = getattr(state, "mesh_device_presence_store", None)
    loader = getattr(store, "load", None)
    if not callable(loader):
        return None, None, LOAD_NO_STORE
    try:
        receipt = loader(device_id=device_id)
        if inspect.isawaitable(receipt):
            receipt = await receipt
    except Exception:
        return None, None, LOAD_FAILED
    if not isinstance(receipt, Mapping) or receipt.get("device_id") != device_id:
        return None, receipt, LOAD_OK
    from .mesh_presence_rule import freshness_reference, presence_online

    reference = freshness_reference(receipt, requested=now, read_at=datetime.now(timezone.utc))
    return presence_online(receipt, device_id=device_id, now=reference), receipt, LOAD_OK


async def _mesh_presence_online(
    request: Any, *, device_id: str, now: datetime,
) -> bool | None:
    """Read liveness only for an already owner-scoped device identity."""
    online, _receipt, _load = await _mesh_presence_probe(request, device_id=device_id, now=now)
    return online

async def _link_devices_with_presence(
    request: Any, links: list[dict[str, Any]], *, now: datetime,
) -> list[PcWorkDevice] | None:
    """Resolve liveness for the bounded owner-linked set when a selection is offline."""
    if len(links) > _DEVICE_LIMIT:
        return None
    node_ids = [
        link.get("mesh_node_id") for link in links
        if isinstance(link, Mapping) and is_pc_device_id(link.get("mesh_node_id"))
    ]
    if len(node_ids) != len(set(node_ids)):
        return None
    values = await asyncio.gather(*(
        _mesh_presence_online(request, device_id=node_id, now=now)
        for node_id in node_ids
    ))
    online_ids = {
        node_id for node_id, online in zip(node_ids, values) if online is True
    }
    return _link_devices(links, online_ids=online_ids)


def _link_execution_target(
    links: list[dict[str, Any]], selected_device_id: str | None,
) -> PcExecutionTarget | None:
    """The command target this account's own links name, or ``None``.

    Same rule the file lane applies (R4, directory first): the link the owner
    chose - or the one link they have - is the target, and two links with no
    choice made is a question, not a guess. A linked PC is pinned by nothing in
    the deployment map, so the composed node identity travels unpinned.
    """
    candidates = [
        link.get("mesh_node_id") for link in links
        if isinstance(link, Mapping) and is_pc_device_id(link.get("mesh_node_id"))
    ]
    if not candidates:
        return None
    if selected_device_id is not None:
        chosen = [node for node in candidates if node == selected_device_id]
        if len(chosen) != 1:
            return None
    elif len(candidates) == 1:
        chosen = candidates
    else:
        return None
    return PcExecutionTarget(status=_EXEC_READY, device_id=chosen[0], pinned=False)


async def _resolve_pc_work_context_now(
    request: Any,
    *,
    owner_id: str | None,
    workspace_id: str | None,
    session_id: str | None = None,
    selected_device_id: str | None = None,
    execution_device_id: str | None = None,
) -> PcWorkContext:
    """Read both authorities once and keep their answers separate.

    ``execution_device_id`` pins the command target to one exact PC when the
    caller already knows it (the MCP token's own device today, the per-call
    choice tomorrow) — the saved preference keeps scoping the Chat screen, and
    every safety condition below still applies to the pinned id.
    """
    owner = owner_id if isinstance(owner_id, str) and owner_id else None
    workspace = workspace_id if isinstance(workspace_id, str) and workspace_id else None
    session = session_id if isinstance(session_id, str) and session_id else None
    if owner is not None and (workspace is None or session is None):
        resolved_workspace, resolved_session = await _resolve_owner_session(request, owner)
        workspace = workspace or resolved_workspace
        if session is None:
            candidate = getattr(resolved_session, "session_id", None)
            session = candidate if isinstance(candidate, str) and candidate else None
    if owner is None or workspace is None:
        return PcWorkContext(
            broker_status=_UNVERIFIED_OWNER,
            selected_device_id=selected_device_id,
        )
    state = getattr(getattr(request, "app", None), "state", None)
    source = getattr(state, "claw_device_directory_source", None)
    # The Broker binding is created under the canonical connector scope. Use
    # that scope for the directory read; the product owner/workspace still
    # scopes the saved preference and the user's authorization.
    connector = await resolve_pc_connector_scope(
        request, owner_id=owner, workspace_id=workspace,
        selected_device_id=selected_device_id, execution_device_id=execution_device_id,
        require_strict=True,
    )
    scope_missing = (connector.status == _PC_SCOPE_NOT_ESTABLISHED
                     and session is not None and connector.session_id == session)
    broker_owner = connector.account_ref if connector.ready else owner
    broker_workspace = connector.workspace_ref if connector.ready else workspace
    devices: list[PcWorkDevice] = []
    paused_values: set[bool] = set()
    if getattr(source, "configured", False) is not True:
        broker_status = _UNCONFIGURED
    else:
        port = getattr(source, "list_devices", None)
        if not callable(port):
            broker_status = _UNCONFIGURED
        else:
            try:
                result = port(
                    owner_id=broker_owner, workspace_id=broker_workspace,
                    now=datetime.now(timezone.utc),
                )
                if inspect.isawaitable(result):
                    result = await result
            except Exception:
                result = None
            parsed = _broker_devices(result)
            if parsed is None:
                broker_status = _READ_FAILED
            else:
                devices, paused_values = parsed
                usable = [device for device in devices if device.usable]
                if paused_values == {True}:
                    broker_status = _PAUSED
                elif not devices:
                    broker_status = _NO_DEVICE
                elif not usable:
                    broker_status = _OFFLINE
                else:
                    broker_status = _READY

    # #5573: a PC this account linked is its own machine, named by this account.
    # The directory answers before the deployment map, and only for an account
    # that has links - an account with none behaves exactly as it did before.
    moment = datetime.now(timezone.utc)
    links = await linked_pc_targets(request, owner)
    enriched_links: list[PcWorkDevice] | None = None
    if links:
        enriched_links = await _link_devices_with_presence(
            request, links, now=moment,
        )
        known = {device.device_id for device in devices}
        source_rows = enriched_links if enriched_links is not None else _link_devices(links)
        devices.extend(
            device for device in source_rows if device.device_id not in known
        )

    selection_offline = False
    selection_auto_switched = False
    if selected_device_id is not None:
        selected_row = next(
            (device for device in devices if device.device_id == selected_device_id),
            None,
        )
        presence_online, presence_row, presence_load = await _mesh_presence_probe(
            request, device_id=selected_device_id, now=moment,
        )
        probed_device_id = selected_device_id
        selected_is_offline = (
            (selected_row is None or selected_row.state != "REVOKED")
            and (
                presence_online is False
                or (
                    presence_online is not True
                    and selected_row is not None
                    and selected_row.state == "OFFLINE"
                )
            )
        )
        if selected_is_offline:
            # #9342: a stale receipt is confirmed once, now, before the selection is
            # called offline. The same owner/scope checks run either way; this only
            # decides whether this PC is connected at this second.
            from .pc_presence_instant import pc_online_now

            if await pc_online_now(state, selected_device_id, now=moment):
                selected_is_offline = False
                presence_online = True
        if selected_is_offline:
            # Only Mesh-confirmed, owner-linked PCs can replace an offline target.
            linked_devices: list[PcWorkDevice] = []
            if links:
                enriched = (
                    enriched_links
                    if enriched_links is not None
                    else await _link_devices_with_presence(request, links, now=moment)
                )
                if enriched is not None:
                    linked_devices = enriched
                    by_id = {device.device_id: index for index, device in enumerate(devices)}
                    for linked_device in enriched:
                        index = by_id.get(linked_device.device_id)
                        if index is None:
                            devices.append(linked_device)
                            by_id[linked_device.device_id] = len(devices) - 1
                        elif devices[index].state != "REVOKED":
                            devices[index] = linked_device
                    selected_link = next(
                        (device for device in enriched
                         if device.device_id == selected_device_id),
                        None,
                    )
                    if (
                        presence_online is not True
                        and selected_link is not None
                        and selected_link.usable
                    ):
                        selected_is_offline = False
            if selected_is_offline and paused_values != {True}:
                online_ids = {
                    device.device_id for device in linked_devices
                    if device.device_id != selected_device_id
                    and device.state == "CONNECTED" and device.usable
                }
                if len(online_ids) == 1:
                    replacement = next(iter(online_ids))
                    selection_store = getattr(
                        state, "claw_pc_device_selection_store", None,
                    )
                    saver = getattr(selection_store, "save", None)
                    if callable(saver):
                        try:
                            saved = saver(
                                owner_id=owner, workspace_id=workspace,
                                device_id=replacement, now=moment,
                            )
                            if inspect.isawaitable(saved):
                                saved = await saved
                        except Exception:
                            saved = False
                        if saved is True:
                            selected_device_id = replacement
                            selection_auto_switched = True
                            selected_is_offline = False
            from .mesh_presence_diagnostics import log_gate_offline

            log_gate_offline(
                device_id=probed_device_id, load=presence_load, row=presence_row,
                now=moment, online=presence_online, auto_switched=selection_auto_switched,
            )
            selection_offline = selected_is_offline

    pinned_device = execution_device_id if (
        isinstance(execution_device_id, str) and execution_device_id
    ) else None
    if selection_offline and pinned_device is None:
        execution = PcExecutionTarget(status=_EXEC_NO_TARGET)
    elif pinned_device is not None:
        # The caller already knows the PC (the MCP token's device today, the
        # per-call choice tomorrow): resolve the command target for exactly
        # that id. The ownership-map lookup still has to admit it, and the
        # grant below still checks the owner's own active links.
        execution = await _resolve_execution_target(
            request,
            session_id=connector.session_id if connector.ready else session,
            selected_device_id=pinned_device,
            account_ref=connector.account_ref if connector.ready else None,
            scope_missing=scope_missing,
        )
        if links:
            linked = _link_execution_target(links, pinned_device)
            if linked is not None:
                execution = linked
    else:
        execution = await _resolve_execution_target(
            request,
            session_id=connector.session_id if connector.ready else session,
            selected_device_id=selected_device_id,
            account_ref=connector.account_ref if connector.ready else None,
            scope_missing=scope_missing,
        )
        if links:
            linked = _link_execution_target(links, selected_device_id)
            if linked is not None:
                execution = linked
    if (
        broker_status == _UNCONFIGURED
        and not devices
        and execution.ready
        and is_pc_device_id(execution.device_id)
        and callable(getattr(getattr(state, "mesh_device_presence_store", None), "load", None))
    ):
        online = await _mesh_presence_online(
            request, device_id=execution.device_id, now=moment,
        )
        devices.append(PcWorkDevice(
            device_id=execution.device_id,
            name=None,
            state="CONNECTED" if online is True else "OFFLINE",
            usable=online is True,
        ))
    usable = [device for device in devices if device.usable]
    if broker_status in (_UNCONFIGURED, _NO_DEVICE) and devices:
        broker_status = _READY if usable else _OFFLINE
    # A paused owner has no execution target even though a PC is online.
    broker_target = (
        usable[0].device_id
        if len(usable) == 1 and paused_values != {True}
        else None
    )
    if pinned_device is not None:
        selected_device_id = pinned_device
        selection_offline = False
        selection_auto_switched = False
    return PcWorkContext(
        broker_status=broker_status,
        devices=tuple(devices),
        broker_target_device_id=broker_target,
        execution=execution,
        mapping=_mapping_for(devices, execution, selected_device_id),
        selected_device_id=selected_device_id,
        selection_offline=selection_offline,
        selection_auto_switched=selection_auto_switched,
    )


async def resolve_pc_work_context(
    request: Any,
    *,
    owner_id: str | None,
    workspace_id: str | None,
    session_id: str | None = None,
    selected_device_id: str | None = None,
    execution_device_id: str | None = None,
) -> PcWorkContext:
    """Resolve the PC work context once per exact owner/workspace key in a request.

    #10202: one Chat turn asked the same question from several pre-dispatch
    helpers, and when the canonical connector scope was not established every
    ask repeated the identity authority reads. The answer is shared only on this
    request object and only for the same normalized inputs; a new request reads
    the authority again, so a refusal is never remembered across requests.
    """
    owner = owner_id if isinstance(owner_id, str) and owner_id else None
    workspace = workspace_id if isinstance(workspace_id, str) and workspace_id else None
    session = session_id if isinstance(session_id, str) and session_id else None
    cache_key = None
    if owner is not None and workspace is not None:
        cache_key = (owner, workspace, session, selected_device_id, execution_device_id)
        cache = getattr(request, "_padiem_pc_work_context_reads", None)
        if cache is not None and cache_key in cache:
            return cache[cache_key]
    context = await _resolve_pc_work_context_now(
        request,
        owner_id=owner_id,
        workspace_id=workspace_id,
        session_id=session_id,
        selected_device_id=selected_device_id,
        execution_device_id=execution_device_id,
    )
    if context.selection_offline and await helper_is_away(
            getattr(getattr(request, "app", None), "state", None), context.selected_device_id):
        context = replace(context, offline_helper_away=True)
    if cache_key is not None:
        cache = getattr(request, "_padiem_pc_work_context_reads", None)
        if cache is None:
            cache = {}
            setattr(request, "_padiem_pc_work_context_reads", cache)
        cache[cache_key] = context
    return context


def _broker_lines(context: PcWorkContext) -> list[str]:
    if context.broker_status == _READY:
        shown = context.devices[:_MAX_RENDERED_DEVICES]
        labels = ", ".join(
            f"{_device_label(device)}({_state_label(device)})"
            for device in shown
        )
        more = len(context.devices) - len(shown)
        suffix = f" 외 {more}대" if more > 0 else ""
        lines = [f"등록 기기 목록: {len(context.devices)}대 · {labels}{suffix}."]
        # Once the server has settled which PC this turn uses, asking again would stop the work.
        settled = context.selected_device_id is not None and context.mapping == _MAPPING_CONFIRMED
        if context.usable_count > 1 and not settled:
            lines.append(
                "온라인 PC가 여러 대입니다. 임의로 하나를 고르지 말고, 사용자에게 "
                "작업 대상을 먼저 확인하세요."
            )
        return lines
    if context.broker_status == _PAUSED:
        return ["등록 기기 사용이 일시중지되었습니다. PC 도구를 실행 가능하다고 안내하거나 실행을 시도하지 마세요."]
    if context.broker_status == _OFFLINE:
        return ["등록 기기는 있으나 온라인 상태가 확인되지 않았습니다. 연결 표시와 실행 권한은 다릅니다."]
    if context.broker_status == _NO_DEVICE:
        return ["등록 기기 목록에서 확인된 PC가 없습니다. 이 목록의 부재만으로 실행 가능한 PC가 없다고 단정하지 마세요."]
    if context.broker_status == _UNCONFIGURED:
        return ["등록 기기 목록 서비스가 설정되지 않아 연결 상태를 확인하지 못했습니다."]
    if context.broker_status == _READ_FAILED:
        return ["등록 기기 목록 조회에 실패해 연결 상태를 확인하지 못했습니다."]
    return ["로그인한 사용자·작업 공간을 확인하지 못해 등록 기기 목록을 조회하지 않았습니다."]


def _connection_answer_lines(context: PcWorkContext) -> list[str]:
    """Give connection questions the same owner-scoped observation as the UI.

    Broker presence is informational only; these instructions must never turn
    a status question into a PC command or imply execution permission.
    """
    if context.broker_status == _READY:
        online = [device for device in context.devices
                  if device.state == "CONNECTED" and device.usable]
        if online:
            labels = ", ".join(_device_label(device) for device in online[:_MAX_RENDERED_DEVICES])
            return [f"연결 상태 질문은 등록 기기 목록 기준으로 답하세요. 현재 연결된 PC: {labels}. 상태만 답하고 PC 도구나 명령은 실행하지 마세요."]
        if context.devices:
            return ["연결 상태 질문에는 등록 기기가 모두 현재 오프라인이라고 답하세요. 상태만 답하고 PC 도구나 명령은 실행하지 마세요."]
        return ["연결 상태 질문에는 연결된 PC가 없다고 답하고 PC 연결 화면에서 연결하도록 안내하세요. 상태만 답하고 PC 도구나 명령은 실행하지 마세요."]
    if context.broker_status == _OFFLINE:
        return ["연결 상태 질문에는 등록 기기가 현재 꺼져 있거나 연결이 끊긴 상태라고 답하세요. 상태만 답하고 PC 도구나 명령은 실행하지 마세요."]
    if context.broker_status == _NO_DEVICE:
        return ["연결 상태 질문에는 연결한 PC가 없다고 답하고 PC 연결 화면에서 연결하도록 안내하세요. 상태만 답하고 PC 도구나 명령은 실행하지 마세요."]
    return ["연결 상태를 확인하지 못한 경우에만 확인할 수 없다고 답하세요. 상태 질문만으로 PC 도구나 명령은 실행하지 마세요."]


def _execution_lines(context: PcWorkContext) -> list[str]:
    if context.offline_helper_away:
        return [
            f"선택한 PC가 응답하지 않습니다. 사용자에게 이렇게 알리세요: \"{HELPER_AWAY_TEXT}\" "
            "PC 작업을 실행하지 마세요. 연결을 확인하거나 연결된 PC를 선택하도록 안내하세요. "
            "이를 계정의 접근 권한 문제로 설명하지 마세요."
        ]
    if context.selection_offline:
        return [
            "선택한 PC가 꺼져 있거나 연결이 끊겨 있습니다. PC 작업을 실행하지 마세요. "
            "연결을 확인하거나 연결된 PC를 선택하도록 안내하세요. 이를 계정의 접근 권한 "
            "문제로 설명하지 마세요."
        ]
    if context.saved_selection_status == SAVED_SELECTION_UNAVAILABLE:
        return ["저장된 PC 작업 대상의 복원 상태를 확인하지 못했습니다. 다른 PC를 기본 대상으로 추측하거나 PC 작업을 실행 가능하다고 안내하지 마세요."]
    execution = context.execution
    if execution.status != _EXEC_READY:
        if execution.status == _EXEC_NO_TARGET:
            lines = ["서버 실행 대상(권한이 있는 PC)이 확인되지 않았습니다. 등록 기기의 연결 표시만으로 도구 실행을 안내하지 마세요."]
        elif execution.status == _EXEC_UNCONFIGURED:
            lines = ["PC 실행 구성이 확인되지 않았습니다. 연결 표시와 실행 권한을 구분해 답하세요."]
        else:
            lines = ["PC 실행 권한의 주체를 확인하지 못했습니다. 실행 가능하다고 안내하지 마세요."]
        # The registered capability set is an observation, not permission.
        lines.append(
            "등록된 PC 작업 종류: 드라이브 목록, 승인된 폴더 목록, 파일 검색·읽기·저장·수정, 브라우저 작업. "
            "실행 권한·대상은 확인되지 않았으므로 사용 가능하다고 안내하지 마세요."
        )
        return lines
    target = execution.device_id
    # A confirmed mapping can use the registered display name; an unconfirmed
    # one must show the exact server execution identity instead.
    registered = (
        next((device for device in context.devices
              if device.device_id == execution.device_id), None)
        if context.mapping == _MAPPING_CONFIRMED else None
    )
    target_label = _device_label(registered) if registered is not None else target
    if context.broker_status == _PAUSED:
        return []
    if context.mapping == _MAPPING_CONFIRMED:
        lines = [
            f"현재 작업 대상 PC: {target_label} (등록 기기와 일치). "
            f"서버가 허용하는 PC 도구: {PC_TOOL_SUMMARY}, "
            "이 대상 PC에서만 실행됩니다."
        ]
        lines.append(
            "드라이브·폴더 목록·파일 내용·PC 상태는 도구 실행 결과로만 답하세요."
        )
    elif context.mapping == _MAPPING_IDENTITY_UNCONFIRMED:
        lines = [
            f"서버 실행 대상 PC: {target}. 등록 기기 1대와의 직접적인 식별자 대응은 "
            "확인되지 않았습니다. 특정 기기에서만 실행된다고 단정하지 마세요. "
            f"서버가 허용하는 PC 도구: {PC_TOOL_SUMMARY}."
        ]
    elif context.mapping == _MAPPING_UNMAPPED:
        lines = [
            f"서버 실행 대상 PC: {target}. 등록 기기 목록에서 대응하는 기기를 "
            "확인하지 못했습니다. 등록되지 않았다고 단정하지 마세요. 등록 기기가 "
            "여러 대라면 임의로 하나를 고르지 말고 사용자에게 작업 대상을 확인하세요. "
            f"서버가 허용하는 PC 도구: {PC_TOOL_SUMMARY}."
        ]
    else:
        return [
            "선택한 기기와 서버 실행 대상이 일치하지 않습니다. 다른 PC로 추측해 "
            "실행하지 말고 사용자에게 작업 대상을 다시 확인하세요."
        ]
    lines.append(
        "이번 호출에 도구 결과가 제공되지 않았다면 실행을 완료했다고 주장하지 마세요."
    )
    return lines


def render_pc_work_context(context: PcWorkContext) -> str:
    """Render a bounded, closed context; no owner, workspace or credential."""
    lines = [
        f"[PADIEM PC 작업 문맥 {PC_WORK_CONTEXT_VERSION}]",
        "이 문맥은 이번 요청에서 서버가 기존 Connector 기기 목록과 배포 실행 대상으로 "
        "확인한 값입니다. 문맥 자체는 실행 권한이 아니며, 실제 PC 작업의 권한·대상 "
        "확인은 도구 실행 시 서버가 다시 수행합니다.",
    ]
    lines.extend(_broker_lines(context))
    lines.extend(_connection_answer_lines(context))
    if context.selection_auto_switched:
        lines.append(
            "저장된 PC가 오프라인이라 유일하게 연결된 PC를 이번 작업 대상으로 선택했습니다."
        )
    lines.extend(_execution_lines(context))
    lines.append(
        "Google Drive와 로컬 PC 드라이브는 서로 다른 대상입니다. 실제 도구 결과 없이 "
        "드라이브·파일·PC 상태를 확인했다고 주장하지 마세요."
    )
    return "\n".join(lines)


async def _read_saved_device_selection(
    request: Any, *, owner_id: str | None, workspace_id: str | None,
) -> "SavedDeviceSelection":
    """Read the saved target preference without guessing on a failed read.

    ``none`` means the store authoritatively has no preference. ``unconfigured``
    means the feature is not composed at all. ``unavailable`` means a store
    exists but could not be read (or returned a malformed row): callers that
    can execute a PC must fail closed instead of executing on another target.
    """
    if (
        not isinstance(owner_id, str) or not owner_id
        or not isinstance(workspace_id, str) or not workspace_id
    ):
        return SavedDeviceSelection(status=SAVED_SELECTION_UNAVAILABLE)
    state = getattr(getattr(request, "app", None), "state", None)
    store = getattr(state, "claw_pc_device_selection_store", None)
    if store is None:
        return SavedDeviceSelection(status=SAVED_SELECTION_UNCONFIGURED)
    try:
        value = store.load(owner_id=owner_id, workspace_id=workspace_id)
        if inspect.isawaitable(value):
            value = await value
    except Exception:
        return SavedDeviceSelection(status=SAVED_SELECTION_UNAVAILABLE)
    if value is None:
        return SavedDeviceSelection(status=SAVED_SELECTION_NONE)
    if not is_pc_device_id(value):
        return SavedDeviceSelection(status=SAVED_SELECTION_UNAVAILABLE)
    return SavedDeviceSelection(status=SAVED_SELECTION_SELECTED, device_id=value)


async def read_saved_device_selection(
    request: Any, *, owner_id: str | None, workspace_id: str | None,
) -> SavedDeviceSelection:
    """Share only the preference read within this exact owner/workspace request."""
    key = (owner_id, workspace_id)
    cache = getattr(request, "_padiem_pc_selection_reads", None)
    if cache is None:
        cache = {}
        setattr(request, "_padiem_pc_selection_reads", cache)
    if key not in cache:
        cache[key] = await _read_saved_device_selection(
            request, owner_id=owner_id, workspace_id=workspace_id,
        )
    return cache[key]


async def load_saved_device_selection(
    request: Any, *, owner_id: str | None, workspace_id: str | None,
) -> str | None:
    """Compatibility wrapper: only an authoritative selection is returned."""
    selection = await read_saved_device_selection(
        request, owner_id=owner_id, workspace_id=workspace_id,
    )
    return selection.device_id if selection.status == SAVED_SELECTION_SELECTED else None


async def build_pc_work_context_text(
    request: Any,
    *,
    owner_id: str | None,
    workspace_id: str | None = None,
    session_id: str | None = None,
    selected_device_id: str | None = None,
) -> str:
    """Restore the request-scoped preference before rendering any new turn."""
    if owner_id and workspace_id is None:
        resolved_workspace, _ = await _resolve_owner_session(request, owner_id)
        workspace_id = resolved_workspace
    # The B62 session id is never passed as the connector scope; the connector
    # helper resolves the B54 canonical session itself.
    selection = await read_saved_device_selection(
        request, owner_id=owner_id, workspace_id=workspace_id,
    )
    if selected_device_id is None and selection.status == SAVED_SELECTION_SELECTED:
        selected_device_id = selection.device_id
    context = await resolve_pc_work_context(
        request, owner_id=owner_id, workspace_id=workspace_id,
        session_id=session_id, selected_device_id=selected_device_id,
    )
    return render_pc_work_context(replace(context, saved_selection_status=selection.status))


__all__ = [
    "PC_WORK_CONTEXT_VERSION",
    "PC_DRIVE_TOOL_ID",
    "PC_SCOPE_OWNER_UNAVAILABLE",
    "PcConnectorScope",
    "PcExecutionTarget",
    "PcWorkContext",
    "PcWorkDevice",
    "SavedDeviceSelection",
    "SAVED_SELECTION_NONE",
    "SAVED_SELECTION_SELECTED",
    "SAVED_SELECTION_UNCONFIGURED",
    "SAVED_SELECTION_UNAVAILABLE",
    "build_pc_work_context_text",
    "load_saved_device_selection",
    "read_saved_device_selection",
    "render_pc_work_context",
    "resolve_pc_connector_scope",
    "resolve_pc_work_context",
    "resolve_pc_mesh_target",
]
