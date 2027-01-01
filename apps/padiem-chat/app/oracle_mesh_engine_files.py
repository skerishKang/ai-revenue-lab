"""Engine PC file operations: admission, dispatch and verification."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import time
from datetime import datetime, timezone
from typing import Any
from starlette.requests import Request
from starlette.responses import JSONResponse
from .pc_dispatch_ttl import chat_pc_dispatch_ttl
from .pc_dispatch_wait import (
    SKIPPED_TURN_ENDED_ANSWER, dispatch_expired, pc_wait_block,
)
from .pc_share_timeout import share_command_prefix, share_roots_of
from .claw_pc_read_command import (
    is_office_name, pc_read_chunk_command, pc_read_length, pc_read_offset,
)
from .claw_pc_search_command import pc_search_mode, pc_search_query, pc_search_roots
from .claw_local_task_result_projection import result_message_id
from .history import HistoryForbidden
from .oracle_mesh_http import _response, _error
from .oracle_mesh_dispatch import _dispatch_workspace_id, dispatch_oracle_mesh_command_intent, dispatch_oracle_mesh_file_read_intent
from .oracle_mesh_engine_auth import _verify_engine_proof, _engine_pc_scope_claim, _engine_pc_files_owner, _engine_pc_files_target
from .oracle_mesh_pc_paths import _PC_FILES_SAFE_REF, _pc_files_pick_root, _PC_FILES_OPS, _pc_files_read_only, _PC_WRITE_OPS, _pc_files_claim_op, _pc_files_search_roots
from .oracle_mesh_pc_write import _pc_backup_dir, _pc_write_command
from .pc_file_write_direct import led_write_command, refused_change_path
from padiem_ai_core.pc_action_verification import pc_written_bytes
from padiem_ai_core.pc_file_result import mark_original_ref
from .oracle_mesh_pc_walk import list_pc_page, search_pc_page
from .pc_document_parser_ready import paired_document_parser_ready
from .oracle_mesh_engine_output import (
    _engine_pc_job_response, _engine_pc_output_call, _engine_pc_result_body,
)


logger = logging.getLogger(__name__)

#: The model-facing file tools one admitted scope ceiling allows. The context
#: response lists these, never a fixed read-only set: a write-scoped run must
#: show its write tools, or the model refuses work the server already admitted.
_PC_FILES_TOOLS_BY_OP = (
    ("list", "claw.pc.list_files"),
    ("read", "claw.pc.read_file"),
    ("read_chunk", "claw.pc.read_file_chunk"),
    ("search_name", "claw.pc.search_files"),
    ("search_content", "claw.pc.search_contents"),
    ("drives", "claw.pc.query_drives"),
    ("write", "claw.pc.write_file"),
    ("edit", "claw.pc.edit_file"),
    ("move", "claw.pc.move_file"),
    ("delete", "claw.pc.delete_file"),
    ("mkdir", "claw.pc.mkdir"),
)
#: The historical no-claim context named only the read tools, so a model-first
#: write turn saw "read only" before its first plan was admitted and refused
#: work the owner asked for. Context is discovery, never authority: every
#: dispatch still checks the signed claim, so name every tool this lane serves.
_PC_FILES_READ_CONTEXT_TOOLS = (
    "claw.pc.list_files",
    "claw.pc.read_file",
    "claw.pc.read_file_chunk",
    "claw.pc.search_files",
    "claw.pc.search_contents",
    "claw.pc.query_drives",
    "claw.pc.write_file",
    "claw.pc.edit_file",
    "claw.pc.move_file",
    "claw.pc.delete_file",
    "claw.pc.mkdir",
)


_PC_FILES_PHONE_COPY_TOOL = "claw.pc.copy_file"


def _pc_files_context_tools(scope_claim: dict | None, *, phone: bool = False) -> list[str]:
    """Tools the model may choose inside this run's signed scope claim.

    Without a claim yet (the first model-first step) the full lane vocabulary
    is listed because the claim is admitted with the decision that follows.
    With a claim, the ops list is the ceiling the dispatch will enforce, so
    the context names exactly those tools. The copy tool is handed only when
    the linked device is a phone; a PC never receives it.
    """
    if not isinstance(scope_claim, dict):
        tools = list(_PC_FILES_READ_CONTEXT_TOOLS)
    else:
        ops = scope_claim.get("ops")
        if not isinstance(ops, list):
            tools = []
        else:
            tools = [tool for op, tool in _PC_FILES_TOOLS_BY_OP if op in ops]
    if phone and _PC_FILES_PHONE_COPY_TOOL not in tools:
        tools.append(_PC_FILES_PHONE_COPY_TOOL)
    return tools


def _log_pc_files_identity(metrics: dict, started: float) -> None:
    """One line per engine-pc-files call: who, which device, which tool, how long.

    #21 follow-up: a load spike had to be traced by hand. This carries only a
    short account prefix, a short device prefix, the tool/step name and the
    elapsed milliseconds — no token, no path, no content.
    """
    uid = metrics.get("uid")
    device = metrics.get("device_id")
    tool = metrics.get("tool") or metrics.get("mode") or "-"
    ms = max(0, int(round((time.monotonic() - started) * 1000)))
    logger.info(
        "engine-pc-files account=%s device=%s tool=%s ms=%d",
        (uid[:6] if isinstance(uid, str) else "-") or "-",
        (device[:6] if isinstance(device, str) else "-") or "-",
        tool, ms,
    )


async def _engine_dispatch_status_read(reader, history_store, *, uid, dispatch_id, payload):
    """Read one dispatch, or wait for the queue result when the Engine asked to wait."""
    wait = payload.get("wait")
    if wait is not None:
        waiter = getattr(history_store, "wait_oracle_mesh_dispatch_for_owner", None)
        if callable(waiter):
            from .queue_store_proxy import QueueUnavailable
            try:
                row = await waiter(
                    user_id=uid, dispatch_id=dispatch_id, wait=wait,
                    seen_state=payload.get("seen_state", "pending"),
                )
            except QueueUnavailable as refused:
                if refused.status_code != 400:
                    raise
            else:
                return row, True
    return await reader(user_id=uid, dispatch_id=dispatch_id), False


def _listed_folder_fields(dispatch, roots):
    operation = dispatch.get("job_operation")
    if not isinstance(operation, dict) or operation.get("op") != "list":
        return {"file_path": dispatch.get("file_path")}
    path = operation.get("path")
    root = _pc_files_pick_root(roots, path) if isinstance(path, str) else None
    if root is None:
        return None
    label = root[0].replace("\\", "/").rstrip("/").upper()
    if len(label) == 2 and label.endswith(":") and path[:2].upper() == label:
        return {"file_path": path, "list_drive_verified": True}
    return {"file_path": path}


async def _engine_pc_files_call(
    request: Request, *, product: str, metrics: dict | None = None,
) -> JSONResponse:
    """One signed Engine call for the PC file context/dispatch/status/result."""
    resp, bundle = await _engine_pc_files_call_verify(request, product=product)
    if resp is not None:
        return resp
    scope_claim = bundle["scope_claim"]
    payload = bundle["payload"]
    requested_mode = bundle["requested_mode"]
    mode = bundle["mode"]
    selected = bundle["selected"]
    uid = bundle["uid"]
    session = bundle["session"]
    history_store = bundle["history_store"]
    run_row = bundle["run_row"]
    new_mode = bundle["new_mode"]
    resolved = bundle["resolved"]
    target = bundle["target"]
    roots = bundle["roots"]
    device_id = bundle["device_id"]
    if metrics is not None:
        metrics.update({
            "uid": uid,
            "device_id": device_id,
            "mode": mode,
            "tool": payload.get("op") if isinstance(payload, dict) else None,
        })

    if mode in ("context", "dispatch") and scope_claim is not None:
        scope_pinner = getattr(history_store, "pin_pc_run_scope", None)
        if not callable(scope_pinner):
            return _error(503, "pc_scope_store_unavailable")
        try:
            await scope_pinner(user_id=uid, run_id=payload["run_id"], claim=scope_claim)
        except HistoryForbidden:
            return _error(403, "pc_scope_frozen")
        except Exception:
            return _error(503, "pc_scope_store_unavailable")

    if mode == "context":
        # (A): the model is shown the owner's own names for the approved
        # folders, never a real path. One folder keeps the single-folder shape
        # the tools already speak; several arrive as a label list, and a call
        # must then name which one it means.
        labels = [root["label"] for root in roots]
        # The resolved target already proved this exact device belongs to the
        # caller. Check only its liveness receipt; do not resolve identity or
        # the account's device list a second time while building context.
        from .pc_work_context import _mesh_presence_online
        try:
            online = await _mesh_presence_online(
                request, device_id=device_id, now=datetime.now(timezone.utc),
            )
        except Exception:
            online = None
        if online is True:
            device_status = "configured"
        elif online is False:
            device_status = "offline"
        else:
            device_status = "unknown"
        return _response({
            "ok": True,
            "roots": [{"label": label} for label in labels],
            # Engine guard only. The model projection remains device/tools;
            # matching a saved absolute folder to a labeled relative tool path
            # must use these owner-verified roots, never guess a home directory.
            "delegation_roots": [{"label": root["label"], "path": root["path"]} for root in roots],
            "device": {
                "device_id": device_id,
                "device_kind": target.get("device_kind", "pc"),
                "status": device_status,
                "folder": {
                    "name": labels[0] if len(labels) == 1 else (target.get("label") or "PC"),
                    "relative_path": ".",
                },
                "online_verified": online is True,
            },
            "tools": _pc_files_context_tools(
                scope_claim, phone=target.get("device_kind") == "phone"),
            "run_id": payload["run_id"],
        })

    if mode == "dispatch" and isinstance(run_row, dict) and run_row.get("status") == "cancelled":
        return _error(409, "oracle_mesh_run_stopped")

    if requested_mode in ("read_output", "search_output", "store_output"):
        return await _engine_pc_output_call(
            history_store, payload=payload, uid=uid, device_id=device_id,
        )

    # The Engine has reached a real PC step for this proof- and owner-verified
    # run, so the conversation's staged row moves pending -> running. Status
    # only: no result_summary is ever passed, so a step in flight cannot be
    # mistaken for the run's answer, and the guarded write leaves a completed
    # run untouched. A lost projection must not fail the step that is running.
    # #21: a dispatch on a run already at running needs no second status write.
    # A status poll always projects running, so the running step is never lost
    # even when the dispatch leg already wrote it.
    already_running = isinstance(run_row, dict) and run_row.get("status") == "running"
    skip_running = already_running and mode == "dispatch"
    mark_running = getattr(history_store, "update_claw_run_status", None)
    if callable(mark_running) and not skip_running:
        try:
            await mark_running(uid, payload["run_id"], "running")
        except Exception:
            pass

    resp, _bundle = await _engine_pc_files_call_dispatch(
        request, payload=payload, requested_mode=requested_mode, mode=mode,
        scope_claim=scope_claim, roots=roots, selected=selected,
        session=session, uid=uid, target=target,
    )
    if resp is not None:
        return resp

    dispatch_id = payload.get("dispatch_id")
    if not isinstance(dispatch_id, str) or not 0 < len(dispatch_id) <= 128:
        return _error(400, "claw_engine_files_invalid_body")
    reader = getattr(history_store, "get_oracle_mesh_dispatch_for_owner", None)
    if not callable(reader):
        return _error(503, "oracle_mesh_unconfigured")
    try:
        dispatch, waited = await _engine_dispatch_status_read(
            reader, history_store, uid=uid, dispatch_id=dispatch_id, payload=payload,
        )
    except Exception:
        return _error(503, "oracle_mesh_dispatch_unavailable")
    kind = dispatch.get("kind") if isinstance(dispatch, dict) else None
    if (
        not isinstance(dispatch, dict)
        or dispatch.get("run_id") != payload["run_id"]
        or kind not in ("command", "read")
    ):
        return _error(404, "oracle_mesh_run_unavailable")
    if scope_claim is not None and kind == "read" and "read" not in scope_claim["ops"]:
        return _error(403, "pc_scope_denied")
    if new_mode:
        # The public row carries no device binding; the owner-scoped private
        # read is where it lives.
        private_reader = getattr(history_store, "get_pc_output_dispatch_for_owner", None)
        private = await private_reader(user_id=uid, dispatch_id=dispatch_id) if callable(private_reader) else None
        bound = private.get("device_id") if isinstance(private, dict) else dispatch.get("device_id")
        if bound != device_id:
            return _error(404, "oracle_mesh_run_unavailable")
    operation = dispatch.get("job_operation")
    if not isinstance(operation, dict) and mode == "result":
        job_reader = getattr(history_store, "get_pc_output_dispatch_for_owner", None)
        if callable(job_reader):
            try:
                job_row = await job_reader(user_id=uid, dispatch_id=dispatch_id)
            except Exception:
                job_row = None
            if isinstance(job_row, dict) and isinstance(job_row.get("job_operation"), dict):
                operation = job_row["job_operation"]
    state = dispatch.get("state")
    if state not in {"pending", "received", "store_failed", "done", "failed"}:
        return _error(503, "oracle_mesh_dispatch_unavailable")
    if requested_mode == "job_status":
        # #25: the wait block is a read-time judgment. An expired pending row was
        # never handed to a PC, so it is "not executed" and never "still queued".
        from .member_grade_access import verified_pc_tool_limits
        wait_limits = await verified_pc_tool_limits(request, uid)
        wait = pc_wait_block(dispatch, ask_user_after=wait_limits.ask_user_wait_seconds)
        expired = wait["state"] == "expired"
        result = {
            "job_id": dispatch_id,
            "state": "failed" if expired else (
                "running" if state == "pending" and dispatch.get("claimed") is True else state),
            "kind": kind, "termination": dispatch.get("termination"), "exit_code": dispatch.get("exit_code"),
            **({"operation": dispatch["job_operation"]} if isinstance(dispatch.get("job_operation"), dict) else {}),
            "wait": wait,
        }
        if expired and wait.get("code"):
            result["code"] = wait["code"]
            result["answer"] = SKIPPED_TURN_ENDED_ANSWER
        elif expired:
            result["code"] = "pc_dispatch_expired"
            result["answer"] = ("실행되지 않음(만료): 이 작업은 PC에 전달되지 않았습니다. "
                                "다시 요청해 주세요.")
        return _response({"ok": True, "result": result})
    folder = _listed_folder_fields(dispatch, roots)
    if folder is None:
        return _error(403, "pc_scope_denied")
    if mode == "command_status":
        return _response({
            "ok": True,
            "dispatch": {
                "dispatch_id": dispatch["dispatch_id"],
                "run_id": payload["run_id"],
                "kind": kind,
                "state": state,
                "result_sha256": dispatch.get("result_sha256"),
                "termination": dispatch.get("termination"),
                "exit_code": dispatch.get("exit_code"),
                # The continuation leg projects the finished listing against the
                # folder it was asked about; the Engine sent this path and is the
                # only reader of this response.
                **folder,
            },
        }, headers={"x-padiem-pc-status-wait": "1"} if waited else None)
    # A command result is ready only after a clean terminal row. A read keeps
    # its verified body on a failed row too (the executor's bounded
    # PADIEM_PC_FILE_ERROR marker), so the Engine can surface the same error
    # mapping instead of losing it to an empty outcome.
    if kind == "read":
        if state not in ("done", "failed"):
            return _error(409, "oracle_mesh_result_not_ready")
    elif state != "done" and not (requested_mode == "job_output" and state == "failed"):
        return _error(409, "oracle_mesh_result_not_ready")
    termination = dispatch.get("termination")
    exit_code = dispatch.get("exit_code")
    if termination not in (
        "exited", "no_exit_code", "output_too_large", "not_executed",
        "timed_out", "cancelled", "no_reply", "bad_reply",
    ):
        return _error(503, "oracle_mesh_original_unavailable")
    if exit_code is None:
        if termination not in (
            "timed_out", "no_reply", "no_exit_code", "not_executed",
            "output_too_large", "cancelled", "bad_reply",
        ):
            return _error(503, "oracle_mesh_original_unavailable")
    elif isinstance(exit_code, bool) or not isinstance(exit_code, int):
        return _error(503, "oracle_mesh_original_unavailable")
    from .member_grade_access import verified_pc_tool_limits
    tool_limits = await verified_pc_tool_limits(request, uid)
    body, output_error = await _engine_pc_result_body(
        history_store, uid=uid, payload=payload, dispatch=dispatch, run=run_row,
        device_id=device_id, mode=requested_mode, limits=tool_limits,
    )
    if output_error is not None:
        return output_error
    output_ref = body.get("output_ref")
    image_block = body["image"]
    if requested_mode == "job_output":
        page = await _engine_pc_output_call(
            history_store,
            payload={**payload, "mode": "read_output", "handle": output_ref["handle"]},
            uid=uid, device_id=device_id,
        )
        if page.status_code != 200:
            return page
        result = json.loads(page.body)["result"]
        # Job output carries the same image projection as a direct read.
        return _response({"ok": True, "result": {
            **result, "job_id": dispatch_id, "state": state, "output_ref": output_ref,
            "termination": termination, "exit_code": exit_code,
            **({"operation": dispatch["job_operation"]} if isinstance(dispatch.get("job_operation"), dict) else {}),
            **({"_pc_image": image_block} if image_block else {}),
            **({"content_is_image": dispatch["content_is_image"]}
               if isinstance(dispatch.get("content_is_image"), bool) else {}),
            **({"read_unbounded": True} if tool_limits.reads_unbounded else {}),
        }})
    return _response({
        "ok": True,
        "dispatch": {
            "dispatch_id": dispatch["dispatch_id"],
            "run_id": payload["run_id"],
            "kind": kind,
            "state": state,
            "result_sha256": dispatch["result_sha256"],
            # A continuation projects the finished listing against the folder it
            # was asked about; the Engine sent this path and is the only reader.
            "file_path": folder["file_path"],
            "content_sha256": body["content_sha256"],
            "content_bytes": body["content_bytes"],
            "wait": pc_wait_block(dispatch, ask_user_after=tool_limits.ask_user_wait_seconds),
            "output": body["output"],
            **({"_pc_image": image_block} if image_block else {}),
            **({"content_is_image": dispatch["content_is_image"]}
               if isinstance(dispatch.get("content_is_image"), bool) else {}),
            **({"read_unbounded": True} if tool_limits.reads_unbounded else {}),
            **({"output_ref": output_ref} if output_ref else {}),
            "termination": termination,
            "exit_code": exit_code,
            **({"operation": operation} if isinstance(operation, dict) else {}),
        },
    })


def _file_write_content(payload, job_operation):
    """Encode once and pin the expected bytes for a later write verification."""
    if payload["op"] != "write":
        return None, False, None
    content = payload.get("content")
    if not isinstance(content, str):
        return None, False, _error(422, "oracle_mesh_file_content_invalid")
    if "append" in payload and type(payload["append"]) is not bool:
        return None, False, _error(422, "oracle_mesh_file_mode_invalid")
    if "no_overwrite" in payload and type(payload["no_overwrite"]) is not bool:
        return None, False, _error(422, "oracle_mesh_file_mode_invalid")
    append = payload.get("append") is True
    path = payload.get("path")
    lowered = path.lower() if isinstance(path, str) else ""
    from padiem_ai_core.pc_write_formats import (
        suggested_write_label, suggested_write_path, unsupported_write_format_label,
    )

    unsupported = unsupported_write_format_label(path) if isinstance(path, str) else None
    if unsupported:
        return None, False, _error(
            422, "oracle_mesh_file_format_unsupported",
            f"{unsupported} 파일은 만들 수 없어요. 대신 `{suggested_write_path(path)}` 파일을 "
            f"{suggested_write_label(path)}로 저장해 주세요.",
        )
    if lowered.endswith(".docx"):
        if append:
            return None, False, _error(
                422, "oracle_mesh_file_docx_append_invalid",
                "워드(.docx) 파일은 덧붙이기로 저장할 수 없어요.",
            )
        from kagent.document_export import DocumentExportError, markdown_to_docx_bytes

        try:
            raw = markdown_to_docx_bytes(content)
        except DocumentExportError as exc:
            return None, False, _error(
                422, "oracle_mesh_file_docx_invalid", str(exc) or None,
            )
    elif lowered.endswith(".xlsx"):
        if append:
            return None, False, _error(
                422, "oracle_mesh_file_xlsx_append_invalid",
                "엑셀(.xlsx) 파일은 덧붙이기로 저장할 수 없습니다.",
            )
        from .markdown_xlsx import MarkdownTableError, markdown_tables_to_xlsx

        try:
            raw = markdown_tables_to_xlsx(content)
        except MarkdownTableError as exc:
            code = (
                "oracle_mesh_file_xlsx_table_missing"
                if exc.code == "no_table"
                else "oracle_mesh_file_xlsx_table_invalid"
            )
            return None, False, _error(422, code, str(exc) or None)
    else:
        # A new .ps1 with Korean text needs its BOM to run under Windows PowerShell
        # 5.1; a new UTF-8 CSV needs one so Excel shows Korean cells. The bytes
        # are fixed here, once: the command writes them, the pinned size and
        # digest describe them, and the verifier compares against them.
        raw = pc_written_bytes(path, content.encode("utf-8"), append=append)
    if job_operation is not None:
        job_operation.update(expected_bytes=len(raw), expected_sha256=hashlib.sha256(raw).hexdigest())
        if append:
            job_operation["mode"] = "append"
    return base64.b64encode(raw).decode("ascii"), append, None


async def _admin_can_create_write_parents(request: Request, uid: str) -> bool:
    from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS

    from .member_grade_access import verified_pc_tool_limits

    return (await verified_pc_tool_limits(request, uid)) is ADMIN_LIMITS


async def _prepare_pc_read_chunk_command(
    request, *, uid, target, selected, root, relative, payload, job_operation,
) -> str | None:
    """Validate selectors and prepare a read-only chunk command."""
    from .member_grade_access import verified_pc_tool_limits

    from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS
    read_limits = await verified_pc_tool_limits(request, uid)
    source_max_bytes = read_limits.read_max_bytes
    parser_ready = await paired_document_parser_ready(
        getattr(getattr(request, "app", None), "state", None),
        device_id=target.get("device_id") or target.get("node_ref") or selected or "",
    ) if is_office_name(relative) and "xlsx_list" not in payload else False
    if job_operation is not None:
        job_operation["selectors"] = {key: payload[key] for key in (
            "offset", "length", "start_line", "line_count", "page", "page_count", "sheet", "range", "xlsx_list",
        ) if key in payload}
    line_mode = "start_line" in payload or "line_count" in payload
    pdf_mode = "page" in payload or "page_count" in payload
    xlsx_mode = "sheet" in payload or "range" in payload
    xlsx_list_mode = "xlsx_list" in payload
    if sum((line_mode, pdf_mode, xlsx_mode, xlsx_list_mode)) > 1:
        return None
    if xlsx_list_mode:
        if (payload["xlsx_list"] is not True or not relative or not relative.lower().endswith(".xlsx")
                or "offset" in payload or "length" in payload):
            return None
        command = pc_read_chunk_command(
            root=root, relative=relative, source_max_bytes=source_max_bytes, xlsx_list=True)
    elif pdf_mode or xlsx_mode:
        from padiem_ai_core.pc_document_selectors import valid_pdf_selection, valid_xlsx_selection
        if ("offset" in payload or "length" in payload or not relative
                or (pdf_mode and not valid_pdf_selection(
                    payload.get("page"), payload.get("page_count"),
                    max_page_count=read_limits.read_pdf_max_pages))
                or (xlsx_mode and not valid_xlsx_selection(
                    payload.get("sheet"), payload.get("range"),
                    max_cells=read_limits.read_xlsx_max_cells))):
            return None
        try:
            command = pc_read_chunk_command(
                root=root, relative=relative, source_max_bytes=source_max_bytes,
                parser_ready=parser_ready,
                selection_unbounded=read_limits is ADMIN_LIMITS,
                **({"page": payload["page"], "page_count": payload["page_count"]}
                   if pdf_mode else {"sheet": payload["sheet"], "cell_range": payload["range"]}))
        except ValueError:
            return None
    elif line_mode:
        start_line, count = payload.get("start_line"), payload.get("line_count")
        if (not relative or "offset" in payload or "length" in payload
                or type(start_line) is not int or not 1 <= start_line <= (1 << 40)
                or type(count) is not int or not 1 <= count <= 1000):
            return None
        try:
            command = pc_read_chunk_command(
                root=root, relative=relative, start_line=start_line, line_count=count,
                parser_ready=parser_ready)
        except ValueError:
            return None
    else:
        offset = pc_read_offset(payload.get("offset"))
        length = pc_read_length(payload.get("length"))
        if offset is None or length is None or not relative:
            return None
        command = pc_read_chunk_command(
            root=root, relative=relative, offset=offset, length=length,
            source_max_bytes=source_max_bytes, parser_ready=parser_ready,
        )
    return command


async def _stage_phone_file_job(
    request: Request, *, gateway_op: dict, short_op: str, payload: dict,
    requested_mode: str, selected: str | None, session: Any, uid: str,
    command_workspace: str, tool_call_ref: str, target: dict,
    read_only: bool, retry: dict,
) -> JSONResponse:
    """#9758: stage ONE structured file job for a phone link, on the command lane.

    The row stays a kind="command" dispatch (the queue and result legs need
    no new kind); the gateway operation rides in the command text as JSON
    and the short operation marks the row as a phone file job. The phone
    connector runs the JSON operation with filesystem calls and refuses
    every shell job, so a phone never executes a command line.
    """
    operation: dict[str, Any] = {"op": short_op, "path": payload.get("path"), "phone_file": True}
    if short_op in ("move", "copy"):
        operation["destination"] = payload.get("destination")
    if short_op == "search":
        operation["search_query"] = pc_search_query(payload.get("query"))
    response = await dispatch_oracle_mesh_command_intent(
        request, command=json.dumps(gateway_op, ensure_ascii=False, sort_keys=True),
        wire={"run_id": payload["run_id"], "device_id": selected,
              "confirmed": payload.get("confirmed") is True},
        trusted_owner=(session, uid, command_workspace),
        tool_call_ref=tool_call_ref, files_target=target,
        read_only=read_only, job_operation=operation,
        background=requested_mode == "job_start", **retry,
    )
    return _engine_pc_job_response(response, requested_mode)


async def _phone_files_dispatch(
    request: Request, *, payload: dict, op: str, search_mode: str | None,
    roots: list, selected: str | None, session: Any, uid: str, target: dict,
    requested_mode: str,
) -> JSONResponse:
    """#9758: one phone operation, staged structured or refused here.

    The picking and refusals mirror the PC branches they replace; the only
    differences are the ones the phone lane owns: no shell command is built,
    a move needs the confirmation the upstream approval already gave (an
    explicit unconfirmed marker refuses), and search keeps to its first
    resolved root.
    """
    if op not in ("list", "read", "search", "move", "copy") or (
            op == "search" and search_mode == "content"):
        return _error(422, "pc_phone_unsupported", "휴대폰은 이 작업을 지원하지 않습니다.")
    tool_call_ref = payload.get("tool_call_ref")
    if (not isinstance(tool_call_ref, str) or _PC_FILES_SAFE_REF.fullmatch(tool_call_ref) is None
            or tool_call_ref.startswith("orig_")):
        return _error(422, "oracle_mesh_file_call_invalid")
    command_workspace = await _dispatch_workspace_id(request, uid, session)
    if not command_workspace:
        return _error(503, "oracle_mesh_workspace_unavailable")
    retry = {"file_retry_fingerprint": payload["file_retry_fingerprint"]} \
        if "file_retry_fingerprint" in payload else {}
    if op == "search":
        search_roots = _pc_files_search_roots(roots, payload.get("path"))
        if search_roots is None:
            return _error(422, "oracle_mesh_file_path_invalid")
        if pc_search_roots(search_roots) is None:
            return _error(503, "oracle_mesh_file_root_unavailable")
        query = pc_search_query(payload.get("query"))
        if query is None:
            return _error(422, "oracle_mesh_file_search_invalid")
        return await _stage_phone_file_job(
            request,
            gateway_op={"op": "claw.pc.search_files", "path": search_roots[0]["path"],
                        "name_contains": query},
            short_op=op, payload=payload, requested_mode=requested_mode,
            selected=selected, session=session, uid=uid,
            command_workspace=command_workspace, tool_call_ref=tool_call_ref,
            target=target, read_only=True, retry=retry,
        )
    picked = _pc_files_pick_root(roots, payload.get("path"))
    if picked is None:
        return _error(422, "oracle_mesh_file_path_invalid")
    root, relative = picked
    resolved = root.rstrip("/") + ("/" + relative if relative else "")
    if op == "read":
        if not relative:
            return _error(422, "oracle_mesh_file_path_invalid")
        return await _stage_phone_file_job(
            request, gateway_op={"op": "claw.pc.read_file", "path": resolved},
            short_op=op, payload=payload, requested_mode=requested_mode,
            selected=selected, session=session, uid=uid,
            command_workspace=command_workspace, tool_call_ref=tool_call_ref,
            target=target, read_only=True, retry=retry,
        )
    if op in ("move", "copy"):
        if payload.get("confirmed") is not True:
            return _error(403, f"pc_phone_{op}_unconfirmed", "파일 작업 확인을 먼저 받아 주세요.")
        picked_destination = _pc_files_pick_root(roots, payload.get("destination"))
        if picked_destination is None:
            return _error(422, "oracle_mesh_file_path_invalid")
        destination_root, destination_relative = picked_destination
        if destination_root != root or not destination_relative:
            return _error(422, "oracle_mesh_file_path_invalid")
        destination_path = destination_root.rstrip("/") + "/" + destination_relative
        return await _stage_phone_file_job(
            request,
            gateway_op={"op": f"claw.pc.{op}_file", "path": resolved,
                        "destination": destination_path, "confirmed": True},
            short_op=op, payload=payload, requested_mode=requested_mode,
            selected=selected, session=session, uid=uid,
            command_workspace=command_workspace, tool_call_ref=tool_call_ref,
            target=target, read_only=False, retry=retry,
        )
    from .member_grade_access import verified_pc_tool_limits

    tool_limits = await verified_pc_tool_limits(request, uid)
    depth = payload.get("depth", 1)
    list_max_depth = getattr(tool_limits, "list_max_depth", None)
    if type(depth) is not int or depth < 1 or (
            list_max_depth is not None and depth > list_max_depth):
        return _error(422, "oracle_mesh_file_depth_invalid")
    if payload.get("recursive") is True:
        return _error(422, "oracle_mesh_file_recursive_unsupported")
    offset = payload.get("offset", 0)
    if type(offset) is not int or offset < 0:
        return _error(422, "oracle_mesh_file_offset_invalid")
    return await _stage_phone_file_job(
        request,
        gateway_op={"op": "claw.pc.list_files", "path": resolved,
                    "depth": depth, "offset": offset},
        short_op=op, payload=payload, requested_mode=requested_mode,
        selected=selected, session=session, uid=uid,
        command_workspace=command_workspace, tool_call_ref=tool_call_ref,
        target=target, read_only=True, retry=retry,
    )


async def _engine_pc_files_call_dispatch(
    request: Request, *, payload: dict, requested_mode: str, mode: str,
    scope_claim: dict | None, roots: list, selected: str | None,
    session: Any, uid: str, target: dict,
) -> tuple[JSONResponse | None, dict[str, object]]:
    """Authorize the file target and return the durable dispatch receipt."""
    if mode == "dispatch":
        op = payload.get("op")
        if op not in _PC_FILES_OPS:
            return _error(422, "oracle_mesh_file_op_invalid"), {}
        search_mode = pc_search_mode(payload.get("search_mode")) if op == "search" else None
        claim_op = _pc_files_claim_op(op, search_mode)
        if claim_op is None:
            return _error(422, "oracle_mesh_file_search_invalid"), {}
        # The independently signed ceiling is enforced before either dispatch
        # constructor. The existing owner/path/size/idempotency checks follow.
        if scope_claim is not None and claim_op not in scope_claim["ops"]:
            return _error(403, "pc_scope_denied"), {}
        # #9758: a phone link takes list/read/search/move only, staged as
        # structured file jobs by the helper below; anything else is
        # answered there before any job exists for the device.
        if target.get("device_kind") == "phone":
            phone_response = await _phone_files_dispatch(
                request, payload=payload, op=op, search_mode=search_mode, roots=roots,
                selected=selected, session=session, uid=uid, target=target,
                requested_mode=requested_mode,
            )
            return phone_response, {}
        if op == "copy":
            # Copy is a phone-only step; the PC lane never runs it.
            return _error(422, "oracle_mesh_file_op_invalid"), {}
        search_roots = None
        if op == "search":
            # No folder named means every approved root, in order: the owner's
            # grant is the whole set, so a search never has to guess one and is
            # never refused for not naming one.
            search_roots = _pc_files_search_roots(roots, payload.get("path"))
            if search_roots is None:
                return _error(422, "oracle_mesh_file_path_invalid"), {}
            if pc_search_roots(search_roots) is None:
                return _error(503, "oracle_mesh_file_root_unavailable"), {}
            root = relative = None
        else:
            picked = _pc_files_pick_root(roots, payload.get("path"))
            if picked is None:
                return _error(422, "oracle_mesh_file_path_invalid"), {}
            root, relative = picked
            if op == "read" and not relative:
                return _error(422, "oracle_mesh_file_path_invalid"), {}
        tool_call_ref = payload.get("tool_call_ref")
        if (
            not isinstance(tool_call_ref, str)
            or _PC_FILES_SAFE_REF.fullmatch(tool_call_ref) is None
            or tool_call_ref.startswith("orig_")
        ):
            return _error(422, "oracle_mesh_file_call_invalid"), {}
        command_workspace = await _dispatch_workspace_id(request, uid, session)
        if not command_workspace:
            return _error(503, "oracle_mesh_workspace_unavailable"), {}
        track_result = requested_mode == "job_start" or payload.get("mcp_job_result") is True
        retry = {"file_retry_fingerprint": payload["file_retry_fingerprint"]} if "file_retry_fingerprint" in payload else {}
        path_text = payload.get("path")
        xlsx_write = op == "write" and isinstance(path_text, str) and path_text.lower().endswith(".xlsx")
        docx_write = op == "write" and isinstance(path_text, str) and path_text.lower().endswith(".docx")
        job_operation = {"op": op, "path": payload["path"]} if (track_result or xlsx_write or docx_write) else None
        if op in _PC_WRITE_OPS:
            # One write step, one account. The path the PC will change is built
            # the way the listing builds its folder - the root the server picked
            # plus the relative path the caller named - so a request never
            # carries an absolute target of its own.
            if refused_change_path(relative):
                return _error(422, "oracle_mesh_file_path_invalid"), {}
            resolved = root.rstrip("/") + ("/" + relative if relative else "")
            content_b64, append, error = _file_write_content(payload, job_operation)
            if error is not None:
                return error, {}
            old_text_b64 = new_text_b64 = None
            if op == "edit":
                # #7065: the two byte sequences are carried the same way the
                # write carries its bytes, so no console code page or quoting
                # rule can change what is searched for or what is written.
                old_text, new_text = payload.get("old_text"), payload.get("new_text")
                if not isinstance(old_text, str) or not isinstance(new_text, str):
                    return _error(422, "oracle_mesh_file_edit_invalid"), {}
                if not old_text:
                    return _error(422, "oracle_mesh_file_edit_invalid"), {}
                replace_all = payload.get("replace_all")
                if not isinstance(replace_all, bool):
                    return _error(422, "oracle_mesh_file_edit_invalid"), {}
                if job_operation is not None:
                    job_operation["edit"] = True
                old_text_b64 = base64.b64encode(old_text.encode("utf-8")).decode("ascii")
                new_text_b64 = base64.b64encode(new_text.encode("utf-8")).decode("ascii")
            destination_path = None
            if op == "move":
                picked_destination = _pc_files_pick_root(roots, payload.get("destination"))
                if picked_destination is None:
                    return _error(422, "oracle_mesh_file_path_invalid"), {}
                destination_root, destination_relative = picked_destination
                if destination_root != root or not destination_relative or refused_change_path(destination_relative):
                    # A move stays inside the folder this link was granted, and
                    # never onto the granted root itself: replacing a whole
                    # folder is not what moving one file means.
                    return _error(422, "oracle_mesh_file_path_invalid"), {}
                destination_path = destination_root.rstrip("/") + "/" + destination_relative
                if job_operation is not None:
                    job_operation["destination"] = payload["destination"]
            command = led_write_command(
                _pc_write_command,
                op=op,
                root=root,
                target=resolved,
                backup_dir=_pc_backup_dir(
                    root, datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                ),
                relative=relative,
                destination=destination_path,
                content_b64=content_b64,
                old_text_b64=old_text_b64,
                new_text_b64=new_text_b64,
                append=append,
                replace_all=bool(payload.get("replace_all")),
                allow_create_parents=op == "write" and await _admin_can_create_write_parents(request, uid),
                no_overwrite=(op == "write" and not append and payload.get("no_overwrite") is True),
            )
            response = await dispatch_oracle_mesh_command_intent(
                request, command=command,
                wire={
                    "run_id": payload["run_id"],
                    "device_id": selected,
                    "confirmed": True,
                },
                trusted_owner=(session, uid, command_workspace),
                tool_call_ref=tool_call_ref,
                files_target=target,
                background=requested_mode == "job_start",
                job_operation=job_operation, **retry,
            )
            return _engine_pc_job_response(response, requested_mode), {}
        if op == "read":
            # #5015: the read reuses the existing kind="read" MeshCentral
            # download lane. No shell command is built for it.
            read_call_ref = tool_call_ref
            if is_office_name(relative):
                if len(read_call_ref) > 123:  # tier-limit-keep: 3 reserve original prefix
                    return _error(422, "oracle_mesh_file_call_invalid"), {}
                read_call_ref = mark_original_ref(read_call_ref)
            response = await dispatch_oracle_mesh_file_read_intent(
                request,
                wire={
                    "run_id": payload["run_id"],
                    "device_id": selected,
                    "confirmed": True,
                },
                trusted_owner=(session, uid, command_workspace),
                tool_call_ref=read_call_ref,
                target=target,
                root=root,
                relative=relative,
                background=requested_mode == "job_start",
                job_operation=job_operation, **retry,
            )
            return _engine_pc_job_response(response, requested_mode), {}
        if op == "read_chunk":
            command = await _prepare_pc_read_chunk_command(
                request, uid=uid, target=target, selected=selected, root=root,
                relative=relative, payload=payload, job_operation=job_operation,
            )
            if command is None:
                return _error(422, "oracle_mesh_file_range_invalid"), {}
            return await dispatch_oracle_mesh_command_intent(
                request, command=share_command_prefix([root]) + command,
                wire={
                    "run_id": payload["run_id"],
                    "device_id": selected,
                    "confirmed": True,
                },
                trusted_owner=(session, uid, command_workspace),
                tool_call_ref=tool_call_ref,
                files_target=target,
                read_only=True,
                share_roots=share_roots_of([root]),
                job_operation=job_operation, **retry,
            ), {}
        from .member_grade_access import verified_pc_tool_limits

        tool_limits = await verified_pc_tool_limits(request, uid)
        walk_device = target.get("device_id") or target.get("node_ref") or selected or ""
        if op == "search":
            query = pc_search_query(payload.get("query"))
            if query is None:
                return _error(422, "oracle_mesh_file_search_invalid"), {}
            if job_operation is not None:
                job_operation["search_query"] = query
            try:
                command = search_pc_page(
                    payload=payload, roots=search_roots, query=query, mode=search_mode,
                    limits=tool_limits, owner=uid, device=walk_device, approved=roots,
                    legacy_device=selected or "", request_ref=tool_call_ref,
                    parser_ready=(await paired_document_parser_ready(
                        getattr(getattr(request, "app", None), "state", None),
                        device_id=walk_device,
                    ) if search_mode == "content" else False),
                )
            except ValueError:
                return _error(422, "oracle_mesh_file_search_invalid"), {}
            # #106: the recorded search a later page or a stop of this cursor is filled from.
            from .pc_search_cursor import history_of, remember_search_call
            await remember_search_call(history_of(request), uid=uid, tool_call_ref=tool_call_ref,
                                       query=query, path=payload.get("path"), mode=search_mode,
                                       keyed_run_id=payload["run_id"] if retry else None)
            return await dispatch_oracle_mesh_command_intent(
                request, command=command,
                wire={
                    "run_id": payload["run_id"],
                    "device_id": selected,
                    "confirmed": True,
                },
                trusted_owner=(session, uid, command_workspace),
                tool_call_ref=tool_call_ref,
                files_target=target,
                read_only=True,
                share_roots=share_roots_of(search_roots),
                job_operation=job_operation, **retry,
            ), {}
        if job_operation is not None and "mcp_search_query" in payload:
            job_operation["search_query"] = payload["mcp_search_query"]
        depth = payload.get("depth", 1)
        if type(depth) is not int or depth < 1 or (
            tool_limits.list_max_depth is not None and depth > tool_limits.list_max_depth
        ):
            return _error(422, "oracle_mesh_file_depth_invalid"), {}
        recursive = payload.get("recursive")
        if "recursive" in payload and type(recursive) is not bool:
            return _error(422, "oracle_mesh_file_recursive_invalid"), {}
        if recursive is True:
            # This leg carries no name fragment, and the recursive builder
            # refuses to walk without one. A recursive name search travels as
            # the search op instead, so the flag is refused here by name rather
            # than left to fail inside the builder.
            return _error(422, "oracle_mesh_file_recursive_unsupported"), {}
        try:
            command = list_pc_page(
                payload=payload, root=root, relative=relative, limits=tool_limits,
                owner=uid, device=walk_device, request_ref=tool_call_ref,
            )
        except ValueError:
            return _error(422, "oracle_mesh_file_offset_invalid" if "cursor" not in payload
                          else "oracle_mesh_file_cursor_invalid"), {}
        response = await dispatch_oracle_mesh_command_intent(
            request, command=command,
            wire={
                "run_id": payload["run_id"],
                "device_id": selected,
                "confirmed": True,
            },
            trusted_owner=(session, uid, command_workspace),
            tool_call_ref=tool_call_ref,
            files_target=target,
            # #7602: only a read is handed out again after a run-out lease.
            read_only=_pc_files_read_only(op),
            share_roots=share_roots_of([root]),
            background=requested_mode == "job_start",
            job_operation=job_operation, **retry,
        )
        return _engine_pc_job_response(response, requested_mode), {}
    return None, {}


async def _engine_pc_files_call_verify(
    request: Request, *, product: str,
) -> tuple[JSONResponse | None, dict[str, object]]:
    """서명·본문 파싱·모드 검증·소유자/대상 확인 구간.

    본문은 리팩터 전 `_engine_pc_files_call`의 연속 구간을 글자 그대로 옮긴다.
    검사 순서와 실패 응답, await 순서를 그대로 지킨다.
    """
    raw, proof_error = await _verify_engine_proof(request, max_body_bytes=None)
    if proof_error is not None or raw is None:
        return (proof_error if proof_error is not None else _error(
            401, "claw_engine_proof_required",
        )), {}
    scope_claim, scope_error = _engine_pc_scope_claim(request, raw, product=product)
    if scope_error is not None:
        return scope_error, {}
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return _error(400, "claw_engine_files_invalid_body"), {}
    if not isinstance(payload, dict):
        return _error(400, "claw_engine_files_invalid_body"), {}
    requested_mode = mode = payload.get("mode")
    # Only the dispatch leg has optional fields today; every other leg is exact.
    optional = set()
    if mode == "context":
        expected = {"subject_id", "run_id", "device_id", "mode"}
    elif mode == "dispatch":
        expected = {
            "subject_id", "run_id", "device_id", "op", "path",
            "tool_call_ref", "mode",
        }
        # A write names its bytes and a move names where the file lands. Nothing
        # else may add a field, and the operation itself is validated below.
        # A search names its query and which side of the file it looks at.
        extra_fields = {"write": {"content"}, "move": {"destination"},
                        "copy": {"destination"},
                        "edit": {"old_text", "new_text", "replace_all"},
                        "search": {"query", "search_mode"},
                        "read_chunk": ({"xlsx_list"} if "xlsx_list" in payload else {"page", "page_count"} if (
                            "page" in payload or "page_count" in payload
                        ) else {"sheet", "range"} if (
                            "sheet" in payload or "range" in payload
                        ) else {"start_line", "line_count"} if (
                            "start_line" in payload or "line_count" in payload
                        ) else {"offset", "length"})}
        # #7603: a write may name the append spelling. It is its own boolean
        # because `mode` in this body already names the transport leg.
        # #8953 4B: a search page names its cursor and size only when it pages.
        optional_fields = {
            "write": {"append", "no_overwrite"}, "search": {"cursor", "page_size", "cancel"},
            "list": {"depth", "offset", "cursor", "recursive"},
            # #9758: a move or copy may carry its confirmation word; the phone
            # lane requires true, the PC lane ignores it.
            "move": {"confirmed"}, "copy": {"confirmed"},
        }
        named = payload.get("op")
        if isinstance(named, str) and named in extra_fields:
            expected = expected | extra_fields[named]
        if isinstance(named, str) and named in optional_fields:
            optional = optional_fields[named]
        else:
            optional = set()
        if "mcp_job_result" in payload:
            if (scope_claim is None or payload["mcp_job_result"] is not True
                    or named not in (*_PC_WRITE_OPS, "read_chunk", "list", "search")):
                return _error(400, "claw_engine_files_invalid_body"), {}
            optional = optional | {"mcp_job_result"}
            if named == "list" and "mcp_search_query" in payload:
                query = payload["mcp_search_query"]
                if not isinstance(query, str) or not query.strip():
                    return _error(400, "claw_engine_files_invalid_body"), {}
                optional = optional | {"mcp_search_query"}
        if "file_retry_fingerprint" in payload:
            from padiem_ai_core.pc_file_receipts import valid_file_fingerprint

            if (scope_claim is None or named not in {"read", "read_chunk", "list", "search", "write", "edit"}
                    or not valid_file_fingerprint(payload["file_retry_fingerprint"])
                    or (named != "read" and payload.get("mcp_job_result") is not True)):
                return _error(400, "claw_engine_files_invalid_body"), {}
            optional = optional | {"file_retry_fingerprint"}
    elif mode == "job_start":
        expected = {"subject_id", "run_id", "device_id", "mode", "operation", "tool_call_ref"}
    elif mode == "job_status":
        expected = {"subject_id", "run_id", "device_id", "mode", "job_id"}
    elif mode == "job_output":
        expected = {"subject_id", "run_id", "device_id", "mode", "job_id", "offset", "length"}
    elif mode == "read_output":
        expected = {"subject_id", "run_id", "device_id", "mode", "handle", "offset", "length"}
    elif mode == "search_output":
        expected = {"subject_id", "run_id", "device_id", "mode", "handle", "query"}
    elif mode == "store_output":
        expected = {"subject_id", "run_id", "device_id", "mode", "output", "source", "tool_call_ref"}
    elif mode in ("command_status", "result"):
        expected = {"subject_id", "run_id", "dispatch_id", "mode"}
        if mode == "command_status" and "wait" in payload:
            optional = {"wait", "seen_state"}
    else:
        return _error(400, "claw_engine_files_invalid_body"), {}
    if not (expected <= set(payload) <= expected | optional):
        return _error(400, "claw_engine_files_invalid_body"), {}
    if requested_mode == "command_status" and "wait" in payload:
        wait = payload.get("wait")
        seen = payload.get("seen_state", "pending")
        if (isinstance(wait, bool) or not isinstance(wait, (int, float))
                or not math.isfinite(float(wait)) or wait <= 0
                or not isinstance(seen, str)
                or seen not in ("pending", "received", "store_failed", "done", "failed")):
            return _error(400, "claw_engine_files_invalid_body"), {}
    if not all(
        isinstance(payload.get(name), str) and 0 < len(payload[name]) <= 512
        for name in ("subject_id", "run_id")
    ):
        return _error(400, "claw_engine_files_invalid_body"), {}
    if requested_mode == "job_start":
        operation = payload.get("operation")
        if not isinstance(operation, dict) or operation.get("op") not in _PC_FILES_OPS:
            return _error(422, "oracle_mesh_file_op_invalid"), {}
        op = operation["op"]
        operation_fields = ({"op", "path"}
                            | ({"content"} if op == "write" else
                               {"old_text", "new_text", "replace_all"} if op == "edit" else
                               {"destination"} if op in ("move", "copy") else set()))
        operation_optional = ({"mode"} if op == "write" else
                              {"confirmed"} if op in ("move", "copy") else set())
        if not (operation_fields <= set(operation)
                <= operation_fields | operation_optional):
            return _error(400, "claw_engine_files_invalid_body"), {}
        # The operation's own `mode` is the write spelling (overwrite/append),
        # not this body's transport leg. It must never replace the leg name,
        # and an append must reach the dispatch below as the `append` boolean:
        # dropping it here would turn a requested append into an overwrite.
        operation = dict(operation)
        write_mode = operation.pop("mode", None)
        if write_mode not in (None, "overwrite", "append"):
            return _error(422, "oracle_mesh_file_mode_invalid"), {}
        payload = {**payload, **operation}
        if write_mode == "append":
            payload["append"] = True
        mode = "dispatch"
    elif requested_mode in ("job_status", "job_output"):
        payload["dispatch_id"] = payload["job_id"]
        mode = "command_status" if requested_mode == "job_status" else "result"
    new_mode = requested_mode in {"job_start", "job_status", "job_output", "read_output", "search_output", "store_output"}
    if new_mode and scope_claim is None:
        return _error(403, "pc_scope_required"), {}
    if new_mode and (not isinstance(payload.get("device_id"), str) or not payload["device_id"]):
        return _error(422, "oracle_mesh_device_invalid"), {}
    if requested_mode in ("job_output", "read_output") and (
        type(payload.get("offset")) is not int or payload["offset"] < 0
        or type(payload.get("length")) is not int or not 0 <= payload["length"] <= 65536  # tier-limit-keep: 3 받는 쪽 한계(이어 읽기)
    ):
        return _error(422, "pc_output_range_invalid"), {}
    selected = payload.get("device_id")
    if selected is not None and (
        not isinstance(selected, str) or not 0 < len(selected) <= 128
    ):
        return _error(422, "oracle_mesh_device_invalid"), {}
    uid, session, owner_error = await _engine_pc_files_owner(
        request, product=product, subject_id=payload["subject_id"], run_id=payload["run_id"],
    )
    if owner_error is not None:
        return owner_error, {}
    history_store = getattr(request.app.state, "history_store", None)
    if history_store is None or not callable(
        getattr(history_store, "get_claw_run", None)
    ):
        return _error(503, "oracle_mesh_unconfigured"), {}
    try:
        run_row = await history_store.get_claw_run(uid, payload["run_id"])
        if run_row is None and product == "chat" and mode == "context" and scope_claim is not None:
            from .chat_pc_drive import promote_chat_pc_stream_run
            run_row = await promote_chat_pc_stream_run(
                request, uid=uid, run_id=payload["run_id"], device_id=selected,
                action="pc_files_query",
            )
    except Exception:
        return _error(503, "oracle_mesh_run_unavailable"), {}
    if (
        not isinstance(run_row, dict)
        or run_row.get("run_id") != payload["run_id"]
        or not isinstance(run_row.get("conversation_id"), str)
        or not run_row["conversation_id"]
    ):
        return _error(404, "oracle_mesh_run_unavailable"), {}

    scope_reader = getattr(history_store, "get_pc_run_scope", None)
    try:
        saved_scope = await scope_reader(user_id=uid, run_id=payload["run_id"]) if callable(scope_reader) else None
    except Exception:
        return _error(503, "pc_scope_store_unavailable"), {}
    if saved_scope is not None and scope_claim != saved_scope:
        return _error(403, "pc_scope_required" if scope_claim is None else "pc_scope_frozen"), {}

    # The status/result legs carry only the dispatch id; adding a device hint
    # is a malformed body by contract. The dispatch itself names the PC that
    # ran the step, so use that node for the target check. Re-resolving a
    # multi-link owner without it can only answer "ambiguous" and refuse a
    # step that already ran.
    if mode in ("command_status", "result") and selected is None:
        # The private owner-scoped reader is the dispatch authority that also
        # names its PC; the public read intentionally keeps the normal row's
        # shape. Neither leg accepts a device hint from the Engine.
        reader = getattr(history_store, "get_pc_output_dispatch_for_owner", None)
        if not callable(reader):
            reader = getattr(history_store, "get_oracle_mesh_dispatch_for_owner", None)
        if callable(reader) and isinstance(payload.get("dispatch_id"), str):
            try:
                status_dispatch = await reader(
                    user_id=uid, dispatch_id=payload["dispatch_id"],
                )
            except Exception:
                status_dispatch = None
            if isinstance(status_dispatch, dict):
                hint = status_dispatch.get("node_ref") or status_dispatch.get("device_id")
                if isinstance(hint, str) and hint:
                    selected = hint

    resolved, target_error = await _engine_pc_files_target(
        request, session=session, selected_device_id=selected, user_id=uid,
    )
    if target_error is not None:
        return target_error, {}
    if resolved is None:
        # No PC for this account: tool discovery answers honestly instead of
        # failing the turn, and only a call that needs a device is refused.
        if mode == "context":
            return _response({
                "ok": True,
                "roots": [],
                "device": {"device_id": selected, "status": "not_connected",
                           "online_verified": False},
                "tools": [],
                "run_id": payload["run_id"],
            }), {}
        return _error(403, "oracle_mesh_device_unverified"), {}
    target = resolved["target"]
    roots = resolved["roots"]
    device_id = target.get("device_id") or target["node_ref"]
    return None, {
        "scope_claim": scope_claim,
        "payload": payload,
        "requested_mode": requested_mode,
        "mode": mode,
        "selected": selected,
        "uid": uid,
        "session": session,
        "history_store": history_store,
        "run_row": run_row,
        "new_mode": new_mode,
        "resolved": resolved,
        "target": target,
        "roots": roots,
        "device_id": device_id,
    }


def _files_wait_protocol(response: JSONResponse) -> JSONResponse:
    """Tell the Engine this Chat knows the optional result-wait status request."""
    if response.status_code == 200:
        response.headers["x-padiem-pc-wait-protocol"] = "1"
    return response


async def oracle_mesh_engine_claw_files_call(request: Request) -> JSONResponse:
    metrics: dict = {}
    started = time.monotonic()
    try:
        return _files_wait_protocol(
            await _engine_pc_files_call(request, product="claw", metrics=metrics))
    finally:
        _log_pc_files_identity(metrics, started)


@chat_pc_dispatch_ttl
async def oracle_mesh_engine_chat_files_call(request: Request) -> JSONResponse:
    metrics: dict = {}
    started = time.monotonic()
    try:
        return _files_wait_protocol(
            await _engine_pc_files_call(request, product="chat", metrics=metrics))
    finally:
        _log_pc_files_identity(metrics, started)
