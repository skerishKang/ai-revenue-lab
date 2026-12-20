"""Oracle Mesh owner request and dispatch staging."""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from padiem_ai_core.pc_gateway import is_pc_shell_job_operation
from padiem_ai_core.pc_device_identity import is_pc_device_id
from padiem_ai_core.pc_helper_attempt import shell_retry_receipt_matches

from .auth_routes import current_user_id
from .claw_connector_enrollment_routes import _verified_owner_request
from .claw_memory_routes import _resolve_memory_workspace
from .connector_account_shadow import mode_connector_read
from .control_plane_identity import IdentityBridgeError
from .history import HistoryError, HistoryForbidden
from .mcp_pc_session_receipt import SessionInputReceipt
from .pc_dispatch_ttl import dispatch_ttl_seconds, turn_bound_argument
from .pc_run_dispatch_guard import SKIPPED_TURN_ENDED, closed_expiry, run_ended
from .pc_command_scope_recovery import (
    CommandScopeRecoveryError, command_owner_scope, final_link_denial,
    missing_target_denial, owner_scope_failure, recovery_error,
    validate_established_scope, verified_command_run,
)
from .request_telemetry import emit_stage_event
from .oracle_mesh_contract import (
    EXECUTION_MODE_MESH, _COMMAND_FILE_SENTINEL, _COMMAND_PATH_RELATIVE,
    _COMMAND_ROOT_REF, _DISPATCH_TTL, _REQUEST_KEYS,
)
from .oracle_mesh_http import (
    _channel_source, _error, _invalid_body, _read_body, _ref, _response, _text_value,
)
from .oracle_mesh_pc_paths import _PC_FILES_READ_ROOT_REF, _PC_FILES_SAFE_REF
from .oracle_mesh_engine_auth import _paired_scope_without_subject
from .oracle_mesh_desktop_ops import _parse_desktop_op_text
from .oracle_mesh_source import OracleMeshReturnSource


async def oracle_mesh_read_request(request: Request) -> JSONResponse:
    """Owner intent: verify everything server-side, stage one dispatch."""
    if _channel_source(request) is None:
        return _error(503, "oracle_mesh_unconfigured")
    wire = await _read_body(request, _REQUEST_KEYS)
    if wire is None:
        return _invalid_body("read_request")
    for key in ("device_id", "run_id", "root_ref"):
        if _ref(wire.get(key)) is None:
            return _invalid_body("read_request", "ref:" + key)
    if _text_value(wire.get("path_relative")) is None:
        return _invalid_body("read_request", "path_relative")
    if wire.get("confirmed") is not True:
        return _invalid_body("read_request", "confirmed")
    return await dispatch_oracle_mesh_read_intent(request, wire)


async def _dispatch_workspace_id(request: Request, uid: str, session: Any) -> str | None:
    """The workspace one staged dispatch is written under.

    The memory shadow pointer answers first, exactly as it always has. When
    that non-authoritative local pointer is absent or stale (its session was
    rotated or expired), the canonical session this request already verified
    owns the same workspace: its tenant. This is the fallback the PC lane
    applies in ``chat_pc_drive._resolve_chat_owner``; the engine files lane
    kept hard-failing on the pointer alone, so a stale row refused every
    dispatch the authority itself had already answered for (2026-11-09).
    """
    try:
        workspace_id = await _resolve_memory_workspace(request, uid)
    except Exception:
        workspace_id = None
    if not isinstance(workspace_id, str) or not workspace_id:
        workspace_id = getattr(session, "tenant_id", None)
    return workspace_id if isinstance(workspace_id, str) and workspace_id else None


async def dispatch_oracle_mesh_read_intent(
    request: Request, wire: dict[str, Any]
) -> JSONResponse:
    session, denial = await _verified_owner_request(request)
    if denial is not None or session is None:
        return denial if denial is not None else _error(401, "canonical_session_required")
    uid = current_user_id(request)
    workspace_id = await _dispatch_workspace_id(request, uid, session)
    if not workspace_id:
        return _error(503, "oracle_mesh_workspace_unavailable")

    mesh_source = _channel_source(request)
    if mesh_source is None or mesh_source.execution_mode != EXECUTION_MODE_MESH:
        return _error(503, "oracle_mesh_unconfigured")
    identity = getattr(request.app.state, "control_plane_identity_authority", None)
    if not callable(getattr(identity, "resolve_connector_enrollment_consent_for_device", None)):
        return _error(503, "oracle_mesh_unconfigured")
    history_store = getattr(request.app.state, "history_store", None)
    if not callable(getattr(history_store, "get_claw_run", None)):
        return _error(503, "oracle_mesh_unconfigured")
    if not callable(getattr(history_store, "get_local_task_correlation", None)):
        return _error(503, "oracle_mesh_unconfigured")
    if not callable(getattr(history_store, "create_oracle_mesh_dispatch", None)):
        return _error(503, "oracle_mesh_unconfigured")

    try:
        consent = await mode_connector_read(
            identity, "consent", session_id=session.session_id, device_id=wire["device_id"],
        )
    except IdentityBridgeError as exc:
        if getattr(exc, "code", None) == "enrollment_consent_required":
            # Mesh mode deliberately does not require a native enrollment
            # consent to exist: the authenticated session scope below is the
            # account authority. A backend failure is still a failure.
            consent = None
        else:
            return _error(503, "oracle_mesh_unconfigured")
    except Exception:
        return _error(503, "oracle_mesh_unconfigured")
    if consent is not None and (
        not isinstance(consent, dict)
        or consent.get("device_id") != wire["device_id"]
        or consent.get("withdrawn_at") is not None
    ):
        # An existing consent that was withdrawn (or names another device) is
        # a hard refusal: withdrawal is still enforced.
        return _error(403, "oracle_mesh_consent_required")

    # The authenticated Identity session scope supplies the canonical account
    # and connector workspace. When a live consent exists it must agree with
    # that same scope; agreement is checked, never assumed.
    if not callable(getattr(identity, "resolve_connector_owner_scope", None)):
        return _error(503, "oracle_mesh_unconfigured")
    try:
        account_ref, connector_workspace_ref, _ = await command_owner_scope(
            request, identity=identity, session=session, owner_id=uid,
            workspace_id=workspace_id, device_id=wire["device_id"],
            stage="mesh.owner_scope",
        )
    except CommandScopeRecoveryError as exc:
        return _error(*recovery_error(str(exc)))
    if consent is not None and (
        consent.get("account_ref") != account_ref
        or consent.get("workspace_ref") != connector_workspace_ref
    ):
        return _error(403, "oracle_mesh_consent_required")

    # #4139 sovereignty authorization. There is no native PC offer on this PC,
    # so no Broker binding and no Broker-minted evidence exist yet. Execution
    # authority is therefore the pair the platform can actually verify:
    #   * the Identity authority's consent for this session/device, which is
    #     what fixes the PADIEM account and connector workspace, and
    #   * the deployment-owned ownership map, which the operator verified
    #     against the real MeshCentral node (account <-> device <-> node <-> file).
    # A Broker binding is still *checked* when one exists, but its absence is
    # not a refusal and nothing is fabricated to stand in for it.
    device_binding_ref = None
    broker_source = getattr(request.app.state, "connector_txt_read_source", None)
    if getattr(broker_source, "configured", False) is True:
        try:
            device = await broker_source.resolve_device_binding(
                account_ref=account_ref, workspace_ref=connector_workspace_ref,
                device_id=wire["device_id"],
            )
        except IdentityBridgeError as exc:
            status = exc.status_code if isinstance(exc.status_code, int) else 503
            if status == 404:
                # No binding for this PC: that is exactly the unregistered case
                # this lane exists for. It is recorded as absent, not refused,
                # and nothing is fabricated to replace it.
                device = None
            elif status == 403:
                return _error(403, "oracle_mesh_device_not_usable")
            else:
                return _error(503, "oracle_mesh_broker_unavailable")
            device = None
        except Exception:
            return _error(503, "oracle_mesh_broker_unavailable")
        if device is not None:
            if (
                not isinstance(device, dict)
                or device.get("device_id") != wire["device_id"]
                or ("account_ref" in device and device["account_ref"] != account_ref)
                or ("workspace_ref" in device and device["workspace_ref"] != connector_workspace_ref)
            ):
                return _error(403, "oracle_mesh_device_not_usable")
            device_binding_ref = device.get("binding_ref")
            if device_binding_ref is not None and (
                not isinstance(device_binding_ref, str) or not device_binding_ref
            ):
                return _error(503, "oracle_mesh_broker_unavailable")

    try:
        run_row = await history_store.get_claw_run(uid, wire["run_id"])
    except Exception:
        return _error(503, "oracle_mesh_run_unavailable")
    if (
        not isinstance(run_row, dict)
        or run_row.get("run_id") != wire["run_id"]
        or run_row.get("workspace_id") != workspace_id
        or not isinstance(run_row.get("conversation_id"), str)
        or not run_row["conversation_id"]
    ):
        return _error(404, "oracle_mesh_run_unavailable")

    target = _deployment_target_for(
        mesh_source,
        account_ref=account_ref,
        device_id=wire["device_id"],
        root_ref=wire["root_ref"],
        path_relative=wire["path_relative"],
    )
    if target is None:
        return _error(403, "oracle_mesh_ownership_unverified")
    if run_ended(run_row):
        return _closed_dispatch_response(wire, "read", device_id=wire["device_id"])

    # Correlation: bind the Broker-admitted one when it exists, otherwise mint
    # clearly server-owned refs. ``evidence_ref`` stays None when Broker has
    # admitted nothing — a server execution never borrows a broker evidence.
    try:
        bound = await history_store.get_local_task_correlation(uid, wire["run_id"])
    except Exception:
        bound = None
    broker_admitted = (
        isinstance(bound, dict)
        and all(isinstance(bound.get(name), str) and bound[name] for name in (
            "command_id", "tool_request_ref", "request_id",
            "revision_ref", "request_fingerprint",
        ))
    )
    if broker_admitted:
        cmd_id = bound["command_id"]
        tool_request_ref = bound["tool_request_ref"]
        request_id = bound["request_id"]
        revision_ref = bound["revision_ref"]
        evidence_ref = bound.get("evidence_ref")
        request_fingerprint = bound["request_fingerprint"]
    else:
        suffix = uuid.uuid4().hex
        cmd_id = f"oracle_mesh_cmd_{suffix}"
        tool_request_ref = f"oracle_mesh_tool_{suffix}"
        request_id = f"oracle_mesh_req_{suffix}"
        revision_ref = f"oracle_mesh_rev_{suffix}"
        evidence_ref = None
        request_fingerprint = hashlib.sha256(
            f"{account_ref}|{wire['device_id']}|{wire['root_ref']}|{wire['path_relative']}".encode("utf-8")
        ).hexdigest()

    link_denial = await final_link_denial(
        request, owner_id=uid, target=target, required=True,
        source=mesh_source, account_ref=account_ref, require_command_exec=False,
    )
    if link_denial is not None:
        return _error(*link_denial)

    now = datetime.now(timezone.utc)
    try:
        dispatch = await history_store.create_oracle_mesh_dispatch(
            user_id=uid,
            run_id=wire["run_id"],
            command_id=cmd_id,
            tool_request_ref=tool_request_ref,
            request_id=request_id,
            revision_ref=revision_ref,
            evidence_ref=evidence_ref,
            request_fingerprint=request_fingerprint,
            account_ref=account_ref,
            workspace_ref=connector_workspace_ref,
            device_id=wire["device_id"],
            binding_ref=device_binding_ref,
            node_ref=target["node_ref"],
            root_ref=wire["root_ref"],
            path_relative=wire["path_relative"],
            file_path=target["file_path"],
            expires_at=(now + _DISPATCH_TTL).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        )
    except HistoryForbidden:
        return _error(404, "oracle_mesh_run_unavailable")
    except HistoryError:
        return _error(409, "oracle_mesh_dispatch_refused")
    except Exception:
        return _error(503, "oracle_mesh_dispatch_unavailable")
    return _response({
        "ok": True,
        "dispatch": {
            "dispatch_id": dispatch["dispatch_id"],
            "run_id": wire["run_id"],
            "state": dispatch["state"],
            "expires_at": dispatch["expires_at"],
            "execution": "server_owned",
            "broker_acknowledged": False,
            **({"termination": dispatch["termination"]} if dispatch.get("termination") else {}),
        },
    })


async def _active_owner_link_node(
    request: Request, *, user_id: str | None, device_id: str | None,
    require_owner_row: bool = False,
) -> str | None:
    """The owner's exact active link for this PC, or ``None``.

    #6801 made the linked PC the command target. The deployment map's unpinned
    row names no PC, so a token-pinned device must travel to the linked node
    instead of the row's placeholder ref.
    """
    if not isinstance(user_id, str) or not user_id:
        return None
    if not isinstance(device_id, str) or not device_id:
        return None
    store = getattr(request.app.state, "pc_device_pairing_store", None)
    if not callable(getattr(store, "links_for_owner", None)):
        return None
    try:
        links = await store.links_for_owner(user_id=user_id)
    except Exception:
        return None
    for link in links if isinstance(links, list) else []:
        if (isinstance(link, dict) and link.get("mesh_node_id") == device_id
                and link.get("state") == "active"
                and (not require_owner_row or link.get("user_id") == user_id)):
            return device_id
    return None


async def _owner_command_target(
    request: Request, mesh_source: Any, *, account_ref: str | None,
    owner_id: str | None, device_id: str | None,
    allow_user_pairing: bool = False,
) -> dict[str, Any] | None:
    """Resolve the deployment command row, or the owner's USER-only pairing.

    The map rows in this deployment are keyed by the verified product user id,
    while the connector scope answers a different account-ref axis; the grant
    lane already falls back to the token owner (#6792). The terminal lane needs
    the same fallback, or a valid command grant reads as unverified.
    """
    target: dict[str, Any] | None = None
    tried: set[str] = set()
    for ref in (account_ref, owner_id):
        if not isinstance(ref, str) or not ref or ref in tried:
            continue
        tried.add(ref)
        target = mesh_source.command_target(account_ref=ref, device_id=device_id)
        if target is not None:
            break
    if target is None:
        # #9214: a freshly paired member has no legacy deployment-map row.
        # Permit the account-owned active pairing only on USER execution.
        # SYSTEM and desktop dispatch retain the original map requirement.
        if allow_user_pairing:
            linked = await _active_owner_link_node(
                request, user_id=owner_id, device_id=device_id,
                require_owner_row=True,
            )
            if linked is not None:
                return {"device_id": linked, "node_ref": linked}
        return None
    if target.get("device_id") is None:
        linked = await _active_owner_link_node(
            request, user_id=owner_id, device_id=device_id,
        )
        if linked is not None:
            return {**target, "device_id": linked, "node_ref": linked}
    return target


async def _command_intent_target(
    request: Request, mesh_source: Any, *, files_target: dict[str, Any] | None,
    account_ref: str, owner_id: str, device_id: str | None, user_mode: bool,
) -> dict[str, Any] | None:
    """Resolve exactly one server-verified target before command dispatch.

    A file operation already binds its own device; a USER shell may resolve
    an owner-confirmed pairing. SYSTEM retains the legacy map requirement.
    """
    if files_target is not None:
        # The files lane resolves its device once. Never retarget that grant.
        if (not isinstance(files_target, dict)
                or not isinstance(files_target.get("node_ref"), str)
                or not is_pc_device_id(files_target["node_ref"])):
            return None
        return files_target
    return await _owner_command_target(
        request, mesh_source, account_ref=account_ref,
        owner_id=owner_id, device_id=device_id,
        **({"allow_user_pairing": True} if user_mode else {}),
    )


# Process-local capability: HTTP wire values cannot select the update-control lane.
_UPDATE_CONTROL_CAPABILITY = object()


class _CommandScopeRecoveryError(Exception):
    pass


async def _command_owner_scope(
    request: Request, *, identity: Any, session: Any,
    owner_id: str, workspace_id: str, device_id: str | None,
    trusted_owner: bool, user_mode: bool, files_target: dict[str, Any] | None,
) -> tuple[str, str, bool]:
    """Resolve canonical scope, repairing only an established missing scope."""
    from .connector_account_subject import remember_connector_session
    remember_connector_session(session)
    recovered_path = False
    try:
        scope = await mode_connector_read(identity, "owner_scope", session_id=session.session_id)
    except Exception as exc:
        emit_stage_event(
            stage="mesh.command_owner_scope", outcome="error", duration_ms=0,
            code=getattr(exc, "code", None),
        )
        if not isinstance(exc, IdentityBridgeError) or exc.code != "canonical_scope_not_established":
            reason = await owner_scope_failure(
                request, owner_id=owner_id, workspace_id=workspace_id, code=getattr(exc, "code", None),
            )
            raise _CommandScopeRecoveryError(reason) from exc
        from .pc_command_scope_recovery import recover_command_scope
        recovered, failure = await recover_command_scope(
            request, owner_id=owner_id, workspace_id=workspace_id,
            device_id=device_id if device_id is not None else (
                files_target.get("node_ref") if isinstance(files_target, dict) else None
            ),
        )
        if failure is not None or recovered is None:
            raise _CommandScopeRecoveryError(failure or "unavailable")
        scope = {"account_ref": recovered.account_ref, "workspace_ref": recovered.workspace_ref}
        recovered_path = True
    account = scope.get("account_ref") if isinstance(scope, dict) else None
    workspace = scope.get("workspace_ref") if isinstance(scope, dict) else None
    if not isinstance(account, str) or not account or not isinstance(workspace, str) or not workspace:
        raise _CommandScopeRecoveryError("unavailable")
    if not recovered_path:
        failure = await validate_established_scope(
            request, owner_id=owner_id, workspace_id=workspace_id,
            account_ref=account, connector_workspace=workspace,
        )
        if failure is not None:
            raise _CommandScopeRecoveryError(failure)
    return account, workspace, recovered_path

async def _command_dispatch_correlation(
    history_store: Any, uid: str, wire: dict[str, Any], *, tool_call_ref: str | None,
    keyed_ref: str | None, retry_fingerprint: str | None,
    file_retry_fingerprint: str | None, session_input_receipt: SessionInputReceipt | None,
    account_ref: str, target: dict[str, Any], command: str,
) -> tuple[str, str, str, str, Any, str]:
    """Reuse an admitted correlation or construct one scoped to this command."""
    bound: Any = None
    if retry_fingerprint is None:
        try:
            bound = await history_store.get_local_task_correlation(uid, wire["run_id"])
        except Exception:
            pass
    broker_admitted = (
        tool_call_ref is None
        and isinstance(bound, dict)
        and all(isinstance(bound.get(name), str) and bound[name] for name in (
            "command_id", "tool_request_ref", "request_id",
            "revision_ref", "request_fingerprint",
        ))
    )
    if broker_admitted:
        cmd_id = bound["command_id"]
        tool_request_ref = bound["tool_request_ref"]
        request_id = bound["request_id"]
        revision_ref = bound["revision_ref"]
        evidence_ref = bound.get("evidence_ref")
        request_fingerprint = bound["request_fingerprint"]
    else:
        suffix = session_input_receipt.suffix if session_input_receipt is not None else uuid.uuid4().hex
        cmd_id = "oracle_mesh_cmd_" + suffix
        # A file tool call is keyed by its stable per-call reference, so the
        # same call inside one run cannot execute twice. Other lanes keep the
        # generated dispatch-scoped reference.
        tool_request_ref = keyed_ref or tool_call_ref or ("oracle_mesh_tool_" + suffix)
        request_id = "oracle_mesh_req_" + suffix
        revision_ref = "oracle_mesh_rev_" + suffix
        evidence_ref = None
        # The command is part of the correlation: a different command for the
        # same run is a different request, never a silent retarget.
        request_fingerprint = retry_fingerprint or file_retry_fingerprint or hashlib.sha256(
            (account_ref + "|" + target["node_ref"] + "|" + command).encode("utf-8")
        ).hexdigest()
    return cmd_id, tool_request_ref, request_id, revision_ref, evidence_ref, request_fingerprint


def _closed_dispatch_response(
    wire: dict[str, Any], kind: str, *, device_id: str | None = None,
    user_mode: bool | None = None,
) -> JSONResponse:
    dispatch = {
        "dispatch_id": "dsp_" + uuid.uuid4().hex,
        "run_id": wire["run_id"],
        "state": "failed",
        "termination": SKIPPED_TURN_ENDED,
        "expires_at": closed_expiry(),
        "kind": kind,
        "execution": "server_owned",
        "broker_acknowledged": False,
    }
    if device_id is not None:
        dispatch["device_id"] = device_id
    if user_mode is not None:
        dispatch["user_mode"] = user_mode
    return _response({"ok": True, "dispatch": dispatch})


def _command_dispatch_response(
    dispatch: dict[str, Any], wire: dict[str, Any], target: dict[str, Any], user_mode: bool,
) -> JSONResponse:
    return _response({
        "ok": True,
        "dispatch": {
            "dispatch_id": dispatch["dispatch_id"],
            "run_id": wire["run_id"],
            "state": dispatch["state"],
            "expires_at": dispatch["expires_at"],
            "kind": "command",
            # Echo the server-resolved target so the caller can prove the
            # signed dispatch used the same PC it named to the model.
            "device_id": target.get("device_id") or target["node_ref"],
            "execution": "server_owned",
            "broker_acknowledged": False,
            "user_mode": user_mode,
            **({"termination": dispatch["termination"]} if dispatch.get("termination") else {}),
        },
    })


async def dispatch_oracle_mesh_command_intent(
    request: Request, *, command: str, wire: dict[str, Any],
    trusted_owner: tuple[Any, str, str] | None = None,
    tool_call_ref: str | None = None,
    files_target: dict[str, Any] | None = None,
    background: bool = False,
    job_operation: dict[str, Any] | None = None,
    ttl_seconds: int | None = None,
    user_mode: bool = False,
    read_only: bool = False,
    share_roots: list[str] | None = None,
    helper_update_control: bool = False,
    update_control_capability=None,
    maintenance_before_write=None,
    updater_self_heal: bool = False,
    shell_retry_fingerprint: str | None = None,
    file_retry_fingerprint: str | None = None,
    shell_input: bool = False,
    session_input_receipt: SessionInputReceipt | None = None,
) -> JSONResponse:
    """Owner intent for ONE terminal command on the pinned management PC.

    #4139: the terminal lane verifies ownership and a command_exec grant.
    #5573: file targets come only from the already verified PC link.
    """
    from .oracle_mesh_file_receipts import command_file_receipt_reference
    try:
        keyed_ref = command_file_receipt_reference(
            wire, tool_call_ref, file_retry_fingerprint,
            trusted_owner=trusted_owner, files_target=files_target,
            shell_retry_fingerprint=shell_retry_fingerprint,
            session_input_receipt=session_input_receipt, shell_input=shell_input,
        )
    except (KeyError, ValueError):
        return _error(422, "oracle_mesh_file_call_invalid")
    if shell_input and (trusted_owner is None or not background or read_only
                        or not is_pc_shell_job_operation(job_operation) or not ttl_seconds):
        return _error(422, "oracle_mesh_command_invalid")
    if shell_retry_fingerprint is not None and (
        trusted_owner is None or not background or read_only
        or (job_operation is not None and not is_pc_shell_job_operation(job_operation))
        or tool_call_ref is not None or not isinstance(shell_retry_fingerprint, str)
        or len(shell_retry_fingerprint) != 64
        or any(char not in "0123456789abcdef" for char in shell_retry_fingerprint)
    ):
        return _error(422, "oracle_mesh_command_invalid")
    if session_input_receipt is not None and (
        trusted_owner is None or not user_mode or background or read_only
        or job_operation is not None or tool_call_ref is not None
        or shell_input or shell_retry_fingerprint is not None or session_input_receipt.fingerprint is None
        or wire.get("run_id") != session_input_receipt.run_id
    ):
        return _error(422, "oracle_mesh_command_invalid")
    retry_fingerprint = (session_input_receipt.fingerprint
                         if session_input_receipt is not None else shell_retry_fingerprint)
    if trusted_owner is None:
        session, denial = await _verified_owner_request(request)
        if denial is not None or session is None:
            return denial if denial is not None else _error(401, "canonical_session_required")
        uid = current_user_id(request)
        workspace_id = await _dispatch_workspace_id(request, uid, session)
    else:
        session, uid, workspace_id = trusted_owner
        if not uid or not workspace_id or not getattr(session, "tenant_id", None):
            return _error(401, "canonical_session_required")
    if not workspace_id:
        return _error(503, "oracle_mesh_workspace_unavailable")

    mesh_source = _channel_source(request)
    if mesh_source is None or mesh_source.execution_mode != EXECUTION_MODE_MESH:
        return _error(503, "oracle_mesh_unconfigured")
    identity = getattr(request.app.state, "control_plane_identity_authority", None)
    history_store = getattr(request.app.state, "history_store", None)
    for method in ("get_claw_run", "get_local_task_correlation", "create_oracle_mesh_dispatch"):
        if not callable(getattr(history_store, method, None)):
            return _error(503, "oracle_mesh_unconfigured")
    if not callable(getattr(identity, "resolve_connector_owner_scope", None)):
        return _error(503, "oracle_mesh_unconfigured")

    if not uid:
        return _error(401, "canonical_session_required")
    selected = wire.get("device_id")
    if selected is not None and (not isinstance(selected, str) or not selected):
        return _error(422, "oracle_mesh_device_invalid")
    if not isinstance(command, str) or not command.strip():
        return _error(422, "oracle_mesh_command_invalid")
    if ttl_seconds is not None and (
            not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool)
            or not 1 <= ttl_seconds <= 3600):
        return _error(422, "oracle_mesh_ttl_invalid")

    run_row, run_denial = await verified_command_run(
        history_store, owner_id=uid, workspace_id=workspace_id, run_id=wire["run_id"],
    )
    if run_denial is not None:
        return _error(*run_denial)

    from .pc_helper_update_routes import is_control_command
    update_maintenance = update_control_capability is _UPDATE_CONTROL_CAPABILITY
    if update_control_capability is not None and not update_maintenance:
        return _error(403, "oracle_mesh_command_unverified")
    if update_maintenance and (
        trusted_owner is None or user_mode is not True or not helper_update_control
        or wire.get("confirmed") is not True or not is_control_command(command)
        or not isinstance(files_target, dict) or files_target.get("node_ref") != selected
        or files_target.get("device_id", selected) != selected
        or background or read_only or job_operation is not None or tool_call_ref is not None
        or ttl_seconds is not None or maintenance_before_write is not None or updater_self_heal
        or share_roots is not None or shell_input or retry_fingerprint is not None
        or file_retry_fingerprint is not None
    ):
        return _error(403, "oracle_mesh_command_unverified")

    # Only the server's scheduled maintenance caller supplies this live
    # authority recheck; user commands must still pass the strict cross-check.
    maintenance = (trusted_owner is not None and not user_mode
                   and callable(maintenance_before_write))
    if maintenance or update_maintenance:
        try:
            scope = await mode_connector_read(identity, "owner_scope", session_id=session.session_id)
        except Exception:
            scope = None
        if (not isinstance(scope, dict) or not scope.get("account_ref")
                or not scope.get("workspace_ref")):
            scope = await _paired_scope_without_subject(
                request, owner_id=uid, workspace_id=workspace_id, device_id=selected,
                allowed=isinstance(files_target, dict) and files_target.get("node_ref") == selected,
            )
        account_ref = scope.get("account_ref") if isinstance(scope, dict) else None
        connector_workspace_ref = scope.get("workspace_ref") if isinstance(scope, dict) else None
        if not isinstance(account_ref, str) or not account_ref or not isinstance(connector_workspace_ref, str) or not connector_workspace_ref:
            return _error(503, "oracle_mesh_device_directory_unavailable")
        recovered_path = False
    else:
        try:
            account_ref, connector_workspace_ref, recovered_path = await _command_owner_scope(
                request, identity=identity, session=session, owner_id=uid,
                workspace_id=workspace_id, device_id=selected,
                trusted_owner=trusted_owner is not None, user_mode=user_mode,
                files_target=files_target,
            )
        except _CommandScopeRecoveryError as exc:
            return _error(*recovery_error(str(exc)))

    target = await _command_intent_target(
        request, mesh_source, files_target=files_target, account_ref=account_ref,
        owner_id=uid, device_id=selected, user_mode=user_mode,
    )
    if target is None:
        return _error(*(await missing_target_denial(
            request, owner_id=uid, device_id=selected, recovered=recovered_path,
        )))
    if run_ended(run_row) and retry_fingerprint is None:
        return _closed_dispatch_response(
            wire, "command", device_id=target.get("device_id") or target["node_ref"],
            user_mode=user_mode)

    from .pc_helper_update_routes import command_update_denial
    fixed_install = False
    # #9496: the updater self-heal lane may run on a PC that is not a managed PC. It carries the
    # fixed updater refresh and nothing else, and only together with its own re-check.
    if updater_self_heal and (not callable(maintenance_before_write) or files_target is None):
        return _error(403, "oracle_mesh_command_unverified")
    if maintenance_before_write is not None:
        from .pc_helper_registration import is_fixed_system_refresh_command
        from .pc_helper_install import is_fixed_system_install_command
        from .pc_helper_version_routes import helper_manifest
        fixed_install = not updater_self_heal and is_fixed_system_install_command(
            command, manifest=helper_manifest(request.app.state), user_mode=user_mode)
        if (not callable(maintenance_before_write) or trusted_owner is None
                or user_mode is not False or background or read_only or helper_update_control
                or ttl_seconds != 300 or wire.get("confirmed") is not True
                or not (fixed_install or is_fixed_system_refresh_command(command, user_mode=user_mode))):
            return _error(403, "oracle_mesh_command_unverified")
    update_denial = None if fixed_install else await command_update_denial(
        request.app.state, device_id=target.get("device_id") or target["node_ref"],
        command=command, user_mode=user_mode, helper_update_control=helper_update_control,
        now=datetime.now(timezone.utc),
    )
    if update_denial is not None:
        return _error(*update_denial)

    (
        cmd_id, tool_request_ref, request_id, revision_ref, evidence_ref, request_fingerprint,
    ) = await _command_dispatch_correlation(
        history_store, uid, wire, tool_call_ref=tool_call_ref, keyed_ref=keyed_ref,
        retry_fingerprint=retry_fingerprint, file_retry_fingerprint=file_retry_fingerprint,
        session_input_receipt=session_input_receipt, account_ref=account_ref,
        target=target, command=command,
    )

    if ttl_seconds is None:
        ttl_seconds = dispatch_ttl_seconds(run_row)
    from .oracle_mesh_shell_input import discard_shell_input, stage_shell_input
    from .queue_store_proxy import QueueUnavailable
    staged_input = None
    if shell_input:
        try:
            staged_input = await stage_shell_input(
                request, material=command, owner=uid, run_id=wire["run_id"],
                device_id=target.get("device_id") or target["node_ref"],
                user_mode=user_mode,
            )
        except QueueUnavailable as exc:
            if exc.status_code == 413:
                return _error(413, "pc_shell_input_queue_body_too_large")
            return _error(503, "pc_shell_input_unavailable")
        except (TypeError, ValueError):
            return _error(422, "oracle_mesh_command_invalid")
        if staged_input is None:
            return _error(503, "pc_shell_input_unavailable")
        command = staged_input.marker()
    now = datetime.now(timezone.utc)
    try:
        link_denial = await final_link_denial(
            request, owner_id=uid, target=target, required=not maintenance, source=mesh_source, account_ref=account_ref,
        )
        if link_denial is not None:
            if staged_input is not None:
                await discard_shell_input(request, staged_input)
            return _error(*link_denial)
        # Recheck the execution authority last, immediately before row creation.
        if maintenance_before_write is not None and await maintenance_before_write() is not True:
            return _error(403, "oracle_mesh_command_unverified")
        dispatch = await history_store.create_oracle_mesh_dispatch(
            user_id=uid,
            run_id=wire["run_id"],
            command_id=cmd_id,
            tool_request_ref=tool_request_ref,
            request_id=request_id,
            revision_ref=revision_ref,
            evidence_ref=evidence_ref,
            request_fingerprint=request_fingerprint,
            account_ref=account_ref,
            workspace_ref=connector_workspace_ref,
            device_id=target.get("device_id") or target["node_ref"],
            binding_ref=None,
            node_ref=target["node_ref"],
            root_ref=_COMMAND_ROOT_REF,
            path_relative=_COMMAND_PATH_RELATIVE,
            file_path=_COMMAND_FILE_SENTINEL,
            expires_at=(now + (_DISPATCH_TTL if ttl_seconds is None
                               else timedelta(seconds=ttl_seconds))).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            kind="command",
            command_text=command,
            tool_call_ref=None if keyed_ref else tool_call_ref,
            read_only=read_only,
            **({"share_roots": share_roots} if share_roots else {}),
            **({"background": background, "job_operation": job_operation}
               if background or job_operation is not None else {}),
            **turn_bound_argument(history_store),
            user_mode=user_mode,
            **({"retain_shell_receipt": True} if retry_fingerprint is not None else {}),
            **({"retain_file_receipt": True} if keyed_ref else {}),
        )
    except HistoryForbidden:
        if staged_input is not None:
            await discard_shell_input(request, staged_input)
        return _error(404, "oracle_mesh_run_unavailable")
    except HistoryError as exc:
        if staged_input is not None:
            await discard_shell_input(request, staged_input)
        if str(exc) == "pc_file_retry_conflict":
            return _error(409, "pc_file_retry_conflict")
        if str(exc) == "oracle mesh dispatch row exceeds the storage row bound":
            # The command text is a bound parameter, so the limit that binds it
            # is D1's documented 2,000,000-byte row ceiling, checked on the row
            # it is written into. Named here so a huge command reads as too
            # large rather than as a refused dispatch.
            return _error(413, "oracle_mesh_dispatch_too_large")
        if str(exc) == "oracle mesh command execution is uncertain":
            # #4139: the command may already have run. A second execution is
            # never attempted; the state is reported as uncertain instead.
            return _error(409, "oracle_mesh_command_uncertain")
        return _error(409, "oracle_mesh_dispatch_refused")
    except Exception as exc:
        # #9098: a programming error (e.g. an unexpected keyword on the store
        # call) must not silently read as "PC unavailable". Log the exception
        # kind only — never its message or any value — and keep the response.
        logging.getLogger(__name__).warning(json.dumps(
            {"event": "oracle_mesh_dispatch", "stage": "create",
             "exception": type(exc).__name__},
            separators=(",", ":")))
        return _error(503, "oracle_mesh_dispatch_unavailable")
    if dispatch.get("state") == "failed" and dispatch.get("termination") == SKIPPED_TURN_ENDED:
        if staged_input is not None:
            await discard_shell_input(request, staged_input)
        return _command_dispatch_response(dispatch, wire, target, user_mode)
    if staged_input is not None and dispatch.get("command_text", command) != command:
        await discard_shell_input(request, staged_input)
    if retry_fingerprint is not None and not shell_retry_receipt_matches(
        dispatch, request_fingerprint=retry_fingerprint, account_ref=account_ref,
        workspace_ref=connector_workspace_ref, device_id=target.get("device_id") or target["node_ref"],
        user_mode=user_mode,
    ):
        return _error(409, "pc_session_input_retry_conflict" if session_input_receipt is not None
                      else "pc_shell_retry_conflict")
    return _command_dispatch_response(dispatch, wire, target, user_mode)


async def dispatch_oracle_mesh_file_read_intent(
    request: Request, *, wire: dict[str, Any],
    trusted_owner: tuple[Any, str, str],
    tool_call_ref: str,
    target: dict[str, Any],
    root: str,
    relative: str,
    background: bool = False,
    job_operation: dict[str, Any] | None = None,
    user_mode: bool = False,
    ttl_seconds: int | None = None,
    file_retry_fingerprint: str | None = None,
) -> JSONResponse:
    """Stage ONE PC-files read on the existing kind="read" Mesh lane.

    #5015: the Engine has already resolved the canonical owner, workspace and
    deployment target (the same target the list call used). This function
    reuses the command lane's authority checks and dispatch correlation, then
    stages a read row instead of a shell command. It does not open a browser
    session, does not accept a command, and does not add a second store: the
    existing executor reads the file with ``meshctrl.js download`` and the
    existing result route pins/stores the verified bytes.
    """
    keyed_ref = None
    if file_retry_fingerprint is not None:
        from padiem_ai_core.pc_file_receipts import keyed_file_reference

        try:
            keyed_ref = keyed_file_reference(wire["run_id"], tool_call_ref, file_retry_fingerprint)
        except (KeyError, ValueError):
            return _error(422, "oracle_mesh_file_call_invalid")
    session, uid, workspace_id = trusted_owner
    if (
        not uid or not workspace_id
        or not getattr(session, "tenant_id", None)
    ):
        return _error(401, "canonical_session_required")

    mesh_source = _channel_source(request)
    if mesh_source is None or mesh_source.execution_mode != EXECUTION_MODE_MESH:
        return _error(503, "oracle_mesh_unconfigured")
    identity = getattr(request.app.state, "control_plane_identity_authority", None)
    history_store = getattr(request.app.state, "history_store", None)
    for method in (
        "get_claw_run", "get_local_task_correlation", "create_oracle_mesh_dispatch",
    ):
        if not callable(getattr(history_store, method, None)):
            return _error(503, "oracle_mesh_unconfigured")
    if not callable(getattr(identity, "resolve_connector_owner_scope", None)):
        return _error(503, "oracle_mesh_unconfigured")

    selected = wire.get("device_id")
    if selected is not None and (not isinstance(selected, str) or not selected):
        return _error(422, "oracle_mesh_device_invalid")
    if (
        not isinstance(tool_call_ref, str)
        or _PC_FILES_SAFE_REF.fullmatch(tool_call_ref) is None
        or not isinstance(root, str) or not root
        or not isinstance(relative, str) or not relative
        or not isinstance(target, dict)
        or not isinstance(target.get("node_ref"), str) or not target["node_ref"]
    ):
        return _error(422, "oracle_mesh_file_call_invalid")

    try:
        account_ref, connector_workspace_ref, _ = await command_owner_scope(
            request, identity=identity, session=session, owner_id=uid,
            workspace_id=workspace_id, device_id=selected, files_target=target,
            stage="mesh.files_owner_scope",
        )
    except CommandScopeRecoveryError as exc:
        return _error(*recovery_error(str(exc)))

    try:
        run_row = await history_store.get_claw_run(uid, wire["run_id"])
    except Exception:
        return _error(503, "oracle_mesh_run_unavailable")
    if (
        not isinstance(run_row, dict)
        or run_row.get("run_id") != wire["run_id"]
        or run_row.get("workspace_id") != workspace_id
        or not isinstance(run_row.get("conversation_id"), str)
        or not run_row["conversation_id"]
    ):
        return _error(404, "oracle_mesh_run_unavailable")

    node_ref = target["node_ref"]
    device_id = target.get("device_id") or node_ref
    if not isinstance(device_id, str) or not device_id:
        return _error(422, "oracle_mesh_file_call_invalid")
    if run_ended(run_row) and keyed_ref is None:
        return _closed_dispatch_response(wire, "read", device_id=device_id)
    # The target row supplies the approved root; the relative path is the
    # caller's already-validated file inside that root. The command lane uses
    # the same root + relative shape, so a read cannot target another folder.
    file_path = root + "/" + relative

    # #5015: the Engine file tools are per-call correlated. A broker-admitted
    # legacy correlation belongs to the run's single-command lane and is never
    # borrowed here; the tool call reference is the exact correlation key.
    suffix = uuid.uuid4().hex
    cmd_id = "oracle_mesh_cmd_" + suffix
    request_id = "oracle_mesh_req_" + suffix
    revision_ref = "oracle_mesh_rev_" + suffix
    evidence_ref = None
    # The read target is part of the correlation: a different file for the same
    # tool call is a different request, never a silent retarget.
    request_fingerprint = file_retry_fingerprint or hashlib.sha256(
        (
            account_ref + "|" + node_ref + "|read|" + file_path
        ).encode("utf-8")
    ).hexdigest()

    if ttl_seconds is None:
        ttl_seconds = dispatch_ttl_seconds(run_row)
    link_denial = await final_link_denial(
        request, owner_id=uid, target=target, required=True,
        source=mesh_source, account_ref=account_ref, require_command_exec=False,
    )
    if link_denial is not None:
        return _error(*link_denial)
    now = datetime.now(timezone.utc)
    try:
        dispatch = await history_store.create_oracle_mesh_dispatch(
            user_id=uid,
            run_id=wire["run_id"],
            command_id=cmd_id,
            tool_request_ref=keyed_ref or tool_call_ref,
            request_id=request_id,
            revision_ref=revision_ref,
            evidence_ref=evidence_ref,
            request_fingerprint=request_fingerprint,
            account_ref=account_ref,
            workspace_ref=connector_workspace_ref,
            device_id=device_id,
            binding_ref=None,
            node_ref=node_ref,
            root_ref=_PC_FILES_READ_ROOT_REF,
            path_relative=relative,
            file_path=file_path,
            expires_at=(now + (_DISPATCH_TTL if ttl_seconds is None
                               else timedelta(seconds=ttl_seconds))).isoformat(
                timespec="milliseconds",
            ).replace("+00:00", "Z"),
            kind="read",
            tool_call_ref=None if keyed_ref else tool_call_ref,
            read_only=True,
            **({"background": True, "job_operation": job_operation} if background else {}),
            **turn_bound_argument(history_store),
            **({"retain_file_receipt": True} if keyed_ref else {}),
            user_mode=user_mode,
        )
    except HistoryForbidden:
        return _error(404, "oracle_mesh_run_unavailable")
    except HistoryError as exc:
        if str(exc) == "pc_file_retry_conflict":
            return _error(409, "pc_file_retry_conflict")
        if str(exc) == "oracle mesh dispatch row exceeds the storage row bound":
            return _error(413, "oracle_mesh_dispatch_too_large")
        if str(exc) == "oracle mesh command execution is uncertain":
            # A read has no PC mutation, but the existing dispatch guard still
            # owns the decision. It is surfaced, never retried in disguise.
            return _error(409, "oracle_mesh_command_uncertain")
        return _error(409, "oracle_mesh_dispatch_refused")
    except Exception:
        return _error(503, "oracle_mesh_dispatch_unavailable")
    return _response({
        "ok": True,
        "dispatch": {
            "dispatch_id": dispatch["dispatch_id"],
            "run_id": wire["run_id"],
            "state": dispatch["state"],
            "expires_at": dispatch["expires_at"],
            "kind": "read",
            "device_id": device_id,
            "execution": "server_owned",
            "broker_acknowledged": False,
            **({"termination": dispatch["termination"]} if dispatch.get("termination") else {}),
        },
    })

async def dispatch_oracle_mesh_desktop_intent(
    request: Request, *, desktop_op: str, wire: dict[str, Any],
    trusted_owner: tuple[Any, str, str] | None = None,
    tool_call_ref: str | None = None,
) -> JSONResponse:
    """Owner intent for ONE desktop observation or input on the pinned PC.

    #4139 desktop lane. Every authority check of the command lane is reused
    (verified owner session, canonical account scope, origin run, deployment
    ownership through the SAME ``command_exec`` grant — a desktop input
    drives the pinned PC exactly like a command does, so a TXT read grant is
    never enough), and the op travels inside the dispatch itself. Two things
    are deliberately different:

    * no file/root/path is accepted from the browser, so this route cannot
      retarget the read lane's file authority;
    * the op grammar is closed (capture/type/keys/click): anything else is
      refused here, and the executor re-verifies before the PC acts.

    ``tool_call_ref`` is the per-call dispatch scope the model-driven loop
    needs: one run holds one dispatch per step instead of one dispatch in
    total, and a re-sent step still correlates to its own row and is refused
    rather than executed a second time.
    """
    if trusted_owner is None:
        session, denial = await _verified_owner_request(request)
        if denial is not None or session is None:
            return denial if denial is not None else _error(401, "canonical_session_required")
        uid = current_user_id(request)
        workspace_id = await _dispatch_workspace_id(request, uid, session)
    else:
        session, uid, workspace_id = trusted_owner
        if not uid or not workspace_id or not getattr(session, "tenant_id", None):
            return _error(401, "canonical_session_required")
    if not workspace_id:
        return _error(503, "oracle_mesh_workspace_unavailable")

    mesh_source = _channel_source(request)
    if mesh_source is None or mesh_source.execution_mode != EXECUTION_MODE_MESH:
        return _error(503, "oracle_mesh_unconfigured")
    identity = getattr(request.app.state, "control_plane_identity_authority", None)
    history_store = getattr(request.app.state, "history_store", None)
    for method in ("get_claw_run", "get_local_task_correlation", "create_oracle_mesh_dispatch"):
        if not callable(getattr(history_store, method, None)):
            return _error(503, "oracle_mesh_unconfigured")
    if not callable(getattr(identity, "resolve_connector_owner_scope", None)):
        return _error(503, "oracle_mesh_unconfigured")

    selected = wire.get("device_id")
    if selected is not None and (not isinstance(selected, str) or not selected):
        return _error(422, "oracle_mesh_device_invalid")
    parsed = _parse_desktop_op_text(desktop_op)
    if parsed is None:
        return _error(422, "oracle_mesh_desktop_op_invalid")
    op, arg = parsed
    canonical_op = "desktop:" + op + ("" if arg is None else "\n" + arg)

    try:
        account_ref, connector_workspace_ref, _ = await command_owner_scope(
            request, identity=identity, session=session, owner_id=uid,
            workspace_id=workspace_id, device_id=selected,
            stage="mesh.desktop_owner_scope",
        )
    except CommandScopeRecoveryError as exc:
        return _error(*recovery_error(str(exc)))

    try:
        run_row = await history_store.get_claw_run(uid, wire["run_id"])
    except Exception:
        return _error(503, "oracle_mesh_run_unavailable")
    if (
        not isinstance(run_row, dict)
        or run_row.get("run_id") != wire["run_id"]
        or run_row.get("workspace_id") != workspace_id
        or not isinstance(run_row.get("conversation_id"), str)
        or not run_row["conversation_id"]
    ):
        return _error(404, "oracle_mesh_run_unavailable")
    # #6460 step 3 — an owner's 그만 is authoritative: no new PC action is
    # dispatched for a run that was stopped, however late the request arrives.
    if run_row.get("status") == "cancelled":
        return _error(409, "oracle_mesh_run_stopped")
    if run_ended(run_row):
        return _closed_dispatch_response(wire, "desktop")

    target = await _owner_command_target(
        request, mesh_source, account_ref=account_ref,
        owner_id=uid, device_id=selected,
    )
    if target is None:
        return _error(403, "oracle_mesh_command_unverified")

    try:
        bound = await history_store.get_local_task_correlation(uid, wire["run_id"])
    except Exception:
        bound = None
    broker_admitted = (
        isinstance(bound, dict)
        and all(isinstance(bound.get(name), str) and bound[name] for name in (
            "command_id", "tool_request_ref", "request_id",
            "revision_ref", "request_fingerprint",
        ))
    )
    if broker_admitted:
        cmd_id = bound["command_id"]
        tool_request_ref = bound["tool_request_ref"]
        request_id = bound["request_id"]
        revision_ref = bound["revision_ref"]
        evidence_ref = bound.get("evidence_ref")
        request_fingerprint = bound["request_fingerprint"]
    else:
        suffix = uuid.uuid4().hex
        cmd_id = "oracle_mesh_cmd_" + suffix
        # A loop step's own call reference is its correlation: the same step
        # re-sent finds its row instead of staging a second execution.
        tool_request_ref = tool_call_ref or ("oracle_mesh_tool_" + suffix)
        request_id = "oracle_mesh_req_" + suffix
        revision_ref = "oracle_mesh_rev_" + suffix
        evidence_ref = None
        # The op is part of the correlation: a different op for the same run
        # is a different request, never a silent retarget.
        request_fingerprint = hashlib.sha256(
            (account_ref + "|" + target["node_ref"] + "|" + canonical_op).encode("utf-8")
        ).hexdigest()

    link_denial = await final_link_denial(
        request, owner_id=uid, target=target, required=True,
        source=mesh_source, account_ref=account_ref,
    )
    if link_denial is not None:
        return _error(*link_denial)
    now = datetime.now(timezone.utc)
    try:
        dispatch = await history_store.create_oracle_mesh_dispatch(
            user_id=uid,
            run_id=wire["run_id"],
            command_id=cmd_id,
            tool_request_ref=tool_request_ref,
            request_id=request_id,
            revision_ref=revision_ref,
            evidence_ref=evidence_ref,
            request_fingerprint=request_fingerprint,
            account_ref=account_ref,
            workspace_ref=connector_workspace_ref,
            device_id=target.get("device_id") or target["node_ref"],
            binding_ref=None,
            node_ref=target["node_ref"],
            root_ref=_COMMAND_ROOT_REF,
            path_relative=_COMMAND_PATH_RELATIVE,
            file_path=_COMMAND_FILE_SENTINEL,
            expires_at=(now + _DISPATCH_TTL).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            kind="desktop",
            command_text=canonical_op,
            tool_call_ref=tool_call_ref,
            read_only=False,
        )
    except HistoryForbidden:
        return _error(404, "oracle_mesh_run_unavailable")
    except HistoryError as exc:
        if str(exc) == "oracle mesh dispatch row exceeds the storage row bound":
            return _error(413, "oracle_mesh_dispatch_too_large")
        if str(exc) == "oracle mesh command execution is uncertain":
            # A desktop input may already have mutated the PC. A second
            # execution is never attempted; the state is reported instead.
            return _error(409, "oracle_mesh_command_uncertain")
        return _error(409, "oracle_mesh_dispatch_refused")
    except Exception:
        return _error(503, "oracle_mesh_dispatch_unavailable")
    return _response({
        "ok": True,
        "dispatch": {
            "dispatch_id": dispatch["dispatch_id"],
            "run_id": wire["run_id"],
            "state": dispatch["state"],
            "expires_at": dispatch["expires_at"],
            "kind": "desktop",
            "execution": "server_owned",
            "broker_acknowledged": False,
            **({"termination": dispatch["termination"]} if dispatch.get("termination") else {}),
        },
    })


def _deployment_target_for(
    source: OracleMeshReturnSource, *, account_ref: str, device_id: str,
    root_ref: str, path_relative: str,
) -> dict[str, Any] | None:
    """The single deployment row owning this (account, device, file).

    The Mesh node is server-derived from the deployment map: the browser
    names the logical file (root/path) but never the node or the Windows
    path. Exactly one row must pin this verified account for this file; the
    device pin stays optional and an unpinned row contributes its Mesh node
    as the canonical device identity (the resolver already substituted it on
    the wire).
    """
    matches = [
        row for row in source._rows
        if row["account_ref"] == account_ref
        and (row.get("device_id") is None
             or row["device_id"] == device_id
             or row["node_ref"] == device_id)
        and row["root_ref"] == root_ref
        and row["path_relative"] == path_relative
    ]
    return dict(matches[0]) if len(matches) == 1 else None
