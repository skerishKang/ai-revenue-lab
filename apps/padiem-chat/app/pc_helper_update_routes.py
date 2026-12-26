"""Owner-only controls for the installed, fixed Windows helper update task."""
from __future__ import annotations

import asyncio
import json
import logging

from datetime import datetime, timezone

from starlette.responses import JSONResponse
from starlette.routing import Route

from .auth_routes import current_user_id
from .pc_device_pairing_routes import _body, _now
from .pc_helper_evidence import HELPER_WAIT_SECONDS, ensure_helper_report, is_look
from .pc_helper_update_policy import last_report_meets_minimum, load_update_view, version_parts
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

PATH = "/api/pc/helper-updates"
_LINK = PATH + "/{link_id}"
_NO_STORE = {"Cache-Control": "no-store"}
# The helper runs this as its normal Windows user. No paths, arguments or shell
# text are accepted from the HTTP client; the installed task alone has SYSTEM.
_PREFIX = (
    "$ErrorActionPreference='Stop';"
    "$p='HKCU:\\Software\\PADIEM\\PCConnect';"
    "New-Item -Path $p -Force|Out-Null;"
)
_RUN = "schtasks.exe /Run /TN '\\Padiem\\PadiemUserHelperUpdater';if($LASTEXITCODE -ne 0){throw 'update_task_start_failed'}"


#: What the presser is told once the PC ran the command, and while its answer is still on the way.
APPLIED, WORKING = "applied", "working"


def _control_text(*, auto=None, version=None):
    if type(auto) is bool and version is None:
        return _PREFIX + "Remove-ItemProperty -Path $p -Name ManualVersion -ErrorAction SilentlyContinue;" + f"New-ItemProperty -Path $p -Name AutoUpdate -Value {int(auto)} -PropertyType DWord -Force|Out-Null;" + _RUN
    if auto is None and version_parts(version) is not None:
        return _PREFIX + f"New-ItemProperty -Path $p -Name ManualVersion -Value '{version}' -PropertyType String -Force|Out-Null;" + _RUN
    raise ValueError("invalid helper update control")


def _material(text):
    """The one shape a user-mode command travels in: both paths read this JSON and refuse bare script text."""
    from .mcp_gateway_shell import build_pc_shell_user_material

    return build_pc_shell_user_material({"shell": "powershell", "command": text})


def control_command(*, auto=None, version=None):
    return _material(_control_text(auto=auto, version=version))


def is_control_command(command):
    """Exactly one of the commands ``control_command`` builds, byte for byte, envelope included."""
    if not isinstance(command, str):
        return False
    if command in (control_command(auto=True), control_command(auto=False)):
        return True
    try:
        text = json.loads(command)["command"]
    except (ValueError, TypeError, KeyError, RecursionError):
        return False
    prefix = _PREFIX + "New-ItemProperty -Path $p -Name ManualVersion -Value '"
    suffix = "' -PropertyType String -Force|Out-Null;" + _RUN
    if not isinstance(text, str) or not text.startswith(prefix) or not text.endswith(suffix):
        return False
    version = text[len(prefix):-len(suffix)]
    return version_parts(version) is not None and command == control_command(version=version)


async def command_update_denial(state, *, device_id, command, user_mode, helper_update_control, now):
    """Two exemptions, each an exact fixed command: the owner update control in
    user mode, and the release-pinned SYSTEM updater refresh (#8240). Every other
    command stays blocked below the minimum supported version."""
    if helper_update_control:
        return None if user_mode and is_control_command(command) else (403, "oracle_mesh_command_unverified", None)
    from .pc_helper_registration import is_fixed_system_refresh_command

    if is_fixed_system_refresh_command(command, user_mode=user_mode):
        return None
    # No round keeps the PC's helper report fresh any more: ask for one now. A PC whose last report meets
    # the minimum of this moment does not wait for the new one, which is there for its next command. Every
    # other PC is judged on the new report; one that arrived while this waited is newer than the moment the
    # caller took, so the moment is taken again.
    fresh = await ensure_helper_report(state, device_id, wait=False)
    if not fresh:
        if await last_report_meets_minimum(state, device_id=device_id, now=now):
            return None
        fresh = await ensure_helper_report(state, device_id)
    if fresh:
        now = max(now, datetime.now(timezone.utc))
    view = await load_update_view(state, device_id=device_id, now=now)
    if view["update_required"]:
        return 409, "pc_helper_update_required", "업데이트 후 사용할 수 있어요"
    return None


def response(body, status=200):
    return JSONResponse(body, status_code=status, headers=_NO_STORE)


def failure(code, status):
    return response({"ok": False, "error": {"code": code}}, status)


async def _rows(request, uid):
    store = request.app.state.pc_device_pairing_store
    return await store.list_helper_update_preferences(user_id=uid)


async def _accounts(state, device):
    """The accounts with an active link to this PC."""
    scope = await state.pc_device_pairing_store.device_scope(device_id=device)
    accounts = scope.get("account_refs") if isinstance(scope, dict) else None
    return accounts if isinstance(accounts, list) else []


async def _shared(state, device, uid):
    """Whether somebody else uses this PC too. Only a word on the screen: a press asks again and refuses."""
    try:
        return await _accounts(state, device) != [uid]
    except Exception as exc:
        log_swallowed_failure(_LOG, event="pc_helper_update_routes", stage="shared", exc=exc)
        return False


async def _view(request, row, *, uid, wait=False, ask=False):
    from .pc_device_pairing_routes import _presence_view

    state = request.app.state
    now = _now()
    device = row["mesh_node_id"]
    presence = await _presence_view(getattr(state, "mesh_device_presence_store", None), device_id=device, now=now)
    # Only a person's look or press reads the PC: a screen that is merely open asks for this list again and
    # again and is shown what is stored. A look asks and moves on (the next look has the report); an action
    # waits for it, and a report that arrived meanwhile is newer than the moment taken above, so the moment
    # is taken again.
    if ask and await ensure_helper_report(state, device, wait=wait):
        now = max(now, _now())
    update = await load_update_view(state, device_id=device, now=now)
    auto = row["auto_helper_update"] == 1
    return {"link_id": row["link_id"], "label": row.get("label"), "online": presence["online"],
            "auto_update": auto, "shared": await _shared(state, device, uid), **update,
            "dismissed": row.get("helper_update_dismissed_version") == update["latest_version"],
            "notice": presence["online"] and not auto and update["update_available"]
                       and row.get("helper_update_dismissed_version") != update["latest_version"]}


async def _outcome(request, *, uid, staged):
    """APPLIED once the PC's own result says the command ran and ended well, else None.

    Read until the row ends or its time is over: a PC that never took the command, one that refused
    it and one whose command failed are the same to the presser - nothing was changed there.
    """
    from .pc_file_exchange_routes import RESULT_POLL_SECONDS

    reader = request.app.state.history_store.get_oracle_mesh_dispatch_for_owner
    until = datetime.fromisoformat(staged["expires_at"].replace("Z", "+00:00"))
    while True:
        over = datetime.now(timezone.utc) >= until
        try:
            row = await reader(user_id=uid, dispatch_id=staged["dispatch_id"])
        except Exception as exc:
            log_swallowed_failure(_LOG, event="pc_helper_update_routes", stage="read_outcome", exc=exc)
            row = {}  # not readable right now says nothing about the PC: look again
        if not isinstance(row, dict) or row.get("state") in ("done", "failed"):
            ran = isinstance(row, dict) and row["state"] == "done" and row.get("exit_code") == 0
            return APPLIED if ran else None
        if over:
            return None
        await asyncio.sleep(RESULT_POLL_SECONDS)


async def _follow(request, *, uid, link_id, auto, staged):
    """The server's own setting follows the PC's: it is written only after the PC took it."""
    outcome = await _outcome(request, uid=uid, staged=staged)
    if outcome is None:
        return failure("pc_update_not_run", 502)
    if auto is not None and not await request.app.state.pc_device_pairing_store.set_helper_update_preference(
            user_id=uid, link_id=link_id, auto=auto):
        return failure("pc_link_not_found", 404)
    return response({"ok": True, "state": outcome})


async def list_updates(request):
    uid = current_user_id(request)
    if not uid:
        return failure("unauthorized", 401)
    try:
        look = is_look(request)
        return response({"ok": True, "devices": [
            await _view(request, row, uid=uid, ask=look) for row in await _rows(request, uid)]})
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_helper_update_routes", stage="list_updates", exc=exc)
        return failure("pc_update_unavailable", 503)


async def change_update(request):
    from .pc_file_exchange_routes import _owner, _dispatch_target, _stage_run, _staged
    from .oracle_mesh_read_return_routes import dispatch_oracle_mesh_command_intent
    from .oracle_mesh_dispatch import _UPDATE_CONTROL_CAPABILITY
    from .pc_resume import finish_even_if_left

    uid = current_user_id(request)
    if not uid:
        return failure("unauthorized", 401)
    body = await _body(request)
    if not isinstance(body, dict):
        return failure("pc_update_invalid", 400)
    action = body.get("action")
    if action not in ("auto", "update", "dismiss") or set(body) != (
        {"action", "enabled"} if action == "auto" else {"action", "version"} if action == "dismiss" else {"action"}
    ) or (action == "auto" and type(body["enabled"]) is not bool):
        return failure("pc_update_invalid", 400)
    try:
        rows = await _rows(request, uid)
        row = next((row for row in rows if row["link_id"] == request.path_params["link_id"]), None)
        if row is None:
            return failure("pc_link_not_found", 404)
        state = request.app.state
        store = state.pc_device_pairing_store
        view = await _view(request, row, uid=uid, wait=True, ask=True)
        if action == "dismiss":
            if not view["update_available"] or body["version"] != view["latest_version"]:
                return failure("pc_update_not_available", 409)
            if not await store.set_helper_update_preference(user_id=uid, link_id=row["link_id"],
                                                           dismissed_version=view["latest_version"]):
                return failure("pc_link_not_found", 404)
            return response({"ok": True})
        if not view["online"]:
            return failure("pc_update_offline", 409)
        if action == "update" and not view["update_available"]:
            return failure("pc_update_not_available", 409)
        # Any account with an active link to this PC may ask for the update its updater offers. The
        # automatic setting is one per PC, so a shared PC cannot have two accounts deciding it.
        accounts = await _accounts(state, row["mesh_node_id"])
        if uid not in accounts:
            return failure("pc_update_owner_required", 403)
        if action == "auto" and accounts != [uid]:
            return failure("pc_update_shared", 403)
        owner = await _owner(request)
        if isinstance(owner, JSONResponse):
            return owner
        session, owner_id, workspace = owner
        if owner_id != uid:
            return failure("pc_update_owner_required", 403)
        # This account was proved just above and the link is its own: that proof is handed to the target check,
        # which otherwise admits only a PC the deployment's own ownership list names.
        target, denial = await _dispatch_target(request, session=session, uid=uid, link=row, owner_ref=uid)
        if denial is not None:
            return denial
        command = control_command(auto=body["enabled"]) if action == "auto" else control_command(version=view["latest_version"])
        run = await _stage_run(request, uid=uid, workspace_id=workspace, note="PC 연결 업데이트 설정")
        if isinstance(run, JSONResponse):
            return run
        result = await dispatch_oracle_mesh_command_intent(
            request, command=command, wire={"run_id": run[0], "device_id": row["mesh_node_id"], "confirmed": True},
            trusted_owner=owner, files_target=target, user_mode=True, helper_update_control=True,
            update_control_capability=_UPDATE_CONTROL_CAPABILITY,
        )
        answer = await _staged(result, run=run)
        staged = json.loads(answer.body)
        if answer.status_code != 200 or not staged.get("dispatch_id"):
            return answer if answer.status_code != 200 else failure("pc_update_unavailable", 503)
        # Queued is not done. The presser waits a moment for the PC's own answer. A setting is followed past
        # that moment, so a slow PC's answer still reaches the server; an update has nothing more to write.
        work = _follow(request, uid=uid, link_id=row["link_id"], staged=staged,
                       auto=body["enabled"] if action == "auto" else None)
        try:
            return await asyncio.wait_for(finish_even_if_left(work) if action == "auto" else work, HELPER_WAIT_SECONDS)
        except asyncio.TimeoutError:
            return response({"ok": True, "state": WORKING})
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_helper_update_routes", stage="change_update", exc=exc)
        return failure("pc_update_unavailable", 503)


def register_helper_update_routes(routes):
    routes.extend([Route(PATH, list_updates, methods=["GET"]), Route(_LINK, change_update, methods=["POST"])])
