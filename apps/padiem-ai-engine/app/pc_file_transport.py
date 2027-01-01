"""PC file request transport, wait budgets and refusal diagnostics."""
from __future__ import annotations

from contextvars import ContextVar
import hashlib
import hmac
import json
import os
import re
import time
from typing import Any, Mapping

from padiem_ai_core.pc_action_verification import (
    PC_ACCESS_DENIED_ANSWER, PC_READ_CHANGED_ANSWER, PC_READ_DENIED_ANSWER, PC_RECYCLE_UNAVAILABLE_ANSWER,
)
from padiem_ai_core.tool_runtime import ToolHandlerError

from kagent.pc_query_adapter import (
    CLAW_APP_ID,
    PC_LIST_FILES_TOOL_ID,
    PC_QUERY_OWNER,
    PC_QUERY_RUN_SCOPE,
    PC_READ_FILE_TOOL_ID,
    PC_SEARCH_TOOL_IDS,
    make_query_drives_handler,
    pc_response_error_code,
    plan_step_arguments,
    selected_device_id,
    signed_chat_call,
)
from app.pc_mcp_response import accepted_mcp_dispatch, bounded_mcp_response
from .pc_file_common import CLAW_ENGINE_PC_FILES_URL, CHAT_ENGINE_PC_FILES_URL


#: 2026-11-04: the first answer waits this long for the PC and then hands the
#: dispatch id back instead of holding one MCP request open. It bounds only the
#: wait for an answer, never the PC command: the same tool reads the finished
#: result when it is called again with the job id.
#:
#: #6919: the budget counts from the moment the handler is entered, so the
#: context read and the dispatch itself spend it too. Two 30 s ceilings sit
#: around it: the Chat gateway cuts its call to the Engine at 30 s
#: (local_engine_transport), and the connector client cuts the whole
#: /api/mcp request at 30 s.
#:
#: Re-measured on 2026-11-07 from com2 journals, p90 of the fixed costs
#: around one first-round read. Chat /api/mcp identity 0.0 ms (160 POST
#: lines over 24 h; the binding is cached). Engine admission 1.8 s — the
#: warmer-era engine_timing lines on com2 run 1.39–1.47 s and the observed
#: steady-state bound is 1.8 s — and receipt 0.7 s (recent engine_timing
#: receipts 0.35–0.70 s; the loopback submit brought the pre-warmer 1.7 s
#: down). Chat's own context+dispatch work around the call 0.6 s (12
#: first-round reads: queue, sqlite, edge). The loop below still overshoots
#: the budget by one status poll plus the result pickup, 2.0 s. The sum is
#: 5.1 s, so 21 s keeps 21 + 5.1 = 26.1 s inside the 30 s − 3 s margin. A
#: read the PC finishes later is handed back as running and answered by the
#: next call; nothing is lost, only the first answer arrives sooner.
PC_FILES_WAIT_SECONDS = 21
PC_FILES_WAIT_ENV = "PADIEM_PC_FILES_WAIT_SECONDS"
#: Per-sleep ceiling for the PC FILES command_status ladder (read/list and
#: search). The PC read answers ~0.6 s after the claim (2026-11-09 automatic
#: measurements, n=41: pc_read median 0.60 s, read_to_submit median 0.33 s),
#: so a 5 s cap let the sleep overshoot an already-ready result by up to 2 s
#: inside the response-assembly window (chat_assemble median 1.7 s, max 3.5 s).
#: 1 s keeps the discovery gap at or below the measured result latency. The
#: TOTAL wait budget above is unchanged, and the shell status poll keeps its
#: own ladder (#7131) untouched.
_PC_FILES_POLL_SECONDS_CAP = 1.0
_PC_FILES_JOB_ID = re.compile(r"dsp_[0-9a-f]{32}\Z")


#: Whether this Chat endpoint knows the optional result-wait status request, and
#: whether its latest command_status answer really waited in the queue.
_PC_WAIT_PROTOCOL: ContextVar[bool] = ContextVar("pc_wait_protocol", default=False)
_PC_STATUS_WAITED: ContextVar[bool] = ContextVar("pc_status_waited", default=False)


def _reset_pc_wait_state() -> None:
    _PC_WAIT_PROTOCOL.set(False)
    _PC_STATUS_WAITED.set(False)


def _pc_wait_protocol_seen() -> bool:
    return _PC_WAIT_PROTOCOL.get()


def _pc_status_wait_honored() -> bool:
    return _PC_STATUS_WAITED.get()


def _pc_status_wait_payload(dispatch_id: str, wait_seconds: float | None,
                            seen_state: str) -> dict[str, Any]:
    if wait_seconds is None or wait_seconds <= 0:
        return {"dispatch_id": dispatch_id}
    return {"dispatch_id": dispatch_id, "wait": float(wait_seconds),
            "seen_state": seen_state}


async def _pc_files_wait_pause(
    *, honored: bool, seen_state: str, row_state: Any,
    requested_wait: float | None, started_at: float,
    wait_deadline: float | None, poll_seconds: float,
    clock: Any, sleep: Any,
) -> float:
    """Pause with the existing poll interval after an early same-state wait answer.

    A queue that is stopping answers a wait at once with the same state. Without
    a pause the handler would ask again without rest. A changed state answers
    without a pause so the next wait starts at once. The interval grows with the
    existing status ladder, capped by the existing poll cap, and never passes the
    handler deadline.
    """
    if not honored or row_state not in ("pending", "received") or row_state != seen_state:
        return poll_seconds
    if requested_wait is None or clock() - started_at >= requested_wait:
        return poll_seconds
    delay = poll_seconds
    if wait_deadline is not None:
        remaining = wait_deadline - clock()
        if remaining < delay:
            delay = remaining
    if delay > 0:
        await sleep(delay)
    return min(poll_seconds + poll_seconds, _PC_FILES_POLL_SECONDS_CAP)


def _files_response_header(response: Any, name: str) -> str:
    headers = getattr(response, "headers", None)
    if headers is None:
        return ""
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return ""
    try:
        value = getter(name)
    except (AttributeError, TypeError, ValueError):
        return ""
    if not isinstance(value, str):
        return ""
    if value:
        return value
    try:
        value = getter(name.lower())
    except (AttributeError, TypeError, ValueError):
        return ""
    return value if isinstance(value, str) else ""


def _pc_files_wait_seconds() -> float | None:
    """Administrator requests have no product deadline; members keep the configured first wait."""
    state = PC_QUERY_RUN_SCOPE.get()
    if isinstance(state, dict) and state.get("unbounded_wait") is True:
        from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS
        return ADMIN_LIMITS.engine_first_response_seconds
    raw = (os.environ.get(PC_FILES_WAIT_ENV) or "").strip()
    if raw:
        try:
            return float(min(max(int(raw), 1), 120))
        except ValueError:
            pass
    return float(PC_FILES_WAIT_SECONDS)


def _pc_page_response_wait_seconds() -> float | None:
    # A member's page is answered inside a reply window with the durable job
    # receipt; the PC can finish the same page later. A verified administrator
    # has no such window (#9098), so the grade row decides, as for every read.
    return _pc_files_wait_seconds()


def _pc_files_resume_dispatch(arguments) -> str | None:
    """The dispatch this call continues, or None when it starts new work."""
    if not isinstance(arguments, Mapping) or "job_id" not in arguments:
        return None
    if set(arguments) != {"job_id"}:
        raise ToolHandlerError(
            "pc_file_arguments_invalid", "Only a job id continues a PC file call",
        )
    job_id = arguments.get("job_id")
    if not isinstance(job_id, str) or _PC_FILES_JOB_ID.fullmatch(job_id) is None:
        raise ToolHandlerError(
            "pc_file_arguments_invalid", "A PC file job id is required",
        )
    return job_id


def _pc_files_running(dispatch_id: str, path: str, tool_id: str,
                      wait: dict[str, Any] | None = None) -> dict[str, Any]:
    """The first answer while the PC is still working on a read-only tool.

    Truthful and resumable: the id is the dispatch the PC is running, so the
    next call reads that dispatch instead of staging a second one. Nothing here
    claims the work finished, and no partial listing is presented as a result.
    """
    if isinstance(wait, dict) and wait.get("state") == "expired":
        # #25: an expired job was never handed to a PC. There is nothing to
        # resume, so the answer carries no resume block and says it plainly.
        # #9124: a job whose turn ended before the PC woke up says that instead.
        late = wait.get("code") == "skipped_turn_ended"
        return {
            "status": "failed",
            "job_id": dispatch_id,
            "code": "skipped_turn_ended" if late else "pc_dispatch_expired",
            "answer": ("PC가 늦게 켜져서 이 작업은 하지 않았어요" if late else
                       "실행되지 않음(만료): 이 작업은 PC에 전달되지 않았습니다. "
                       "다시 요청해 주세요."),
            "wait": wait,
        }
    return {
        "status": "running",
        "job_id": dispatch_id,
        "path": path,
        "answer": ("PC 작업이 진행 중입니다. pc_shell_read에 job_id를 넣어 결과를 읽으세요."
                   if tool_id == "pc_shell_read" else
                   "PC 작업이 진행 중입니다. 같은 도구에 job_id를 넣어 결과를 읽으세요."),
        "resume": {"tool": tool_id, "argument": "job_id", "job_id": dispatch_id},
        "_job_receipt": dispatch_id,
        **({"wait": wait} if isinstance(wait, dict) else {}),
    }


def _file_receipt_mode() -> bool:
    state = PC_QUERY_RUN_SCOPE.get()
    return isinstance(state, dict) and state.get("file_receipt") is True


def _pc_files_queued(dispatch_id: str, tool_id: str) -> dict[str, Any]:
    return {"status": "queued", "job_id": dispatch_id,
            "resume": {"tool": tool_id, "argument": "job_id", "job_id": dispatch_id},
            "answer": "PC 작업을 접수했습니다. 같은 도구에 job_id를 넣어 결과를 읽으세요."}
#: One whole drive, in any spelling the model repeats back: `C:`, `C:\`, `C:/Users`.
#: It became a granted root shape when the Owner made a connected PC work over its
#: local drives by default (#5573).
_DRIVE_ROOT_SHAPE = re.compile(r"([A-Za-z]:)(?:/(?P<rest>.*))?\Z")

# Stream-local presentation only: never authorizes tools or refreshes Core idle.
_PC_PROGRESS_SINK: ContextVar[Any] = ContextVar("pc_progress_sink", default=None)
_PC_CALL_PROGRESS: ContextVar[Any] = ContextVar("pc_call_progress", default=None)
# Request-local marker: once a mutation dispatch has been attempted, losing its
# reply means "not verified", never an inferred success or an automatic retry.
_PC_ACTION_ATTEMPT: ContextVar[Any] = ContextVar("pc_action_attempt", default=None)


def _pc_progress_emitter(owner, dispatch_id, kind):
    sink = _PC_PROGRESS_SINK.get()
    started = time.monotonic()
    sequence = 0
    seen = set()

    def emit(stage):
        nonlocal sequence
        if stage == "accepted":
            accepted_mcp_dispatch(dispatch_id)
        if sink is None or stage in seen:
            return
        seen.add(stage)
        sequence += 1
        sink({
            "pc_run_id": owner[1], "dispatch_id": dispatch_id, "kind": kind,
            "stage": stage, "sequence": sequence,
            "elapsed_ms": max(0, int((time.monotonic() - started) * 1000)),
        })
    return emit


def _chat_did_not_answer(exc) -> bool:
    """The call to Chat itself failed, as it does while Chat restarts; nothing was refused."""
    return isinstance(exc, ToolHandlerError) and exc.code == "pc_files_unavailable"


def _bounded_pc_file_response(handler, tool_id):
    resumable = {PC_READ_FILE_TOOL_ID, PC_LIST_FILES_TOOL_ID, *PC_SEARCH_TOOL_IDS}
    resume = tool_id if tool_id in resumable else "pc_shell_read"

    def handback(dispatch_id, arguments):
        return _pc_files_running(dispatch_id, arguments.get("path", ""), resume)

    return bounded_mcp_response(handler, handback=handback, unanswered=_chat_did_not_answer)

# Exact, reviewed Chat API codes may cross the trusted Engine boundary as
# bounded diagnostic stages; unknown codes and messages never leave that
# boundary. These stages do not authorize or retry any PC command.
_PC_FILES_DOWNSTREAM_STAGE = {
    "pc_scope_denied": "pc_scope_denied",
    "oracle_mesh_command_unverified": "oracle_mesh_command_unverified",
    "claw_engine_files_invalid_body": "pc_files_contract_invalid",
    "canonical_session_required": "pc_files_owner_unavailable",
    "claw_engine_identity_unavailable": "pc_files_owner_unavailable",
    "oracle_mesh_run_unavailable": "pc_files_run_unavailable",
    "oracle_mesh_device_directory_unavailable": "pc_files_owner_unavailable",
    "oracle_mesh_device_unverified": "pc_files_target_unverified",
    "oracle_mesh_file_root_unavailable": "pc_files_root_unavailable",
    "oracle_mesh_file_path_invalid": "pc_files_path_invalid",
    "oracle_mesh_file_search_invalid": "pc_files_search_invalid",
    "oracle_mesh_file_format_unsupported": "pc_file_format_unsupported",
    "oracle_mesh_file_xlsx_table_missing": "pc_xlsx_table_missing",
    "oracle_mesh_file_xlsx_table_invalid": "pc_xlsx_table_invalid",
    "oracle_mesh_file_xlsx_append_invalid": "pc_xlsx_append_invalid",
    "oracle_mesh_file_docx_append_invalid": "pc_docx_append_invalid",
    "oracle_mesh_file_call_invalid": "pc_files_call_invalid",
    "oracle_mesh_workspace_unavailable": "pc_files_workspace_unavailable",
    "oracle_mesh_run_stopped": "pc_run_stopped",
    "oracle_mesh_dispatch_unavailable": "pc_files_dispatch_unavailable",
    "oracle_mesh_unconfigured": "pc_files_unconfigured",
    # #261202: the PC ran and the stored original could not be read back (a queue read that
    # timed out). It is a lost result, not a refusal, and it must not read as pc_files_denied.
    "oracle_mesh_original_unavailable": "pc_files_output_missing",
    "pc_output_store_unavailable": "pc_files_output_missing",
    "pc_output_unavailable": "pc_files_output_missing",
}

# --- temporary compatibility aliases (#5151) --------------------------------
# The product adapter owns these contracts now. The previous private names
# stay importable so the Engine's existing call sites and tests keep working
# until the compatibility surface is removed.
_PC_QUERY_OWNER = PC_QUERY_OWNER
_selected_device_id = selected_device_id
_signed_chat_call = signed_chat_call
_make_query_drives_handler = make_query_drives_handler
_plan_step_arguments = plan_step_arguments


def _pc_files_endpoint(app_id: str) -> str:
    return (
        CLAW_ENGINE_PC_FILES_URL
        if app_id == CLAW_APP_ID
        else CHAT_ENGINE_PC_FILES_URL
    )


async def _signed_files_call(*, service, request_factory, secret, owner, payload, mode):
    """Signed, product-scoped file-tool call; the payload is structured.

    The model never contributes a shell command. Only ``op`` and a PC path
    cross this boundary; the Chat Worker validates the approved scope and maps
    deployment ownership row and builds the command itself.
    """
    if not isinstance(secret, str) or len(secret) < 32:
        raise ToolHandlerError(
            "pc_files_unconfigured", "Owner-authorized PC file tool is unavailable",
        )
    subject_id, run_id, app_id, device_id = owner
    body_data = {
        "subject_id": subject_id, "run_id": run_id, "mode": mode,
    }
    # The status/result legs are addressed by dispatch id only; the Chat
    # endpoint accepts an exact key set and treats a device hint as a
    # malformed body. Only the context/dispatch legs carry the target hint.
    if mode in ("context", "dispatch", "read_output", "search_output", "job_start", "job_status", "job_output", "store_output"):
        body_data["device_id"] = device_id
    body_data.update(payload)
    state = PC_QUERY_RUN_SCOPE.get()
    if mode == "dispatch" and isinstance(state, dict) and ("unbounded_wait" in state or _file_receipt_mode()):
        from padiem_ai_core.pc_action_verification import FILE_MUTATION_OPERATIONS
        op = payload.get("op")
        if op in {"list", "search"} or ((state.get("unbounded_wait") is True or _file_receipt_mode())
                                       and (op in FILE_MUTATION_OPERATIONS or op == "read_chunk")):
            body_data["mcp_job_result"] = True
        if _file_receipt_mode() and state.get("file_retry_fingerprint") is not None:
            body_data["file_retry_fingerprint"] = state["file_retry_fingerprint"]
        if payload.get("op") == "list" and isinstance(state.get("mcp_search_query"), str):
            body_data["mcp_search_query"] = state["mcp_search_query"]
    body = json.dumps(body_data, sort_keys=True, separators=(",", ":")).encode()
    timestamp = str(int(time.time()))
    signature = hmac.new(
        secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256,
    ).hexdigest()
    headers = {
        "Content-Type": "application/json",
        "X-Claw-Engine-Time": timestamp,
        "X-Claw-Engine-Proof": signature,
    }
    claim = state.get("claim") if isinstance(state, dict) else None
    if isinstance(claim, dict):
        # Optional headers preserve the exact legacy JSON body. Old Chat
        # ignores them; new Chat verifies the extra proof before dispatch.
        encoded = json.dumps({**claim, "app_id": app_id}, sort_keys=True, separators=(",", ":"))
        headers["X-Claw-PC-Scope"] = encoded
        headers["X-Claw-PC-Scope-Proof"] = hmac.new(
            secret.encode(), timestamp.encode() + b"." + body + b"." + encoded.encode(),
            hashlib.sha256,
        ).hexdigest()
    request = request_factory(
        _pc_files_endpoint(app_id),
        method="POST",
        headers=headers,
        body=body.decode(),
    )
    if mode == "command_status":
        _PC_STATUS_WAITED.set(False)
    try:
        response = await service.fetch(request.js_object)
        status = int(response.status)
        data = json.loads(await response.text())
    except Exception as exc:
        print("pc_files_chat_call=transport_error", flush=True)
        raise ToolHandlerError(
            "pc_files_unavailable",
            "PC file outcome unavailable; do not replay",
        ) from exc
    ok = data.get("ok") if isinstance(data, dict) else None
    failure = data.get("error") if isinstance(data, dict) else None
    upstream_code = failure.get("code") if isinstance(failure, dict) else None
    stage = _PC_FILES_DOWNSTREAM_STAGE.get(upstream_code, "pc_files_denied") if (
        isinstance(upstream_code, str)
    ) else "pc_files_denied"
    # Log only a closed, reviewed stage identifier; never raw downstream
    # error text, model-selected path, customer filename, session or secret.
    print(
        "pc_files_chat_call mode=%s status=%s%s ok=%s stage=%s" % (
            mode, status, (" code=" + pc_response_error_code(data)) if status != 200 else "",
            ok if isinstance(ok, bool) else None,
            stage if status != 200 or ok is not True else "ok",
        ),
        flush=True,
    )
    if status != 200 or not isinstance(data, dict) or ok is not True:
        raise ToolHandlerError(
            stage,
            ("이 경로는 연결된 PC에서 열어 둔 폴더 밖이거나 허용되지 않는 경로입니다."
             if stage == "pc_files_path_invalid"
             else "PC file operation was denied or failed; no fallback execution"),
        )
    if mode == "command_status":
        _PC_STATUS_WAITED.set(
            _files_response_header(response, "x-padiem-pc-status-wait") == "1")
    if _files_response_header(response, "x-padiem-pc-wait-protocol") == "1":
        _PC_WAIT_PROTOCOL.set(True)
    if mode == "command_status" and isinstance(state, dict):
        row = data.get("dispatch")
        if isinstance(row, dict) and row.get("list_drive_verified") is True:
            state["mcp_verified_list_path"] = row.get("file_path")
    return data



#: One stage, one sentence. A refused request, a PC-side read failure and a
#: result that never came back are three different events; until 2026-11-05 all
#: three carried "등록된 폴더 기준 상대경로만 허용", which read a node_ref
#: validation refusal as a path problem and cost two investigations.
_PC_REFUSAL_HINTS = {
    "pc_image_typed_result_failed": "그림이 너무 크거나 이미지 데이터가 올바르지 않아 보내지 못했습니다.",
    # The executor's PC_FILE_READ_REFUSED_MARKER: this host refused the request.
    "pc_file_read_failed_refused_local": (
        "PC 파일 읽기 요청이 PC로 보내지기 전에 검증에서 거부되었습니다"
        "(기기 참조·경로 형식). 폴더 범위 제한 문제로 단정하지 마세요. "
        "실행 결과를 추정하거나 같은 작업을 재전송하지 마세요."
    ),
    # The executor's PC_FILE_READ_FAILED_MARKER: the request reached the PC.
    "pc_file_read_failed": (
        "PC로 요청은 전달됐지만 파일을 읽지 못했습니다"
        "(없는 파일·전송 실패 등 PC 쪽 사유). 경로 규칙 위반으로 단정하지 마세요. "
        "실행 결과를 추정하거나 같은 작업을 재전송하지 마세요."
    ),
    "pc_file_download_failed": (
        "PC \ud30c\uc77c \ub2e4\uc6b4\ub85c\ub4dc\uac00 \uc644\ub8cc\ub418\uc9c0 \uc54a\uc558\uc2b5\ub2c8\ub2e4(MeshCentral \ud30c\uc77c \uc804\uc1a1 \uc2e4\ud328). "
        "\ud30c\uc77c \uc874\uc7ac \uc5ec\ubd80\uc640 \uc804\uc1a1 \uc5f0\uacb0 \uc0c1\ud0dc\ub294 PC \uce21 \uae30\ub85d\uc73c\ub85c \uad6c\ubd84\ud574\uc57c \ud569\ub2c8\ub2e4."
    ),
    "pc_file_download_stalled": (
        "PC \ud30c\uc77c \ub2e4\uc6b4\ub85c\ub4dc \uc911 \ub370\uc774\ud130 \uc804\uc1a1\uc774 \uba48\ucdb0 \ub300\uae30 \uc2dc\uac04\uc774 \uc885\ub8cc\ub410\uc2b5\ub2c8\ub2e4. "
        "\ud30c\uc77c\uc774 \uc5c6\ub2e4\ub294 \ub73b\uc740 \uc544\ub2c8\uba70 PC \uc804\uc1a1 \uc0c1\ud0dc\ub97c \ud655\uc778\ud574\uc57c \ud569\ub2c8\ub2e4."
    ),
    "pc_file_not_found": (
        "PC\uac00 \uc694\uccad\ud55c \ud30c\uc77c\uc744 \ucc3e\uc9c0 \ubabb\ud588\uc2b5\ub2c8\ub2e4. \uc774\ub984\uacfc \uc704\uce58\ub97c \ud655\uc778\ud558\uc138\uc694."
    ),
    "pc_file_access_denied": PC_READ_DENIED_ANSWER,
    "pc_file_changed_during_read": PC_READ_CHANGED_ANSWER,
    "pc_file_too_large": (
        "파일이 한 번에 읽는 크기를 넘었습니다. 구간 읽기로 이어가야 합니다. "
        "실행 결과를 추정하거나 같은 작업을 재전송하지 마세요."
    ),
    "pc_file_binary_not_supported": (
        "이미지가 아닌 이진 파일은 pc_read로 읽지 않습니다. "
        "텍스트 파일이나 이미지 파일로 다시 시도하세요."
    ),
    "pc_file_binary_xlsx_sheet_range": (
        "엑셀(.xlsx) 파일은 sheet와 range를 함께 주면 읽을 수 있습니다. "
        "sheet에는 시트 이름, range에는 셀 범위(예: A1:D10)를 넣어 다시 요청하세요."
    ),
    "pc_image_too_large": (
        "그림이 한 번에 읽는 상한을 넘어 텍스트 구간으로 대신 읽지 않습니다. "
        "그림을 줄이거나 작은 캡처로 다시 시도하세요. "
        "실행 결과를 추정하거나 같은 작업을 재전송하지 마세요."
    ),
    "pc_path_not_found": (
        "PC에 그 폴더가 없습니다. 이름과 위치를 확인하세요. 권한 문제로 단정하지 마세요. "
        "실행 결과를 추정하거나 같은 작업을 재전송하지 마세요."
    ),
    # #9124-13: one sentence for a member's write with no parent folder.
    "pc_write_parent_missing": "부모 폴더가 없습니다.",
    "pc_file_format_unsupported": "만들 수 없는 형식의 파일이에요. .xls는 엑셀 문서(.xlsx)로, 그 밖에는 워드 문서(.docx)로 저장해 주세요.",
    "pc_xlsx_table_missing": "엑셀로 저장할 마크다운 표가 없어 저장하지 않았습니다.",
    "pc_xlsx_table_invalid": "마크다운 표 모양이 올바르지 않아 저장하지 않았습니다.",
    "pc_xlsx_append_invalid": "엑셀(.xlsx) 파일은 덧붙이기로 저장할 수 없습니다.",
    "pc_docx_append_invalid": "워드(.docx) 파일은 덧붙이기로 저장할 수 없습니다.",
    "pc_write_access_denied": PC_ACCESS_DENIED_ANSWER,
    "pc_write_recycle_unavailable": PC_RECYCLE_UNAVAILABLE_ANSWER,
    # #8037: the share command's own 20 s bound closed it. The network share
    # could not be reached; this is not a path-rule violation.
    "pc_share_unavailable": (
        "네트워크 공유 폴더에 연결할 수 없어요. "
        "회사 네트워크에 연결돼 있는지 확인해 주세요. "
        "(Can't reach the network share folder. "
        "Please check that you're connected to your company network.) "
        "실행 결과를 추정하거나 같은 작업을 재전송하지 마세요."
    ),
}
#: The PC ran, but the answer never came back to this lane.
_PC_REFUSAL_RESULT_HINT = (
    "PC 작업은 접수됐지만 결과를 가져오지 못했습니다(결과 조회 실패). 경로 문제가 아닙니다. "
    "실행 결과를 추정하거나 같은 작업을 재전송하지 마세요."
)
#: The only stages where the registered-root sentence is the true one.
_PC_REFUSAL_PATH_HINT = (
    "PC 작업이 거부되었거나 실패했습니다. 등록된 폴더 기준 상대경로만 허용됩니다. "
    "실행 결과를 추정하거나 같은 작업을 재전송하지 마세요."
)
_PC_REFUSAL_GENERIC_HINT = (
    "PC 작업이 거부되었거나 실패했습니다. 실행 결과를 추정하거나 같은 작업을 재전송하지 마세요."
)
_PC_RESULT_LOOKUP_STAGES = frozenset({
    "pc_files_output_missing",
    "pc_files_result_mismatch",
    "pc_files_result_unknown",
    "pc_files_dispatch_missing",
    "pc_files_dispatch_unavailable",
    "pc_files_run_unavailable",
})
_PC_PATH_RULE_STAGES = frozenset({
    "pc_file_arguments_invalid",
    "pc_files_path_invalid",
    "pc_files_root_unavailable",
    "pc_files_search_invalid",
    "pc_chunk_arguments_invalid",
    "pc_files_denied",
})
