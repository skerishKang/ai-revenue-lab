"""Administrator-triggered, release-pinned updater maintenance; no free command input."""
from __future__ import annotations

import json
import logging
import os
import uuid

from starlette.responses import JSONResponse
from .auth_routes import current_user_id
from .central_model_control_routes import _central_admin
from .connector_account_subject import maintenance_owner_context
from .mcp_gateway_execution import _pc_system_mode_allowed
from .mcp_gateway_shell import _read_original
from .pc_device_pairing_routes import _body, _now
from .pc_file_exchange_routes import _dispatch_target, _stage_run
from .pc_helper_registration import (RETRYABLE_FAILURES, SOURCE_SHA256, command_finished, parse_receipt,
                                     plan_registration, registration_command)
from .oracle_mesh_read_return_routes import _dispatch_workspace_id, dispatch_oracle_mesh_command_intent
from .swallowed_failure_log import log_swallowed_failure

PATH = "/api/admin/ops-pc-versions/refresh-updaters"
_LOG = logging.getLogger(__name__)


def _denial_code(denial):
    """The closed error code a refusal carries, never a device or account value."""
    try:
        body = json.loads(denial.body)
        code = (body.get("error") or {}).get("code") if isinstance(body, dict) else None
    except Exception:
        code = None
    return code if isinstance(code, str) and code else "dispatch_denied"


def _response(body, status=200):
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


async def _receipt_view(request, receipt):
    if receipt.get("reason"):
        return {"action": "failed", "reason": receipt["reason"]}
    if not receipt.get("dispatch_id"):
        return {"action": "failed", "reason": "dispatch_unconfirmed"}
    history = request.app.state.history_store
    owner, job = receipt["actor_user_id"], receipt["dispatch_id"]
    try:
        dispatch = await history.get_oracle_mesh_dispatch_for_owner(user_id=owner, dispatch_id=job)
        if not isinstance(dispatch, dict):
            raise ValueError("missing dispatch")
        if dispatch.get("state") in {"pending", "received"}:
            return {"action": "queued", "reason": "awaiting_receipt"}
        if not command_finished(dispatch):
            return {"action": "failed", "reason": "dispatch_failed"}
        run = await history.get_claw_run(owner, dispatch["run_id"])
        text = await _read_original(request, uid=owner, dispatch=dispatch, run_row=run)
        return parse_receipt(text)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_helper_registration_routes", stage="receipt_view", exc=exc)
        return {"action": "failed", "reason": "receipt_unverified"}


async def registration_view(request, *, device, row, now, allowed=None):
    """Only the bounded outcome is projected; no run text or actor identifiers."""
    if allowed is None:
        allowed = await _pc_system_mode_allowed(request, uid=current_user_id(request), device_id=device)
    plan = plan_registration(row, system_allowed=allowed, now=now)
    if plan["reason"] == "system_denied":
        # Not a managed PC: the manual and managed lanes never act on it. Only the #9496 self-heal
        # lane does, and while its switch is off the column keeps saying the PC is left out.
        from .pc_updater_self_heal import self_heal_view

        healed = await self_heal_view(request, device=device, row=row, env=os.environ)
        return plan if healed is None else healed
    if plan["action"] in ("reinstall_required", "install"):
        # No refresh receipt can exist for a PC that has nothing to refresh; an
        # install (#8359 F6) is reported as the plan and never executed here.
        return plan
    store = request.app.state.mesh_device_drive_store
    receipt = await store.load_updater_registration(device_id=device, sha256=SOURCE_SHA256)
    if not receipt:
        return plan
    outcome = await _receipt_view(request, receipt)
    # An attempt that ended in a definite failure no longer blocks this release for this PC: when the PC's
    # report still says the updater needs registering, the administrator may try again (one new attempt).
    # An attempt that is still running, or whose result is not known, is shown as it is and never sent again.
    if (plan["action"] == "refresh" and outcome.get("action") == "failed"
            and outcome.get("reason") in RETRYABLE_FAILURES):
        return {"action": "refresh", "reason": "retry_after_failure", "previous": outcome["reason"]}
    return outcome


async def _execute(request, *, owner, device, link, plan, now):
    """Carry out the plan's own verdict; never turn a dispatch problem into an install verdict.

    The PC's state was decided once, by ``plan_registration``, and the preview shows that
    same verdict. A refusal that belongs to this attempt (the PC is no longer managed, or
    the Mesh target cannot be proved) is a failure with its own reason: the helper and the
    updater are still there, so reporting ``reinstall_required`` here would contradict the
    preview and tell the operator to reinstall a PC whose only defect is an old pinned
    updater source.
    """
    state = request.app.state
    session, uid, workspace = owner
    store = state.mesh_device_drive_store
    if link is None or not await _pc_system_mode_allowed(request, uid=uid, device_id=device):
        return {"action": "failed", "reason": "system_denied"}
    # The canonical owner behind this write was proved by maintenance_owner_context;
    # hand that proof to the target check so a link-only managed PC (one the
    # deployment ownership map does not name) is not refused as unverified.
    target, denial = await _dispatch_target(
        request, session=session, uid=uid, link=link, owner_ref=uid)
    if denial is not None:
        # #9550: the exact refusal (403 target/verification, 503 directory) is what an
        # operator needs; the log keeps only the status and the closed code.
        _LOG.warning("pc_updater_dispatch_denied status=%s code=%s",
                     getattr(denial, "status_code", None), _denial_code(denial))
        return {"action": "failed", "reason": "dispatch_denied"}
    # A release/device UNIQUE key prevents multiple dispatches, including when
    # a browser retries the POST. An ambiguous dispatch is never retried blindly.
    attempt = uuid.uuid4().hex
    args = {"device_id": device, "sha256": SOURCE_SHA256, "attempt_id": attempt}
    if plan.get("reason") == "retry_after_failure":
        # The earlier attempt ended in a failure the PC reported: close its row, so the one-attempt-per-release
        # guard hands the release to this attempt (and to nobody else: a second press finds this one open).
        old = await store.load_updater_registration(device_id=device, sha256=SOURCE_SHA256)
        if old and old.get("reason") is None:
            await store.record_updater_registration(
                device_id=device, sha256=SOURCE_SHA256, attempt_id=old["attempt_id"],
                reason=plan["previous"] if plan.get("previous") in RETRYABLE_FAILURES else "registration_failed")
    if not await store.reserve_updater_registration(**args, actor=uid, now=now):
        return await registration_view(request, device=device, row=None, now=now, allowed=True)
    try:
        run = await _stage_run(request, uid=uid, workspace_id=workspace, note="PC updater registration")
        if isinstance(run, JSONResponse):
            raise ValueError("run refused")
    except Exception:
        # Dispatch has not been called, so no command row can have been written.
        await store.record_updater_registration(**args, reason="dispatch_refused")
        return {"action": "failed", "reason": "dispatch_refused"}
    write_started = False
    try:
        if not await _pc_system_mode_allowed(request, uid=uid, device_id=device):
            await store.record_updater_registration(**args, reason="system_denied")
            return {"action": "failed", "reason": "system_denied"}
        async def before_write():
            nonlocal write_started
            # Revalidate the same server-side owner, managed policy and target.
            async with maintenance_owner_context(request.app, uid) as current:
                if (current.session_id != session.session_id or current.tenant_id != session.tenant_id
                        or current.subject.subject_id != session.subject.subject_id):
                    return False
                if not await _pc_system_mode_allowed(request, uid=uid, device_id=device):
                    return False
                links = await state.pc_device_pairing_store.list_helper_update_preferences(user_id=uid)
                if not any(row.get("mesh_node_id") == device and row.get("link_id") == link.get("link_id")
                           for row in links if isinstance(row, dict)):
                    return False
                fresh_target, fresh_denial = await _dispatch_target(
                    request, session=current, uid=uid, link=link, owner_ref=uid)
                if fresh_denial is not None or fresh_target != target:
                    return False
            # The dispatcher invokes this immediately before attempting row creation.
            write_started = True
            return True

        result = await dispatch_oracle_mesh_command_intent(
            request, command=registration_command(),
            wire={"run_id": run[0], "device_id": device, "confirmed": True},
            trusted_owner=owner, files_target=target, user_mode=False, ttl_seconds=300,
            maintenance_before_write=before_write,
        )
        if result.status_code != 200:
            reason = "dispatch_unconfirmed" if write_started else "dispatch_refused"
            await store.record_updater_registration(**args, reason=reason)
            return {"action": "failed", "reason": reason}
        dispatch = json.loads(result.body)["dispatch"]
        job = dispatch["dispatch_id"]
        if (not isinstance(job, str) or dispatch.get("device_id") != device
                or dispatch.get("user_mode") is not False):
            raise ValueError("dispatch mismatch")
        await store.record_updater_registration(**args, dispatch_id=job)
        return {"action": "queued", "reason": "awaiting_receipt"}
    except Exception:
        await store.record_updater_registration(**args, reason="dispatch_unconfirmed")
        return {"action": "failed", "reason": "dispatch_unconfirmed"}


async def _refresh_rows(request, *, uid, dry, owner):
    pairing, store = request.app.state.pc_device_pairing_store, request.app.state.mesh_device_drive_store
    now = _now()
    try:
        devices = await pairing.list_active_device_ids()
        links = {link["mesh_node_id"]: link for link in await pairing.list_helper_update_preferences(user_id=uid)}
        rows = []
        from .pc_helper_evidence import ensure_helper_reports

        await ensure_helper_reports(request.app.state, devices)  # the plan below is made from a fresh report
        now = max(now, _now())  # a report that arrived meanwhile is newer than the moment taken above
        for device in devices:
            allowed = device in links and await _pc_system_mode_allowed(request, uid=uid, device_id=device)
            row = await store.load_helper_ready(device_id=device, include_versions=True)
            plan = await registration_view(request, device=device, row=row, now=now, allowed=allowed)
            if not dry and plan["action"] == "refresh":
                plan = await _execute(request, owner=owner, device=device,
                                      link=links.get(device), plan=plan, now=now)
            rows.append({"device_id": device, **plan})
        return _response({"ok": True, "dry_run": dry, "source_sha256": SOURCE_SHA256, "devices": rows})
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_helper_registration_routes", stage="refresh_rows", exc=exc)
        return _response({"error": "refresh_unavailable"}, 503)


async def admin_refresh_updaters(request):
    denial = await _central_admin(request)
    if denial is not None:
        return denial
    body = await _body(request)
    if (not isinstance(body, dict) or type(body.get("dry_run")) is not bool
            or set(body) != ({"dry_run"} if body.get("dry_run") else {"dry_run", "source_sha256"})):
        return _response({"error": "invalid_refresh"}, 400)
    dry = body["dry_run"]
    if not dry and body["source_sha256"] != SOURCE_SHA256:
        return _response({"error": "release_changed"}, 409)
    uid = current_user_id(request)
    # Preview projects exactly the same read-only facts as the admin versions
    # GET, so it needs no owner session at all. Creating a run and a dispatch
    # does, but that owner is the administrator's own server-known paired PC
    # owner: the maintenance lane's existing context resolves the current B54
    # session and active membership behind the signed Chat cookie. The Broker
    # enrollment port (and its browser CSRF check) is not required here; the
    # browser CSRF guard is the app-wide exact-origin check every administrator
    # write already passes through.
    if dry:
        return await _refresh_rows(request, uid=uid, dry=True, owner=None)
    try:
        async with maintenance_owner_context(request.app, uid) as session:
            workspace = await _dispatch_workspace_id(request, uid, session)
            if not workspace:
                return _response({"error": "canonical_session_required"}, 401)
            return await _refresh_rows(request, uid=uid, dry=False, owner=(session, uid, workspace))
    except ValueError:
        return _response({"error": "canonical_session_required"}, 401)
