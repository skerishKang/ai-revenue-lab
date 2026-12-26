"""MCP-to-existing Chat/Engine PC adapter; no new PC authority or transport.

pc_shell uses the existing Chat oracle_mesh command lane instead of adding a
model-driven Engine tool; its owner/device/grant checks still run here first.
"""
from collections.abc import Mapping
from datetime import datetime, timezone
import base64
import json
import logging
import re
import time
import uuid

from padiem_ai_core.pc_device_identity import is_pc_device_id

from .orchestration_bridge import B62EngineOrchestrationBridge, B62OrchestrationError
from .mcp_gateway_shell import (
    PC_SHELL_READ_TOOL_NAME, PC_SHELL_START_TOOL_NAME, PC_SHELL_STOP_TOOL_NAME,
    PC_SHELL_TOOL_NAME, PC_SHELL_TOOL_NAMES, execute_pc_shell,
    execute_pc_jobs_recent, execute_pc_shell_read, execute_pc_shell_start, execute_pc_shell_stop,
    PC_JOBS_RECENT_TOOL_NAME, normalize_pc_jobs_recent_arguments,
    normalize_pc_shell_arguments, normalize_pc_shell_read_arguments,
    normalize_pc_shell_start_arguments, normalize_pc_shell_stop_arguments,
    keyed_shell_run_id, validate_shell_tool_arguments,
)
from .claw_pc_read_command import PC_READ_CHUNK_MAX_BYTES as _PC_READ_CHUNK_MAX_BYTES
from .claw_pc_read_command import PC_READ_OFFSET_MAX as _PC_READ_OFFSET_MAX
from .connector_token_account import resolve_connector_owner
from .pc_delegation_routes import load_pc_delegation
from .pc_helper_away import offline_words
from .pc_work_context import resolve_pc_work_context
from .swallowed_failure_log import log_swallowed_failure
from .mcp_gateway_store import PC_ENGINE_JOB_TOOLS
from .history_constants import CONNECTOR_REQUEST_PREFIX, CONNECTOR_RUN_TITLE_PREFIX
from .mcp_file_receipts import keyed_file_intent
from padiem_ai_core.pc_file_receipts import MCP_FILE_RECEIPT_TOOLS
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS
from padiem_ai_core.pc_walk_arguments import valid_list_page, valid_search_page


PC_DEVICES_TOOL_NAME = "pc_devices"
_LOG = logging.getLogger(__name__)
#: The approved-folder read failed. Distinct from an empty list: the folder
#: scope check must refuse instead of disappearing (#10034).
_REGISTERED_FOLDERS_UNREADABLE = object()


def _bind_gateway_limits(request, gateway, limits):
    gateway["confirm_writes"] = limits.confirm_writes
    gateway["unbounded_wait"] = limits.engine_first_response_seconds is None
    deadline = getattr(getattr(request, "state", None), "mcp_response_deadline", None)
    if gateway["unbounded_wait"] and deadline is not None:
        # Monotonic clocks belong to their own process. Send the remaining
        # response window as an absolute timestamp on the signed gateway wire.
        gateway["response_due_ms"] = int((time.time() + deadline - time.monotonic()) * 1000)


async def _shell_read_or_stop(request, *, tool_name, identity, subject_id, arguments):
    """The read and the stop of one owner-scoped job share this dispatch."""
    if tool_name == PC_SHELL_READ_TOOL_NAME:
        return await execute_pc_shell_read(
            request, identity=identity, subject_id=subject_id, arguments=arguments,
        )
    return await execute_pc_shell_stop(
        request, identity=identity, job_id=arguments["job_id"],
    )


def _connector_scope(*, token_id: str) -> dict:
    """#21: connector conversation scope for ``record_chat_pc_drive_run``.

    One conversation per account, token and UTC day instead of one per tool
    call. The store reuses or creates it inside the record call.
    """
    return {
        "connector_scope_key": token_id,
        "connector_day": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "connector_title": "외부 AI PC 작업",
    }


def _connector_record_args(browser_context, *, token_id: str) -> dict:
    """A call that continues a browser conversation keeps that conversation."""
    if browser_context:
        return {"conversation_id": browser_context["conversation_id"]}
    return {"conversation_id": None, **_connector_scope(token_id=token_id)}


# The interactive PC lane is resolved on first use (PEP 562), so importing
# this module — and the app factory that owns it — never pulls that lane or its
# browser-facing modules into the Worker import graph. The names stay module
# attributes, so a caller may still patch them by name.
_PC_LANE_NAMES = frozenset({
    "ChatPCDriveError", "_resolve_chat_owner", "_check_mesh_grant",
    "pc_execution_readiness",
    "_tool_arguments_for_plan", "_new_lane_run_id", "_append_lane_notice",
    "chat_pc_plan_for_tool",
})


def __getattr__(name):
    if name in _PC_LANE_NAMES:
        from . import chat_pc_drive
        return getattr(chat_pc_drive, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _invalid_engine_answer() -> dict:
    """An engine answer that is not a closed status: name that branch."""
    return {"status": "unavailable", "code": "pc_engine_result_invalid",
            "answer": "PC 작업 결과를 확인하지 못했습니다."}


#: The file tools whose ``path`` argument names something inside an approved
#: folder. ``pc_devices`` and the browser tools are not in this set.
_PC_FILE_PATH_TOOLS = frozenset({
    "pc_list", "pc_read", "pc_search", "pc_write", "pc_edit", "pc_move", "pc_delete",
    "pc_mkdir",
    # The read-only additions carry a path too, so they pass the same
    # registered-folder check as every other file tool.
    "pc_search_contents", "pc_file_info",
})
#: Asking for the approved folders themselves, not for one folder's contents.
_PC_ROOT_LIST_PATHS = frozenset({"", "/"})
#: The read-only file tools whose running answer may be continued by job id.
#: A search can also outlast one request, so it resumes the same way.
_PC_FILE_JOB_TOOLS = frozenset({"pc_list", "pc_read", "pc_search"})
#: Tools for which a registered root names the folder to work on, not the
#: registered-folder list itself. A drive grant keeps its ``X:`` spelling so a
#: signed context with several roots still knows which one was meant.
_PC_ROOT_LIST_TOOLS = frozenset({"pc_list", "pc_search", "pc_search_contents", "pc_file_info"})
#: #7065: pc_edit's only optional argument. Naming it alone is a complete call:
#: replace_all absent means false, exactly as the Engine reads it.
_PC_EDIT_OPTIONAL_KEYS = frozenset({"path", "old_text", "new_text", "replace_all"})
#: The only spelling a continuation may name: one common dispatch id.
_JOB_RECEIPT_ID = re.compile(r"dsp_[0-9a-f]{32}\Z")
_SEARCH_TOOLS = frozenset({"pc_search", "pc_search_contents"})
_PAGE_OPTIONS = {
    **dict.fromkeys(_SEARCH_TOOLS, frozenset({"cursor", "page_size", "cancel"})),
    "pc_list": frozenset({"cursor"}),
}


def _pc_normalize_path(value) -> str:
    """One spelling for a PC path: forward slashes, no dot segments, no drive slash.

    ``C:``, ``C:/`` and ``c:\\`` are one root and ``D:/.`` is ``D:``. A ``..``
    segment is deliberately left in place: the scope checks below must keep
    refusing an attempt to walk above a registered root. #7978: a network share
    keeps its doubled leading slash — ``\\\\server\\share`` normalizes to
    ``//server/share``, the same spelling a registered UNC root carries, so the
    scope comparison below sees one shape.
    """
    text = str(value or "").strip()
    unc = text.startswith("\\\\") or text.startswith("//")
    text = text.replace("\\", "/")
    if not text:
        return ""
    drive = ""
    if len(text) >= 2 and text[0].isalpha() and text[1] == ":":
        drive, text = text[:2], text[2:]
    parts = [part for part in text.split("/") if part and part != "."]
    if unc:
        return "//" + "/".join(parts)
    if not drive:
        if text.startswith("/"):
            return "/" + "/".join(parts)
        return "/".join(parts)
    return drive + ("/" + "/".join(parts) if parts else "")


def _pc_absolute_path(value) -> str | None:
    """``value`` in ``X:/...`` spelling when it names an absolute PC path."""
    if not isinstance(value, str):
        return None
    text = _pc_normalize_path(value)
    if not text or any(ord(ch) < 32 for ch in text):
        return None
    if text.startswith("/") or (len(text) >= 2 and text[0].isalpha() and text[1] == ":"):
        return text
    return None


def _registered_folder_rows(roots) -> list[dict]:
    """The approved folders as the one ``[{name, path}]`` list both answers use."""
    rows: list[dict] = []
    for root in roots or ():
        if not isinstance(root, Mapping):
            continue
        label, path = root.get("label"), root.get("path")
        if isinstance(label, str) and label and isinstance(path, str) and path:
            row = {"name": label, "path": path}
            mapped = root.get("mapped_drive")
            if isinstance(mapped, str) and mapped:
                row["mapped_drive"] = mapped
            rows.append(row)
    return rows


def _pc_relative_inside_roots(value, roots) -> tuple[str | None, str | None]:
    """Where an absolute path lands against this account's approved folders.

    ``("label/rest", "inside")`` for a path below a grant, ``(None, "root")``
    when it names the grant itself (a folder, not a file), ``(None, "outside")``
    for an absolute path no grant covers, and ``(None, None)`` when the value is
    already relative and must stay untouched.
    """
    text = _pc_absolute_path(value)
    if text is None:
        return None, None
    # #8036: a mapped drive letter is only an alias for the approved share
    # address. Translate it before the scope check so authority stays with the
    # share unit, never with the letter the PC happens to map it to.
    for root in roots or ():
        mapped = root.get("mapped_drive")
        if not isinstance(mapped, str) or not mapped:
            continue
        letter = _pc_normalize_path(mapped).rstrip("/").casefold()
        if text.casefold() == letter or text.casefold().startswith(letter + "/"):
            share = _pc_normalize_path(root["path"]).rstrip("/")
            rest = text[len(letter):].lstrip("/")
            text = share + ("/" + rest if rest else "")
            break
    # A segment that walks above a grant is never an "inside" path, whatever
    # prefix it was written behind. The scope check is not relaxed by the root
    # normalizer.
    if ".." in text.split("/"):
        return None, "outside"
    folded = text.rstrip("/").casefold()
    best = None
    for root in roots or ():
        base = str(root["path"]).replace("\\", "/").rstrip("/")
        if not base:
            continue
        if folded == base.casefold():
            return None, "root"
        if folded.startswith(base.casefold() + "/"):
            rest = text[len(base) + 1:].strip("/")
            if rest and (best is None or len(base) > best[0]):
                best = (len(base), root["name"], rest)
    if best is None:
        return None, "outside"
    return best[1] + "/" + best[2], "inside"


def _matched_root_row(value, roots):
    """The approved root an absolute path names exactly, if any."""
    text = _pc_absolute_path(value)
    if text is None:
        return None
    folded = text.rstrip("/").casefold()
    for root in roots or ():
        base = str(root["path"]).replace("\\", "/").rstrip("/")
        if base and folded == base.casefold():
            return root
    return None


def _root_path_argument(row: dict, folders: list[dict]) -> str:
    """The path the Engine accepts for an approved root itself."""
    base = str(row["path"]).replace("\\", "/").rstrip("/")
    if re.fullmatch(r"[A-Za-z]:", base):
        return base
    return str(row["name"]) if len(folders) > 1 else "."


def _registered_folders_answer(roots: list[dict]) -> dict:
    """The folder list a caller needs before it can name a relative path."""
    if not roots:
        return {"status": "unavailable", "code": "pc_registered_folders_unavailable",
                "answer": "이 PC에 등록된 폴더를 확인하지 못했습니다."}
    names = ", ".join(row["name"] for row in roots)
    return {"status": "completed", "folders": roots,
            "output": {"ok": True, "folders": roots, "entry_count": len(roots)},
            "answer": "이 PC에 등록된 폴더입니다: " + names +
                      ". 승인된 폴더 안의 Windows 절대 경로도 그대로 넣을 수 있습니다."}


def _outside_registered_roots_answer(roots: list[dict]) -> dict:
    """Refuse a path no grant covers, and hand back the grants it may use."""
    return {"status": "failed", "code": "pc_path_outside_registered_roots",
            "folders": roots,
            "answer": "등록된 폴더 밖의 경로입니다. 등록된 폴더: " +
                      ", ".join(row["name"] for row in roots) + "."}


async def _registered_pc_folders(request, *, session, user_id, device_id) -> list[dict]:
    """The owner's approved folders, from the authority the engine also asks.

    Chat resolves the same target and the same folder set the signed context
    call returns to the Engine, so the folders a caller sees here and the one a
    dispatch lands in cannot drift apart. A read that raises is logged and
    refused as outside the registered folders (#10034); it never looks like a
    PC with no folders and skips the scope check.
    """
    try:
        from .oracle_mesh_read_return_routes import _engine_pc_files_target

        resolved, error = await _engine_pc_files_target(
            request, session=session, selected_device_id=device_id, user_id=user_id,
        )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mcp_gateway_execution", stage="registered_pc_folders", exc=exc)
        return _REGISTERED_FOLDERS_UNREADABLE
    if error is not None or not isinstance(resolved, Mapping):
        return []
    return _registered_folder_rows(resolved.get("roots"))


async def _registered_folder_scope(request, *, tool_name, session, user_id, device_id):
    """Read the file tool's approved folders, or return the refusal answer.

    ``[]`` means this tool has no folder check. A failed read is refused before
    the caller can name or stage anything (#10034).
    """
    if tool_name not in _PC_FILE_PATH_TOOLS:
        return []
    folders = await _registered_pc_folders(
        request, session=session, user_id=user_id, device_id=device_id,
    )
    if folders is _REGISTERED_FOLDERS_UNREADABLE:
        return _outside_registered_roots_answer([])
    return folders


_TOOLS = {
    "pc_list": ("files_list", "claw.pc.list_files", {"path", "job_id", "depth", "offset"}),
    # recursive is a pc_search-only boolean that switches the staged Engine
    # tool to the recursive name search; no other tool accepts the key.
    "pc_search": ("files_list", "claw.pc.list_files",
                  {"path", "query", "recursive", "job_id"}),
    "pc_read": ("files", "claw.pc.read_file", {"path", "job_id", "offset", "length", "start_line", "line_count", "page", "page_count", "sheet", "range"}),
    # Read-only additions. Each reuses the Engine tool that already does the
    # work; nothing here widens what those tools may touch.
    "pc_search_contents": ("files_list", "claw.pc.search_contents", {"path", "query", "job_id"}),
    # A one-row listing is the listing tool itself, and the Engine refuses a
    # gateway tool that is not one of the plan's steps, so the plan carries it.
    "pc_file_info": ("files_list", "claw.pc.list_files", {"path"}),
    # The optional mode travels with the rest of the arguments into the request
    # digest, so an overwrite approval can never run an append and the other
    # way around. Absent mode is the only behavior this tool ever had.
    "pc_write": ("files_write", "claw.pc.write_file", {"path", "content", "mode", "job_id"}),
    # #109: a chat attachment is saved by the server's chunked command lane
    # below. The table entry keeps the closed MCP schema/validation contract;
    # execution branches before the Engine wire because no text content exists.
    "pc_write_attachment": ("files_write", "claw.pc.write_file", {
        "path", "chat_attachment_id", "job_id"}),
    # #7065: the same write lane, with the part of the file named instead of the
    # whole new content. pc_write's approval, backup, scope check and account
    # line all apply unchanged.
    "pc_edit": ("files_write", "claw.pc.edit_file", {
        "path", "old_text", "new_text", "replace_all", "job_id"}),
    # One folder. The same write lane, approval and scope check; there is no
    # original to back up, so the command's backup leg answers none.
    "pc_mkdir": ("files_write", "claw.pc.mkdir", {"path"}),
    "pc_move": ("files_write", "claw.pc.move_file", {"path", "destination"}),
    "pc_delete": ("files_write", "claw.pc.delete_file", {"path"}),
    "pc_browser_open": ("browser", "claw.pc.browser_open", {"url"}),
    "pc_browser_read": ("browser", "claw.pc.browser_read", set()),
    "pc_browser_screenshot": ("browser", "claw.pc.browser_screenshot", set()),
    "pc_browser_act": ("browser", "claw.pc.browser_act", {"action", "text", "role", "name", "value"}),
}

_SHELL_TOOLS = {
    "pc_shell_input": dict,
    PC_SHELL_TOOL_NAME: normalize_pc_shell_arguments,
    PC_SHELL_START_TOOL_NAME: normalize_pc_shell_start_arguments,
    PC_SHELL_READ_TOOL_NAME: normalize_pc_shell_read_arguments,
    PC_SHELL_STOP_TOOL_NAME: normalize_pc_shell_stop_arguments,
    PC_JOBS_RECENT_TOOL_NAME: normalize_pc_jobs_recent_arguments,
}


async def _pc_system_mode_allowed(request, *, uid: str, device_id: str) -> bool:
    """SYSTEM execution needs an administrator AND a managed PC (2026-11-08).

    Fail-closed: no authority, no pairing store, a missing link or any error is
    a refusal. It never switches the caller to the user lane; a caller who asked
    for SYSTEM gets SYSTEM or an explicit denial.
    """
    from .platform_admin_authority import platform_authority_for
    try:
        admin = await platform_authority_for(request).is_global_model_admin(user_id=uid)
    except Exception:
        admin = False
    if admin is not True:
        return False
    store = getattr(request.app.state, "pc_device_pairing_store", None)
    reader = getattr(store, "is_managed_link", None)
    if not callable(reader):
        return False
    try:
        return await reader(user_id=uid, mesh_node_id=device_id) is True
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mcp_gateway_execution", stage="pc_system_mode_allowed", exc=exc)
        return False


async def _mcp_pc_tool_intake(
    request, principal, tool_name, arguments, approval,
) -> tuple[object | None, dict[str, object]]:
    """MCP 입력·도구 이름·인자·승인 검사 구간.

    본문은 리팩터 전 `execute_mcp_pc_tool`의 연속 구간을 글자 그대로 옮긴다.
    raise는 원래 자리·종류·메시지·순서 그대로 이 안에서 일어난다.
    """
    if not isinstance(principal, Mapping):
        raise ValueError("A verified MCP principal is required")
    uid, device_id, token_id = (principal.get(key) for key in ("owner_id", "device_id", "token_id"))
    if not isinstance(uid, str) or not uid or not is_pc_device_id(device_id) or not isinstance(token_id, str):
        raise ValueError("Invalid MCP principal")
    if (not isinstance(arguments, Mapping)
            or (tool_name not in _TOOLS and tool_name not in PC_SHELL_TOOL_NAMES
                and tool_name != PC_DEVICES_TOOL_NAME)):
        raise ValueError("Unsupported MCP PC tool")
    if tool_name == PC_DEVICES_TOOL_NAME:
        # The one tool that answers for every linked PC instead of one target.
        # The caller chose nothing here; device selection happens per call.
        from .mcp_device_selection import list_owner_devices
        devices = await list_owner_devices(request, owner_id=uid, principal=principal)
        guidance = next((item["guidance"] + " " for item in devices if "guidance" in item), "")
        return {"status": "completed", "devices": devices,
                "answer": guidance + "연결된 PC 목록입니다. 다른 pc_* 도구의 device 인자에 표시 이름이나 id6를 넣어 PC를 고를 수 있습니다."}, {}
    shell = tool_name in PC_SHELL_TOOL_NAMES
    raw_arguments = dict(arguments) if shell else None
    original_arguments = dict(arguments)
    file_intent = keyed_file_intent({"user_id": uid, "token_id": token_id, "device_id": device_id},
                                    tool_name, original_arguments)
    # `device` was resolved to principal.device_id in dispatch before the first
    # audit write. Here it only has to leave the wire arguments: the plan, the
    # shell command and the browser call all take their PC from the principal.
    chosen_device = arguments.get("device") if isinstance(arguments, Mapping) else None
    device_chosen = isinstance(chosen_device, str) and bool(chosen_device.strip())
    settings = getattr(request.app.state, "settings", None)
    shell_enabled = bool(getattr(settings, "mcp_pc_shell_enabled", False))
    shell_user_enabled = bool(getattr(settings, "mcp_pc_shell_user_mode_enabled", False))
    if shell:
        from .member_grade_access import verified_pc_tool_limits
        limits = await verified_pc_tool_limits(request, uid)
        shell_wait = limits.shell_wait_seconds
        if not validate_shell_tool_arguments(
            tool_name, arguments, max_wait_seconds=shell_wait, max_read_bytes=limits.shell_read_max_bytes,
            session_limits=limits,
        ):
            raise ValueError("Invalid MCP PC arguments")
        if tool_name in {PC_SHELL_TOOL_NAME, PC_SHELL_START_TOOL_NAME}:
            # #9098: a start's wait is judged against this caller's grade row
            # here too, so a verified administrator is not refused past the
            # member's ten seconds by the normalizing step.
            grade = ({"max_wait_seconds": shell_wait}
                     if tool_name == PC_SHELL_TOOL_NAME else {"session_limits": limits})
            arguments = _SHELL_TOOLS[tool_name](
                arguments, user_mode_enabled=shell_user_enabled, **grade,
            )
        elif tool_name == PC_SHELL_READ_TOOL_NAME:
            arguments = _SHELL_TOOLS[tool_name](arguments, max_read_bytes=limits.shell_read_max_bytes)
        else:
            arguments = _SHELL_TOOLS[tool_name](arguments)
        scope, tool_id, keys = None, None, set()
        browser = False
    else:
        scope, tool_id, keys = _TOOLS[tool_name]
        browser = scope == "browser"
        arguments = dict(arguments)
        arguments.pop("device", None)
        # #106: a page or a stop names its cursor only; the recorded search supplies the rest.
        from .pc_search_cursor import continuation_named, history_of, resolve_search_continuation
        if tool_name in _SEARCH_TOOLS and continuation_named(arguments):
            arguments = await resolve_search_continuation(
                history_of(request), uid=uid, arguments=arguments, tool_name=tool_name)
        if file_intent is not None:
            arguments.pop("retry_key")
        if (tool_name in _SEARCH_TOOLS
                and "path" not in arguments and "job_id" not in arguments):
            # No folder named means every approved folder, which is what the
            # existing name search already does with ".". A continuation
            # names only the dispatch it left running, never a folder.
            arguments["path"] = "."
        # The page options have operation-specific validation below.
        checked = {key: value for key, value in arguments.items()
                   if key not in _PAGE_OPTIONS.get(tool_name, ())}
        if browser:
            from .claw_pc_browser_command import browser_arguments
            arguments = browser_arguments(tool_id.removeprefix("claw.pc."), arguments)
        elif "job_id" in keys and set(arguments) == {"job_id"}:
            # A continuation names the dispatch that is already running. It
            # stages nothing; ownership is checked against that dispatch below.
            pass
        elif "job_id" in keys and "job_id" in arguments:
            raise ValueError("Invalid MCP PC arguments")
        elif tool_name == "pc_read" and set(arguments) in (
                {"path"}, {"path", "offset", "length"},
                {"path", "start_line", "line_count"},
                {"path", "page", "page_count"}, {"path", "sheet", "range"}):
            # Every accepted selector shape has strict types and bounds below.
            pass
        elif (set(checked) not in (keys - {"job_id"}, keys - {"job_id", "replace_all"},
                                     keys - {"job_id", "mode"},
                                     keys - {"offset"}, keys - {"length"},
                                     keys - {"offset", "length"},
                                     keys - {"offset", "length", "job_id"},
                                      keys - {"recursive"},
                                      keys - {"depth"},
                                      keys - {"depth", "job_id"},
                                      keys - {"recursive", "job_id"},
                                      # pc_list's optional depth/offset may each
                                      # be absent: {"path"}, {"path","depth"} and
                                      # {"path","offset"} stay legal calls.
                                      keys - {"job_id", "depth", "offset"},
                                      keys - {"depth", "offset"},
                                      keys - {"job_id", "offset"},
                                      keys - {"job_id", "offset", "length"},
                                      keys - {"job_id", "start_line", "line_count"},
                                      keys - {"job_id", "offset", "length", "start_line", "line_count"})
                and not (tool_name == "pc_list" and not arguments)) or any(
                not ((isinstance(value, str) or (
                        tool_name == "pc_edit" and key == "replace_all"
                        and isinstance(value, bool)))
                     or (tool_name == "pc_read" and key == "offset"
                         and type(value) is int and not isinstance(value, bool)
                         and 0 <= value <= _PC_READ_OFFSET_MAX)
                     or (tool_name == "pc_read" and key == "length"
                         and type(value) is int and not isinstance(value, bool)
                         and 0 < value <= _PC_READ_CHUNK_MAX_BYTES)
                     or (tool_name == "pc_read" and key == "start_line"
                         and type(value) is int and 1 <= value <= _PC_READ_OFFSET_MAX)
                     or (tool_name == "pc_read" and key == "line_count"
                         and type(value) is int and 1 <= value <= 1000)
                     or (tool_name == "pc_search" and key == "recursive"
                         and isinstance(value, bool))
                      or (tool_name == "pc_list" and key == "depth"
                           and type(value) is int and value >= 1)
                      or (tool_name == "pc_list" and key == "offset"
                           and type(value) is int and value >= 0))
                for key, value in checked.items()):
            # The job id is an alternative to the target path, never an extra
            # field: a new call names the path and nothing else. pc_list alone
            # may name nothing, which asks for the approved folder list.
            # #7065: pc_edit may omit replace_all, and when it carries it the
            # value is a real boolean, not the string "false".
            raise ValueError("Invalid MCP PC arguments")
    # #7065: replace_all is the one optional argument in the closed table, and
    # its value is a real boolean. An absent flag means false; the string
    # "false" is a caller mistake, not a flag, so it is refused here rather
    # than silently treated as true downstream.
    if tool_name == "pc_edit" and "replace_all" in arguments and (
            not isinstance(arguments["replace_all"], bool)):
        raise ValueError("Invalid MCP PC arguments")
    # The write mode is one of two spellings. The digest binds whatever the
    # caller sent, and an unknown value is a caller mistake, not a mode to
    # guess: refusing here keeps it from ever reaching the engine.
    if tool_name == "pc_write" and arguments.get("mode", "overwrite") not in (
            "overwrite", "append"):
        raise ValueError("Invalid MCP PC arguments")
    # A range read names both ends or neither: an offset alone would silently
    # become "offset 0", and a length alone has no start to read from.
    if tool_name == "pc_read":
        from padiem_ai_core.pc_document_selectors import valid_pdf_selection, valid_xlsx_selection
        from .member_grade_access import verified_pc_tool_limits
        read_limits = await verified_pc_tool_limits(request, uid)
        fields = set(arguments)
        if fields not in ({"job_id"}, {"path"}, {"path", "offset", "length"},
                          {"path", "start_line", "line_count"},
                          {"path", "page", "page_count"}, {"path", "sheet", "range"}):
            raise ValueError("Invalid MCP PC arguments")
        if (fields == {"path", "offset", "length"}
                and (type(arguments["offset"]) is not int
                     or not 0 <= arguments["offset"] <= _PC_READ_OFFSET_MAX
                     or type(arguments["length"]) is not int
                     or not 1 <= arguments["length"] <= _PC_READ_CHUNK_MAX_BYTES)):
            raise ValueError("Invalid MCP PC byte range")
        if (fields == {"path", "start_line", "line_count"}
                and (type(arguments["start_line"]) is not int
                     or not 1 <= arguments["start_line"] <= _PC_READ_OFFSET_MAX
                     or type(arguments["line_count"]) is not int
                     or not 1 <= arguments["line_count"] <= 1000)):
            raise ValueError("Invalid MCP PC line range")
        if (fields == {"path", "page", "page_count"}
                and not valid_pdf_selection(
                    arguments["page"], arguments["page_count"],
                    max_page_count=read_limits.read_pdf_max_pages)):
            raise ValueError("Invalid MCP PC PDF range")
        if (fields == {"path", "sheet", "range"}
                and not valid_xlsx_selection(
                    arguments["sheet"], arguments["range"],
                    max_cells=read_limits.read_xlsx_max_cells)):
            raise ValueError("Invalid MCP PC XLSX range")
    if tool_name == "pc_search" and "recursive" in arguments and (
            not isinstance(arguments["recursive"], bool)):
        raise ValueError("Invalid MCP PC arguments")
    if tool_name == "pc_list" and not valid_list_page(arguments, MEMBER_LIMITS):
        from .member_grade_access import verified_pc_tool_limits

        if ("job_id" in arguments or "path" not in arguments
                or not valid_list_page(arguments, await verified_pc_tool_limits(request, uid))):
            raise ValueError("Invalid MCP PC arguments")
    # A recursive name search is a search: the Engine's tool needs the text to
    # match. An absent text is a listing request, which stays non-recursive.
    if (tool_name == "pc_search" and arguments.get("recursive") is True
            and not (isinstance(arguments.get("query"), str)
                     and arguments["query"].strip())):
        raise ValueError("Invalid MCP PC arguments")
    if tool_name in _SEARCH_TOOLS and _PAGE_OPTIONS[tool_name].intersection(arguments):
        if ("job_id" in arguments
                or tool_name == "pc_search" and arguments.get("recursive") is not True
                or not valid_search_page(arguments)):
            raise ValueError("Invalid MCP PC arguments")
    if tool_name == "pc_shell_start" and arguments.get("interactive") is True and arguments.get("mode") != "user":
        return {"status": "denied", "code": "pc_session_user_mode_only",
                "answer": "대화형 세션은 사용자 모드에서만 실행합니다."}, {}
    # #7565: the SYSTEM rule follows the mode the command will actually run in,
    # not the user-mode switch. With the switch off the normalizer's default is
    # SYSTEM, so an omitted mode is a SYSTEM run and gets the same check.
    if (shell_enabled
            and tool_name in {PC_SHELL_TOOL_NAME, PC_SHELL_START_TOOL_NAME}
            and isinstance(arguments, Mapping) and arguments.get("mode", "system") != "user"
            and not await _pc_system_mode_allowed(request, uid=uid, device_id=device_id)):
        return {"status": "denied",
                "answer": "SYSTEM 실행은 관리자와 관리(계약) PC에서만 허용됩니다.",
                "deny_reason": "pc_shell_system_denied"}, {}
    approval_id = None
    if approval is not None:
        if browser:
            raise ValueError("Browser confirmation must use ordinary first-party conversation")
        from .mcp_gateway_store import mcp_request_digest
        if (not isinstance(approval, Mapping) or set(approval) != {"approval_id", "request_digest"}
                or approval["request_digest"] != mcp_request_digest(
                    tool_name, raw_arguments if shell else original_arguments)
                or not isinstance(approval["approval_id"], str)):
            raise ValueError("MCP approval does not match this request")
        approval_id = approval["approval_id"]
    return None, {
        "uid": uid,
        "device_id": device_id,
        "token_id": token_id,
        "shell": shell,
        "arguments": arguments,
        "scope": scope,
        "tool_id": tool_id,
        "keys": keys,
        "browser": browser,
        "approval_id": approval_id,
        "device_chosen": device_chosen,
        "shell_enabled": shell_enabled,
        "shell_user_enabled": shell_user_enabled,
        "file_intent": file_intent,
    }


async def _mcp_pc_tool_response(
    result, *, browser, conversation_id, tool_name, store, principal,
    uid, device_id, run_id=None,
) -> dict:
    """MCP 응답 조립 구간.

    본문은 리팩터 전 `execute_mcp_pc_tool`의 연속 구간을 글자 그대로 옮긴다.
    내부 raise와 예외→응답 변환, await 순서를 그대로 지킨다.
    """
    receipt = result.get("job_id")
    result.pop("_job_receipt", None)
    valid_receipt = isinstance(receipt, str) and _JOB_RECEIPT_ID.fullmatch(receipt) is not None
    if tool_name in MCP_FILE_RECEIPT_TOOLS and result["status"] == "queued" and not valid_receipt:
        return {"status": "unavailable", "code": "pc_job_status_unavailable",
                "answer": "이 요청의 PC 작업 ID를 확인하지 못했습니다."}
    if (tool_name in PC_ENGINE_JOB_TOOLS and result["status"] in {"running", "queued"}
            and valid_receipt):
        if tool_name not in _PC_FILE_JOB_TOOLS:
            # A new receipt must name the dispatch created by this very run.
            # A job id in an answer on its own cannot grant the token access.
            row = await store.get_pc_output_dispatch_for_owner(user_id=uid, dispatch_id=receipt)
            if (not isinstance(row, dict) or row.get("dispatch_id") != receipt
                    or row.get("user_id") != uid or row.get("device_id") != device_id
                    or not run_id or row.get("run_id") != run_id or row.get("kind") != "command"):
                return {"status": "unavailable", "code": "pc_job_not_owned",
                        "answer": "이 요청의 PC 작업 ID를 확인하지 못했습니다."}
        result["_job_receipt"] = receipt
        if tool_name in MCP_FILE_RECEIPT_TOOLS:
            result["resume"] = {"tool": tool_name, "argument": "job_id", "job_id": receipt}
    if browser:
        result["conversation_id"] = conversation_id
        if result["status"] == "confirmation_required":
            result["confirmation_kind"] = "conversation"
        verified_context = result.get("browser_context")
        if result["status"] == "completed" and isinstance(verified_context, Mapping):
            from .mcp_browser_context import save_browser_context
            try:
                result["browser_context_saved"] = await save_browser_context(
                    store, principal, url=verified_context.get("url"), conversation_id=conversation_id)
            except Exception:
                result["browser_context_saved"] = False
            if not result["browser_context_saved"]:
                result["continuity_note"] = "페이지 작업은 확인했지만 다음 작업에 이어 쓸 주소를 저장하지 못했습니다. 다음에는 주소부터 다시 열어 주세요."
        if tool_name == "pc_browser_screenshot" and result["status"] == "completed":
            output = result.get("output")
            capture = output.get("browser_capture") if isinstance(output, Mapping) else None
            try:
                from .claw_pc_browser_routes import read_browser_capture
                image, digest = await read_browser_capture(store, user_id=uid,
                    dispatch_id=capture["dispatch_id"], device_id=device_id)
                if digest != capture.get("sha256") or len(image) != capture.get("bytes"):
                    raise ValueError("Browser capture receipt differs from stored original")
                # This private projection becomes one MCP image block, never
                # text in the model context or a public local-PC file path.
                result["_browser_image"] = {"type": "image", "mimeType": "image/png",
                    "data": base64.b64encode(image).decode("ascii")}
            except Exception:
                result = {**result, "status": "unavailable",
                          "code": "pc_browser_capture_unreadable",
                          "answer": "브라우저 캡처의 실제 이미지를 확인하지 못했습니다."}
    return result


#: A picture this lane can deliver through the image projection.
_IMAGE_READ_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp")


def _is_image_path(value) -> bool:
    return isinstance(value, str) and value.lower().endswith(_IMAGE_READ_SUFFIXES)


def _is_xlsx_list_request(arguments: Mapping) -> bool:
    path = arguments.get("path")
    return (isinstance(path, str) and path.lower().endswith(".xlsx")
            and not any(key in arguments for key in (
                "offset", "length", "start_line", "line_count", "page", "page_count", "sheet", "range"
            )))


def _pc_read_chunk_wire_arguments(arguments: Mapping) -> dict:
    """Preserve the exact closed read selectors on the existing Engine wire.

    The intake already rejects mixed or incomplete ranges. Extracting this
    projection keeps the public MCP handler below the structure ratchet's
    300-line function ceiling without widening any caller authority.
    """
    if _is_xlsx_list_request(arguments):
        return {"path": arguments["path"], "xlsx_list": True}
    if "start_line" in arguments:
        return {"path": arguments["path"],
                "start_line": arguments["start_line"], "line_count": arguments["line_count"]}
    if "page" in arguments:
        return {"path": arguments["path"],
                "page": arguments["page"], "page_count": arguments["page_count"]}
    if "sheet" in arguments:
        return {"path": arguments["path"],
                "sheet": arguments["sheet"], "range": arguments["range"]}
    chunk = {"path": arguments["path"], "offset": arguments.get("offset", 0)}
    if "length" in arguments:
        chunk["length"] = arguments["length"]
    return chunk


async def _stage_mcp_shell_run(
    store, *, uid, workspace_id, token_id, tool_name, retry_key, new_run_id,
):
    keys = _connector_scope(token_id=token_id)
    label = CONNECTOR_REQUEST_PREFIX + tool_name
    run_id = (keyed_shell_run_id(uid=uid, token_id=token_id, retry_key=retry_key)
              if retry_key is not None else new_run_id())
    conversation_id = await store.record_chat_pc_drive_run(
        user_id=uid, run_id=run_id, workspace_id=workspace_id, user_text=label,
        conversation_id=None, action="pc_files_query", title_prefix=CONNECTOR_RUN_TITLE_PREFIX, **keys, **({"retain_shell_receipt": True} if retry_key is not None else {}),
    )
    return run_id, conversation_id


async def _pc_write_attachment_lane(
    request, uid, device_id, token_id, session, subject_id, workspace_id,
    arguments, approval_id, new_run_id, append_notice,
):
    from .mcp_pc_attachment import execute_pc_write_attachment
    return await execute_pc_write_attachment(
        request, uid=uid, device_id=device_id, token_id=token_id,
        session=session, subject_id=subject_id, workspace_id=workspace_id,
        arguments=arguments, approval_id=approval_id, new_run_id=new_run_id,
        append_notice=append_notice if callable(append_notice) else None,
    )


async def _pc_not_ready(request, device_id, reason):
    """The refusal of a PC that is not ready; the words say more when its helper is silent."""
    from .chat_pc_errors import ChatPCDriveError

    words = "이 토큰의 PC에 접근할 수 없습니다."
    if reason == "device_offline":
        words = await offline_words(request.app.state, device_id, words)
    return ChatPCDriveError("chat_pc_target_unavailable", words, 403, cause=reason)


async def execute_mcp_pc_tool(request, principal, tool_name, arguments, *, approval=None):
    """Called only after PAT verification; an approval is an atomic-store result.

    principal and approval are server facts, never copied from MCP tool args.
    The external request deliberately carries an empty user-evidence list.
    Delegation is loaded afresh for this owner on every call.
    """
    # Resolve the interactive PC lane on first use. A name already patched on
    # this module wins; otherwise it is loaded here, so the app factory import
    # never pulls that lane into the Worker import graph.
    _lane = globals()

    def _pc(name):
        value = _lane.get(name)
        if value is None:
            from . import chat_pc_drive
            value = getattr(chat_pc_drive, name)
        return value

    ChatPCDriveError = _pc("ChatPCDriveError")
    _resolve_chat_owner = _pc("_resolve_chat_owner")
    _check_mesh_grant = _pc("_check_mesh_grant")
    pc_execution_readiness = _pc("pc_execution_readiness")
    _tool_arguments_for_plan = _pc("_tool_arguments_for_plan")
    _new_lane_run_id = _pc("_new_lane_run_id")
    _append_lane_notice = _pc("_append_lane_notice")
    chat_pc_plan_for_tool = _pc("chat_pc_plan_for_tool")
    resp, bundle = await _mcp_pc_tool_intake(
        request, principal, tool_name, arguments, approval,
    )
    if resp is not None:
        return resp
    uid = bundle["uid"]
    device_id = bundle["device_id"]
    token_id = bundle["token_id"]
    shell = bundle["shell"]
    arguments = bundle["arguments"]
    scope = bundle["scope"]
    tool_id = bundle["tool_id"]
    keys = bundle["keys"]
    browser = bundle["browser"]
    approval_id = bundle["approval_id"]
    device_chosen = bundle["device_chosen"]
    shell_enabled = bundle["shell_enabled"]
    shell_user_enabled = bundle["shell_user_enabled"]

    identity = {"user_id": uid, "device_id": device_id, "token_id": token_id}
    if shell and not shell_enabled:
        if tool_name != PC_SHELL_STOP_TOOL_NAME:
            return {"status": "tool_not_enabled", "answer": "이 도구는 현재 배포에서 꺼져 있습니다."}
        return await execute_pc_shell_stop(
            request, identity=identity, job_id=arguments["job_id"],
        )
    if shell and isinstance(arguments, Mapping) and arguments.get("mode") == "user" and not shell_user_enabled:
        return {"status": "tool_not_enabled", "answer": "이 모드는 현재 환경에서 사용할 수 없습니다.",
                "deny_reason": "pc_shell_user_mode_disabled"}

    session, subject_id, workspace_id = await resolve_connector_owner(request, uid, _resolve_chat_owner)
    if session is None or not subject_id:
        raise ChatPCDriveError("chat_pc_identity_unavailable", "사용자 정보를 확인하지 못했습니다.")
    bridge = getattr(request.app.state, "orchestration_bridge", None)
    store = getattr(request.app.state, "history_store", None)
    if store is None:
        raise ChatPCDriveError("chat_pc_files_unavailable", "PC 파일 도구를 현재 사용할 수 없습니다.")
    if shell:
        from .mcp_gateway_session import execute_session_tool
        session_result = await execute_session_tool(
            request, tool_name=tool_name, arguments=arguments, identity=identity,
            session=session, subject_id=subject_id, workspace_id=workspace_id)
        if session_result is not None:
            return session_result
    if shell and tool_name == PC_JOBS_RECENT_TOOL_NAME:
        return await execute_pc_jobs_recent(request, identity=identity, arguments=arguments)
    if shell and tool_name in {PC_SHELL_READ_TOOL_NAME, PC_SHELL_STOP_TOOL_NAME}:
        return await _shell_read_or_stop(
            request, tool_name=tool_name, identity=identity,
            subject_id=subject_id, arguments=arguments,
        )
    if shell:
        # #6717 후속: MCP는 토큰에 묶인 PC를 실행 대상으로 확정한다 — 저장된
        # 선택(다른 PC)과 토큰 device가 달라도 이 요청의 PC는 토큰이 증명한
        # 것이다. pc_work_context의 일반 핀 인자(#6793이 호출마다 고른 PC를
        # 넘길 때도 사용). 소유자 활성 링크·온라인·도구 가능·mesh grant는
        # 아래와 pc_work_context 내부에서 그대로 검사된다.
        context = await resolve_pc_work_context(
            request, owner_id=uid, workspace_id=workspace_id,
            session_id=session.session_id, selected_device_id=device_id,
            execution_device_id=device_id,
        )
        if context.selection_offline or context.selected_device_id != device_id:
            return {"status": "unavailable",
                    "code": "device_offline" if device_chosen else "pc_offline",
                    "answer": await offline_words(request.app.state, device_id, "선택한 PC가 꺼져 있음")}
        ready, reason = await pc_execution_readiness(
            request, session, owner_ref=uid, device_id=device_id,
            context=context, grant_check=_check_mesh_grant,
        )
        if not ready:
            raise await _pc_not_ready(request, device_id, reason)
        run_id, conversation_id = await _stage_mcp_shell_run(
            store, uid=uid, workspace_id=workspace_id, token_id=token_id,
            tool_name=tool_name, retry_key=arguments.get("retry_key"), new_run_id=_new_lane_run_id,
        )
        # 2026-11-04: the dispatch session is the connector's own Chat login
        # session (product b62) — the ownership-map lanes' identity RPC admits
        # it after the reviewed same-user bridge
        # (docs/operations/CONNECTOR_ENROLLMENT_CHAT_SESSION_BRIDGE_REVIEW_261104.md),
        # so the earlier b54-session requirement is no longer needed here.
        if tool_name == PC_SHELL_TOOL_NAME:
            result = await execute_pc_shell(
                request, session=session, uid=uid, subject_id=subject_id,
                workspace_id=workspace_id, device_id=device_id, token_id=token_id,
                run_id=run_id, conversation_id=conversation_id, arguments=arguments,
            )
        else:
            result = await execute_pc_shell_start(
                request, session=session, uid=uid, workspace_id=workspace_id,
                device_id=device_id, run_id=run_id, conversation_id=conversation_id,
                arguments=arguments,
            )
        result = {**result, "run_id": run_id}
        if ("retry_key" not in arguments
                and result.get("status") not in {"running", "queued", "completed"}):
            await _append_lane_notice(request, store, uid=uid, run_id=run_id,
                content=str(result.get("answer", "")), status="failed")
        return result
    context = await resolve_pc_work_context(request, owner_id=uid, workspace_id=workspace_id,
        session_id=session.session_id, selected_device_id=device_id,
        execution_device_id=device_id)
    if device_chosen and context.selection_offline:
        return {"status": "unavailable", "code": "device_offline",
                "answer": await offline_words(request.app.state, device_id, "선택한 PC가 꺼져 있음")}
    ready, reason = await pc_execution_readiness(
        request, session, owner_ref=uid, device_id=device_id,
        context=context, grant_check=_check_mesh_grant,
    )
    if not ready:
        raise await _pc_not_ready(request, device_id, reason)
    if tool_name == "pc_write_attachment": return await _pc_write_attachment_lane(request, uid, device_id, token_id, session, subject_id, workspace_id, arguments, approval_id, _new_lane_run_id, _append_lane_notice)
    if not isinstance(bridge, B62EngineOrchestrationBridge) or not bridge.ready:
        raise ChatPCDriveError("chat_pc_files_unavailable", "PC 파일 도구를 현재 사용할 수 없습니다.")
    # A caller that has never seen this PC's folders cannot name a relative
    # path, and one it does know the spelling of is absolute. Both are answered
    # from the same approved set the Engine's signed context call receives.
    folders = await _registered_folder_scope(
        request, tool_name=tool_name, session=session, user_id=uid, device_id=device_id,
    )
    if isinstance(folders, dict):
        return folders
    if tool_name == "pc_list" and "job_id" not in arguments:
        requested = arguments.get("path")
        text = requested.strip().replace("\\", "/") if isinstance(requested, str) else ""
        # No path and "/" name no folder at all; "." names one only when the
        # account has a single grant. Anything else would be a guess.
        if text in _PC_ROOT_LIST_PATHS or (text == "." and len(folders) > 1):
            if "cursor" in arguments:
                raise ValueError("A listing cursor requires its original folder")
            return _registered_folders_answer(folders)
    if folders:
        for key in ("path", "destination"):
            if key not in arguments:
                continue
            relative, where = _pc_relative_inside_roots(arguments[key], folders)
            if where == "outside":
                return _outside_registered_roots_answer(folders)
            if where == "root":
                if key == "path" and tool_name in _PC_ROOT_LIST_TOOLS:
                    # The registered root is the folder to work on. "등록된 폴더
                    # 목록" is the answer only when no folder was named at all.
                    row = _matched_root_row(arguments[key], folders)
                    if row is not None:
                        arguments[key] = _root_path_argument(row, folders)
                        continue
                return _outside_registered_roots_answer(folders)
            if relative is not None:
                arguments[key] = relative
    if "job_id" in keys and set(arguments) == {"job_id"}:
        # 2026-11-04: the first call may hand the dispatch back instead of
        # holding the MCP request open. The same tool continues it, and the
        # Engine still receives only that dispatch id on its signed wire.
        return await _resume_pc_files(
            request, uid=uid, subject_id=subject_id, device_id=device_id,
            token_id=token_id, tool_name=tool_name, scope=scope, tool_id=tool_id,
            job_id=arguments["job_id"], plan_builder=chat_pc_plan_for_tool,
            plan_arguments=_tool_arguments_for_plan,
        )
    browser_context = None
    if browser:
        from .mcp_browser_context import load_browser_context
        try:
            browser_context = await load_browser_context(store, principal)
        except Exception:
            browser_context = None
        if tool_name != "pc_browser_open" and browser_context is None:
            return {"status": "confirmation_required", "answer": "먼저 어느 웹페이지를 열까요? 주소를 알려 주세요.",
                    "confirmation_kind": "conversation", "browser_context_available": False}
    file_intent = bundle["file_intent"]
    run_id = file_intent[0] if file_intent is not None else _new_lane_run_id()
    # This history label is explicitly an external-tool event; it is never
    # submitted as user intent to the first-stage harness.
    label = CONNECTOR_REQUEST_PREFIX + tool_name
    conversation_id = await store.record_chat_pc_drive_run(user_id=uid, run_id=run_id,
        workspace_id=workspace_id, user_text=label,
        action="pc_browser_query" if browser else "pc_files_query", title_prefix=CONNECTOR_RUN_TITLE_PREFIX,
        **_connector_record_args(browser_context, token_id=token_id),
        **({"retain_shell_receipt": True} if file_intent is not None else {}))
    # #7065: pc_edit is the one tool whose plan is narrower than its scope, so
    # the plan is chosen by the tool that was asked for. Every other tool keeps
    # the scope's plan exactly as before (files_write still stages the three
    # write steps).
    if tool_name == "pc_read" and _is_image_path(arguments.get("path")):
        # A picture has no byte, line, page or sheet range in this lane. The
        # range reader is text-only: it would refuse the image bytes and answer
        # with a size, which reads like a successful metadata reply. Ignore the
        # selectors and read the whole file; delivery bounds apply downstream.
        arguments = {"path": arguments["path"]}
    plan_key = {"pc_edit": "files_edit", "pc_mkdir": "files_mkdir",
                "pc_search_contents": "files_search_contents",
                "pc_file_info": "files_info"}.get(tool_name, scope)
    if tool_name == "pc_read" and (
            _is_xlsx_list_request(arguments) or "offset" in arguments or "length" in arguments
            or "start_line" in arguments or "line_count" in arguments
            or "page" in arguments or "page_count" in arguments
            or "sheet" in arguments or "range" in arguments):
        # A range or XLSX metadata read uses the existing read-only chunk tool.
        plan_key, tool_id = "files_chunk", "claw.pc.read_file_chunk"
    if tool_name == "pc_search" and arguments.get("recursive") is True:
        # The recursive search tool accepts every grant when no path is named.
        # Without the flag this remains an immediate-folder name filter.
        plan_key, tool_id = "files_search", "claw.pc.search_files"
    plan = chat_pc_plan_for_tool(plan_key)
    wire_arguments = {key: value for key, value in arguments.items()
                      if key != "query" and key != "recursive"}
    if tool_name == "pc_list" and "depth" in arguments:
        wire_arguments = {**wire_arguments, "depth": arguments["depth"]}
    if tool_name == "pc_list" and "offset" in arguments:
        wire_arguments = {**wire_arguments, "offset": arguments["offset"]}
    if tool_name == "pc_read" and tool_id == "claw.pc.read_file_chunk":
        wire_arguments = _pc_read_chunk_wire_arguments(arguments)
    gateway = {"version": 1, "source": "mcp", "token_id": token_id,
        "request_id": "mcp_" + uuid.uuid4().hex, "tool_id": tool_id, "arguments": wire_arguments}
    if tool_name in MCP_FILE_RECEIPT_TOOLS:
        gateway["file_receipt"] = True
        if file_intent is not None:
            gateway["file_retry_fingerprint"] = file_intent[1]
    if browser_context is not None:
        gateway["browser_context"] = {"url": browser_context["url"]}
    from .member_grade_access import verified_pc_tool_limits
    grade_limits = await verified_pc_tool_limits(request, uid)
    _bind_gateway_limits(request, gateway, grade_limits)
    if approval_id is not None:
        gateway["approval_id"] = approval_id
    if tool_name in _SEARCH_TOOLS:
        # The gateway admits a search only with the query beside the tool id;
        # the query itself never travels as a path argument.
        gateway["search_query"] = arguments["query"]
    from .model_policy import resolve_model_policy
    from .task_modes import get_task_mode
    # Reuse the configured product profile required by admission. The gateway
    # driver is deterministic and never dispatches a model selection call.
    messages = [{"role": "assistant", "content": "External MCP transport request; not user speech."}]
    policy = resolve_model_policy(messages)
    try:
        outcome = await bridge.start(user_id=uid, messages=messages, skill=get_task_mode("auto"),
            model_id=policy.model_id, user_text=label, conversation_id=conversation_id,
            subject_id=subject_id, session_id=run_id, agent_plan=plan,
            tool_arguments=_tool_arguments_for_plan(plan, device_id),
            pc_action_context=[], pc_delegation=await load_pc_delegation(request, uid),
            pc_gateway=gateway)
    except B62OrchestrationError as exc:
        # The engine refused or could not be reached: no PC work was dispatched,
        # so the branch is named, and the run staged above ends here as failed.
        await _append_lane_notice(request, store, uid=uid, run_id=run_id, content=exc.user_message, status="failed")
        raise ChatPCDriveError("chat_pc_engine_unavailable", exc.user_message,
                               exc.status_code, cause=exc.code) from exc
    try:
        result = json.loads(outcome.answer)
    except (TypeError, ValueError):
        result = _invalid_engine_answer()
    if not isinstance(result, dict) or result.get("status") not in {
        "completed", "running", "queued", "confirmation_required", "failed",
        "unavailable",
    }:
        result = _invalid_engine_answer()
    # Bind the running dispatch to the initiating token before returning its ID.
    result = await _mcp_pc_tool_response(
        result, browser=browser, conversation_id=conversation_id,
        tool_name=tool_name, store=store, principal=principal,
        uid=uid, device_id=device_id, run_id=run_id,
    )
    # Only terminal outcomes settle the run. A keyed approval retry will reuse it.
    if result["status"] not in {"running", "queued"} and not (
        file_intent is not None and result["status"] == "confirmation_required"
    ):
        await _settle_tool_run(request, store, uid=uid, run_id=run_id, result=result,
                               append_notice=_append_lane_notice)
    return {**result, "run_id": run_id}


async def _settle_tool_run(request, store, *, uid, run_id, result, append_notice) -> None:
    """Close a connector run with the tool's own answer.

    The command's result closes the run the moment it arrives, which can be
    just before this answer is ready. The answer still belongs in the
    conversation, so when the run is already closed as completed it is stored
    beside the result instead of being dropped.
    """
    status = "completed" if result["status"] in {"completed", "confirmation_required"} else "failed"
    answer = str(result.get("answer", ""))
    if await append_notice(request, store, uid=uid, run_id=run_id, content=answer, status=status):
        return
    keep = getattr(store, "append_step_result_message", None)
    if status != "completed" or not answer or not callable(keep):
        return
    try:
        run = await store.get_claw_run(uid, run_id)
        if isinstance(run, dict) and run.get("status") == "completed":
            await keep(user_id=uid, run_id=run_id, message_id=run_id + "_notice", content=answer)
    except Exception:
        return


_RESUME_TOOL_IDENTITY = {
    "search_files": ("files_search", "claw.pc.search_files"),
    "search_contents": ("files_search_contents", "claw.pc.search_contents"),
    "list_files": ("files_list", "claw.pc.list_files"),
    "read_file": ("files", "claw.pc.read_file"),
    "read_file_chunk": ("files_chunk", "claw.pc.read_file_chunk"),
    "write_file": ("files_write", "claw.pc.write_file"),
    "edit_file": ("files_edit", "claw.pc.edit_file"),
}


def resume_tool_identity(tool_request_ref):
    """The (scope, tool_id) a job continuation must use, from the dispatch's
    own tool_request_ref (``run:tool_segment:digest``).

    A continuation carries only a job id, so the caller-derived tool_id falls
    back to the listing tool. The dispatch recorded the real one at staging
    time; this reads it back instead of guessing from the continuation.
    """
    if not isinstance(tool_request_ref, str):
        return None
    parts = tool_request_ref.rsplit(":", 2)
    if len(parts) != 3:
        return None
    return _RESUME_TOOL_IDENTITY.get(parts[1])


async def _resume_pc_files(
    request, *, uid, subject_id, device_id, token_id, tool_name, scope, tool_id,
    job_id, plan_builder, plan_arguments,
):
    """Continue the PC file dispatch an earlier call left running.

    The ownership rule is the one pc_shell_read already uses: the dispatch must
    belong to this user, to this MCP token (its audit receipt) and to the PC that
    ran it. Nothing new is staged, and the Engine is handed that dispatch id
    only, on the run it already owns - so the signed wire keeps its existing
    shape and the Chat route keeps its existing checks.
    """
    store = getattr(request.app.state, "history_store", None)
    mcp_store = getattr(request.app.state, "mcp_gateway_store", None)
    reader = getattr(store, "get_pc_output_dispatch_for_owner", None)
    owns = getattr(mcp_store, "owns_job_receipt", None)
    unavailable = {"status": "unavailable", "code": "pc_job_status_unavailable",
                   "answer": "PC 작업 상태를 확인하지 못했습니다."}
    if not callable(reader) or not callable(owns):
        return unavailable
    try:
        row = await reader(user_id=uid, dispatch_id=job_id)
    except Exception:
        return unavailable
    if (
        not isinstance(row, dict)
        or row.get("dispatch_id") != job_id
        or row.get("user_id") != uid
        or row.get("device_id") != device_id
        or row.get("kind") not in {"command", "read"}
    ):
        return {"status": "denied", "code": "pc_job_not_owned",
                "answer": "이 작업을 확인할 수 없습니다."}
    receipt_identity = {"user_id": uid, "device_id": device_id, "token_id": token_id}
    try:
        source_reader = getattr(mcp_store, "job_receipt_tool", None)
        if callable(source_reader):
            source_tool = await source_reader(identity=receipt_identity, job_id=job_id)
            owned = source_tool == tool_name and source_tool in MCP_FILE_RECEIPT_TOOLS | {"pc_file_info"}
        else:
            owned = await owns(identity=receipt_identity, job_id=job_id)
    except Exception:
        owned = False
    if not owned:
        # Another token's job is not this caller's work, even when the account
        # and the PC happen to match.
        return {"status": "denied", "code": "pc_job_not_owned",
                "answer": "이 작업을 확인할 수 없습니다."}
    if row["kind"] == "read" and row.get("state") == "done":
        # Ops issue 102: a finished large read is stored before the Engine is asked.
        from .mcp_pc_read_output import stage_read_output
        staged = await stage_read_output(request, uid=uid, subject_id=subject_id,
                                         device_id=device_id, dispatch_id=job_id)
        if staged is not None and "output_ref" not in staged:
            return {**staged, "resume": {"tool": tool_name, "argument": "job_id", "job_id": job_id}}
    run_id = row.get("run_id")
    # #8048: the first call may have staged a recursive search
    # (claw.pc.search_files) while this continuation only carries a job_id, so
    # the caller-derived tool_id falls back to claw.pc.list_files. Route by the
    # dispatch's own tool_request_ref (run:tool_segment:digest), never by the
    # continuation's arguments — a job_id names no tool, path or query.
    identity = resume_tool_identity(row.get("tool_request_ref"))
    if identity is not None:
        scope, tool_id = identity
    if tool_name in {"pc_write", "pc_edit"} or tool_id == "claw.pc.read_file_chunk" or (
        tool_name == "pc_read" and row["kind"] == "command" and identity is None
    ):
        result = await execute_pc_shell_read(
            request, identity=receipt_identity, subject_id=subject_id, arguments={"job_id": job_id},
        )
        if result.get("status") in {"queued", "running"}:
            result["resume"] = {"tool": tool_name, "argument": "job_id", "job_id": job_id}
        return result
    run_reader = getattr(store, "get_claw_run", None)
    try:
        run = await run_reader(uid, run_id) if callable(run_reader) else None
    except Exception:
        run = None
    conversation_id = run.get("conversation_id") if isinstance(run, dict) else None
    bridge = getattr(request.app.state, "orchestration_bridge", None)
    if (
        not isinstance(run_id, str) or not run_id
        or not isinstance(conversation_id, str) or not conversation_id
        or not isinstance(bridge, B62EngineOrchestrationBridge) or not bridge.ready
    ):
        return {**unavailable, "code": "pc_engine_unavailable"}
    from .model_policy import resolve_model_policy
    from .task_modes import get_task_mode
    plan = plan_builder(scope)
    gateway = {"version": 1, "source": "mcp", "token_id": token_id,
        "request_id": "mcp_" + uuid.uuid4().hex, "tool_id": tool_id,
        "arguments": {"job_id": job_id}}
    if tool_name in MCP_FILE_RECEIPT_TOOLS:
        gateway["file_receipt"] = True
    operation = row.get("job_operation")
    query = operation.get("search_query") if isinstance(operation, dict) else None
    if isinstance(query, str) and query and tool_id in {
        "claw.pc.list_files", "claw.pc.search_files", "claw.pc.search_contents",
    }:
        gateway["search_query"] = query
    elif tool_name == "pc_search" and tool_id == "claw.pc.list_files":
        # Older immediate searches did not record their filter. A full
        # directory listing would return entries outside the requested search.
        return {**unavailable, "code": "pc_job_search_query_unavailable"}
    from .member_grade_access import verified_pc_tool_limits
    grade_limits = await verified_pc_tool_limits(request, uid)
    _bind_gateway_limits(request, gateway, grade_limits)
    messages = [{"role": "assistant", "content": "External MCP transport request; not user speech."}]
    policy = resolve_model_policy(messages)
    try:
        try:
            outcome = await bridge.start(
                user_id=uid, messages=messages, skill=get_task_mode("auto"),
                model_id=policy.model_id, user_text=CONNECTOR_REQUEST_PREFIX + tool_name,
                conversation_id=conversation_id, subject_id=subject_id, session_id=run_id,
                agent_plan=plan, tool_arguments=plan_arguments(plan, device_id),
                pc_action_context=[], pc_delegation=await load_pc_delegation(request, uid),
                pc_gateway=gateway,
            )
        except B62OrchestrationError as exc:
            # The engine refused or could not be reached: no PC work was
            # dispatched. Name the branch; never report it as a PC file refusal.
            return {"status": "unavailable", "code": "chat_pc_engine_unavailable",
                    "answer": exc.user_message}
    except Exception as exc:
        return unavailable
    try:
        result = json.loads(outcome.answer)
    except (TypeError, ValueError):
        return unavailable
    if not isinstance(result, dict) or result.get("status") not in {
        "completed", "running", "queued", "failed", "unavailable",
    }:
        return unavailable
    receipt = result.get("job_id")
    if result["status"] in {"queued", "running"} and isinstance(receipt, str) and _JOB_RECEIPT_ID.fullmatch(receipt):
        if receipt != job_id:
            return await _mcp_pc_tool_response(
                result, browser=False, conversation_id=conversation_id, tool_name=tool_name,
                store=store, principal=None, uid=uid, device_id=device_id, run_id=run_id,
            )
        result["resume"] = {"tool": tool_name, "argument": "job_id", "job_id": job_id}
    elif result["status"] not in {"queued", "running"}:
        # The job this call came back for has ended, and so has its run. The
        # first call left it open because it only handed the job id back.
        notice = globals().get("_append_lane_notice")
        if notice is None:
            from .chat_pc_drive import _append_lane_notice as notice
        await _settle_tool_run(request, store, uid=uid, run_id=run_id, result=result,
                               append_notice=notice)
    return result
