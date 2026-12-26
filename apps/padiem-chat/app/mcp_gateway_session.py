"""Detached user sessions over the existing command queue and job receipts.

Only input references reach durable storage. The existing one-shot typed-text
store carries the value to a single executor claim.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import time
from collections.abc import Mapping

from padiem_ai_core.pc_shell_input import valid_shell_input_text
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS, PcToolLimits

# The KAgent helper contract test loads this file by path with no parent package,
# so the top level reads only padiem_ai_core. Chat siblings are imported inside
# the functions that use them, as mcp_gateway_shell already is.

PC_SHELL_INPUT_TOOL_NAME = "pc_shell_input"
MAX_INPUT_CHARS = MEMBER_LIMITS.shell_input_max_chars
# Read window accepted by the v1 PC helper protocol.
MAX_READ_BYTES = 65_536
# Existing helper frame bound applies to the base64 operation, not raw text.
MAX_OPERATION_CHARS = 50000
ROUNDTRIP_SECONDS = 150  # tier-limit-keep: 3 receiving-side reply window; the job keeps running and is read with pc_shell_read
_NOW = time.monotonic
_HEX32 = re.compile(r"[0-9a-f]{32}\Z")
_KEYS = ("enter", "ctrl_c", "ctrl_d", "ctrl_z", "tab", "esc", "up", "down")
_JOB = {"type": "string", "minLength": 36, "maxLength": 36,
        "description": "대화형 세션을 시작할 때 받은 작업 ID입니다."}
#: The wait's own ceiling belongs to one caller grade (#9098): the per-grade
#: builder below writes it, a verified administrator row has none, and an
#: unknown grade is the member row.
_WAIT = {"type": "integer", "minimum": 0,
         "description": "새 출력을 기다릴 시간(밀리초)입니다."}


def _input_wait_under(limits, wait_ms):
    """One input observation's wait under a grade (#9098): a verified administrator is not cut."""
    limit = limits.shell_input_wait_ms
    return wait_ms if limit is None else min(wait_ms, limit)


def _wait_property(max_ms):
    """The wait_ms schema for one caller grade: a verified administrator has no maximum."""
    prop = dict(_WAIT)
    if max_ms is None:
        prop.pop("maximum", None)
    else:
        prop["maximum"] = max_ms
    return prop


_OFFSET = {"type": "integer", "minimum": 0,
           "description": "세션 출력의 UTF-8 바이트 위치입니다."}
_LENGTH = {"type": "integer", "minimum": 1, "maximum": MAX_READ_BYTES,
           "description": "읽을 최대 바이트입니다."}
PC_SHELL_INPUT_PROPERTIES = {
    "job_id": _JOB, "text": {"type": "string", "maxLength": MAX_INPUT_CHARS},
    "enter": {"type": "boolean", "default": True},
    "key": {"type": ["string", "null"], "enum": [None, *_KEYS]},
    "secret": {"type": "boolean", "default": False,
               "description": "비밀 입력입니다. 도우미가 출력 가리기를 지원할 때만 전달합니다."},
    "offset": _OFFSET, "length": _LENGTH, "wait_ms": _WAIT,
    "retry_key": {"type": "string", "pattern": "^[A-Za-z0-9._:-]{1,128}$",
                  "description": "입력 요청의 고유 키입니다. 응답을 받지 못하면 job_id와 같은 키로 결과를 조회하세요."},
    "device": {"type": "string", "maxLength": 128},
}


def pc_session_enabled(request) -> bool:
    settings = getattr(getattr(getattr(request, "app", None), "state", None), "settings", request)
    return bool(getattr(settings, "mcp_pc_session_enabled", False))


def session_start_properties(limits: PcToolLimits = MEMBER_LIMITS):
    return {
        "command": {"type": "string", "maxLength": 50000,
                    "description": "시작할 명령입니다. 대화형 세션에서 빈 문자열은 셸을 엽니다."},
        "interactive": {"type": "boolean", "default": False},
        "terminal": {"type": "boolean", "default": True},
        "cols": {"type": "integer", "minimum": 20, "maximum": 500},
        "rows": {"type": "integer", "minimum": 5, "maximum": 200},
        "keep_minutes": {"type": "integer", "minimum": 1, "maximum": 480},
        "input_encoding": {"type": "string", "enum": ["utf-8", "cp949"]},
        "wait_ms": _wait_property(limits.shell_input_wait_ms),
    }


def session_read_properties(limits: PcToolLimits = MEMBER_LIMITS):
    return {"wait_ms": _wait_property(limits.shell_input_wait_ms), "status_only": {
        "type": "boolean", "default": False,
        "description": "true면 이 작업의 세션 상태와 도우미 지원 기능만 확인합니다."}}


def session_stop_properties():
    return {"offset": _OFFSET, "length": _LENGTH}


def session_input_properties(limits: PcToolLimits = MEMBER_LIMITS) -> dict:
    result = dict(PC_SHELL_INPUT_PROPERTIES)
    for field, key, bound in (
        ("text", "maxLength", limits.shell_input_max_chars),
        ("wait_ms", "maximum", limits.shell_input_wait_ms),
        ("length", "maximum", limits.shell_read_max_bytes),
    ):
        result[field] = result[field].copy()
        if bound is None:
            result[field].pop(key, None)
        else:
            result[field][key] = bound
    return result


def _integer(value, minimum, maximum):
    return type(value) is int and minimum <= value and (maximum is None or value <= maximum)


def _range_valid(arguments, *, max_length=MAX_READ_BYTES,
                 max_wait: int | None = MEMBER_LIMITS.shell_input_wait_ms):
    length = arguments.get("length", 32768)
    return (_integer(arguments.get("offset", 0), 0, 2**63 - 1)
            and type(length) is int and length >= 1
            and (max_length is None or length <= max_length)
            and _integer(arguments.get("wait_ms", 0), 0, max_wait))


def validate_pc_session_start_arguments(arguments, *, limits: PcToolLimits = MEMBER_LIMITS):
    """The start's shape for one caller grade (#9098).

    ``wait_ms`` is judged against the caller's own row: a verified
    administrator is not refused past the member's ten seconds, and an unknown
    or unreadable grade keeps the member row.
    """
    from .mcp_gateway_shell import PC_SHELL_START_PROPERTIES, PC_SHELL_MAX_CWD_CHARS
    if not isinstance(arguments, Mapping) or not set(arguments) <= (
            set(PC_SHELL_START_PROPERTIES) | set(session_start_properties())):
        return False
    command, cwd = arguments.get("command", ""), arguments.get("cwd")
    valid = (
        arguments.get("interactive") is True
        and isinstance(command, str) and len(command) <= 50000  # tier-limit-keep: 3 받는 쪽 한계(한 명령 프레임; 더 긴 명령은 파일로 실행)
        and not any(c in command for c in ("\x00", "\r"))
        and (cwd is None or (isinstance(cwd, str) and 0 < len(cwd) <= PC_SHELL_MAX_CWD_CHARS
                             and not any(ord(c) < 32 for c in cwd)))
        and arguments.get("shell", "powershell") in ("powershell", "cmd", "bash")
        and arguments.get("mode", "user") in ("user", "system")
        and type(arguments.get("terminal", True)) is bool
        and _integer(arguments.get("cols", 200), 20, 500)
        and _integer(arguments.get("rows", 50), 5, 200)
        and _integer(arguments.get("keep_minutes", 60), 1, 480)
        and arguments.get("input_encoding", "utf-8") in ("utf-8", "cp949")
        and _integer(arguments.get("wait_ms", 1500), 0, limits.shell_input_wait_ms)
        and ("device" not in arguments or isinstance(arguments["device"], str))
    )
    if not valid:
        return False
    try:
        return len(_encode_operation(_start_operation(arguments))) <= MAX_OPERATION_CHARS
    except UnicodeError:
        return False


def validate_pc_session_input_arguments(arguments, *, limits: PcToolLimits = MEMBER_LIMITS):
    from .mcp_gateway_shell import _valid_job_id
    from .mcp_pc_session_receipt import has_session_input, valid_input_retry_key
    if not isinstance(arguments, Mapping) or not set(arguments) <= set(PC_SHELL_INPUT_PROPERTIES):
        return False
    retry_key = arguments.get("retry_key")
    if "retry_key" in arguments and not valid_input_retry_key(retry_key):
        return False
    if not has_session_input(arguments):
        return (retry_key is not None and _valid_job_id(arguments.get("job_id"))
                and set(arguments) <= {"job_id", "device", "retry_key"}
                and ("device" not in arguments or isinstance(arguments["device"], str)))
    text, key = arguments.get("text"), arguments.get("key")
    if "text" in arguments and not valid_shell_input_text(text, max_chars=limits.shell_input_max_chars):
        return False
    return (_valid_job_id(arguments.get("job_id"))
            and not (text == "" and arguments.get("enter", True) is False and key is None)
            and (key is None or isinstance(key, str) and key in _KEYS)
            and type(arguments.get("enter", True)) is bool
            and type(arguments.get("secret", False)) is bool
            and _range_valid(arguments, max_length=limits.shell_read_max_bytes,
                             max_wait=limits.shell_input_wait_ms)
            and ("device" not in arguments or isinstance(arguments["device"], str)))


def input_marker(text, ref, *, secret):
    raw = text.encode("utf-8")
    ref_key = "ref" if isinstance(ref, str) else "parts"
    marker = {ref_key: ref, "chars": len(text), "bytes": len(raw)}
    if not secret:
        marker["sha256_prefix"] = hashlib.sha256(raw).hexdigest()[:8]
    return marker


def session_input_refs(command_text, *, allow_parts=False) -> tuple[str, ...]:
    """Only an actual v1 input marker may consume its one-shot values at poll."""
    try:
        frame = json.loads(command_text)
        operation = json.loads(base64.b64decode(frame["command"], validate=True).decode("utf-8"))
        marker = frame["session_input"]
        if (frame["shell"] != "session" or type(operation.get("v")) is not int or operation["v"] != 1
                or operation.get("op") != "input" or "text_b64" in operation
                or not isinstance(marker, dict)):
            return ()
        secret = operation.get("secret", False)
        if type(secret) is not bool:
            return ()
        ref_key = "parts" if "parts" in marker else "ref"
        keys = {ref_key, "chars", "bytes"} | (set() if secret else {"sha256_prefix"})
        if set(marker) != keys or (not secret and re.fullmatch(
                r"[0-9a-f]{8}", marker.get("sha256_prefix", "")) is None):
            return ()
        refs = marker.get("parts") if ref_key == "parts" else [marker["ref"]]
        max_chars = None if allow_parts and ref_key == "parts" else MAX_INPUT_CHARS
        chars, size = marker["chars"], marker["bytes"]
        if (not isinstance(refs, list) or not refs
                or any(not isinstance(ref, str) or not _HEX32.fullmatch(ref) for ref in refs)
                or len(set(refs)) != len(refs)
                or not _integer(chars, 1, max_chars) or not _integer(size, chars, chars * 4)
                or (ref_key == "parts" and (not allow_parts or chars <= MAX_INPUT_CHARS))):
            return ()
        return tuple(refs)
    except (TypeError, ValueError, KeyError, AttributeError, UnicodeError):
        return ()


async def _deposit_input(request, text, *, secret):
    from .desktop_typed_text import MAX_TYPED_CHARS, deposit_typed_text

    queue = getattr(request.app.state, "queue_client", None)
    if len(text) <= MAX_INPUT_CHARS:
        ref = await deposit_typed_text(queue, text)
        return input_marker(text, ref, secret=secret) if ref else None
    refs = []
    for offset in range(0, len(text), MAX_TYPED_CHARS):
        ref = await deposit_typed_text(queue, text[offset:offset + MAX_TYPED_CHARS])
        if ref is None:
            return None
        refs.append(ref)
    return input_marker(text, refs, secret=secret)


async def take_session_input(request, command_text, *, limits: PcToolLimits) -> str | None:
    if not pc_session_enabled(request):
        return None
    refs = session_input_refs(command_text, allow_parts=limits.shell_input_max_chars is None)
    take = getattr(getattr(request.app.state, "desktop_text_store", None), "take_desktop_text", None)
    if not refs or not callable(take):
        return None
    parts = []
    try:
        for ref in refs:
            part = await take(ref=ref)
            if not isinstance(part, str) or not part:
                return None
            parts.append(part)
    except Exception as exc:
        import logging

        from .swallowed_failure_log import log_swallowed_failure

        log_swallowed_failure(
            logging.getLogger(__name__), event="mcp_gateway_session",
            stage="take_session_input", exc=exc)
        return None
    return "".join(parts)


def _encode_operation(operation):
    return base64.b64encode(json.dumps(operation, ensure_ascii=False,
        separators=(",", ":")).encode("utf-8")).decode("ascii")


def _start_operation(arguments):
    return {"v": 1, "op": "start", **{k: arguments[k] for k in (
        "shell", "command", "terminal", "cols", "rows", "keep_minutes", "input_encoding", "wait_ms")
        if k in arguments}}


def build_session_material(operation, *, cwd=None, marker=None, session_scope=None):
    frame = {"shell": "session", "command": _encode_operation(operation),
        "cwd": cwd, "timeout_seconds": 0, "distro": None}
    if marker is not None:
        frame["session_input"] = marker
    if session_scope is not None:
        frame["session_scope"] = session_scope
    return json.dumps(frame, separators=(",", ":"))


PC_USER_SESSION_HELP = (
    "이 PC 에 Windows 로 로그인돼 있는지 확인하고, "
    "PC 도우미를 다시 설치해 주세요."
)


def _failure(code, *, status="failed"):
    answer = "대화형 PC 세션 요청을 완료하지 못했습니다."
    if code == "user_session_unavailable":
        # #7975: keep the code; add the same plain-language remedy the PC card
        # shows. This is guidance text only, never a new permission or retry.
        answer += " " + PC_USER_SESSION_HELP
    elif code == "cwd_not_found":
        # #107-6: the working folder is missing on the PC; no path is shown.
        answer += " 작업 위치가 이 PC 에 없습니다."
    return {"status": status, "code": code, "answer": answer}


def _valid_metadata(row):
    if (row.get("prompt_kind") not in (None, "secret")
            or row.get("waiting_hint") not in (None, "input")
            or row.get("input_state") not in (None, "waiting_likely", "unknown")):
        return False
    if "alive" in row and type(row["alive"]) is not bool:
        return False
    if "ends_with_newline" in row and type(row["ends_with_newline"]) is not bool:
        return False
    if row.get("ended") not in (None, "exited", "stopped", "expired"):
        return False
    if row.get("exit_code") is not None and type(row["exit_code"]) is not int:
        return False
    if "backend" in row and row["backend"] not in ("pipe", "conpty"):
        return False
    return all(key not in row or _integer(row[key], 0, 2**63 - 1)
               for key in ("offset", "next_offset", "end_offset", "dropped_bytes", "idle_ms"))


_PROGRAM_STATE_ANSWERS = {
    "waiting_input": "프로그램이 입력을 기다리는 중입니다.",
    "running": "프로그램이 아직 실행 중입니다.",
    "ended": "프로그램이 끝났습니다.",
}


def _program_state(row) -> str | None:
    if row.get("alive") is False:
        return "ended"
    if row.get("alive") is True:
        return "waiting_input" if row.get("input_state") == "waiting_likely" else "running"
    return None


def project_session_reply(body, *, op, session_id):
    """Project v1 metadata; no foreign sessions or unknown fields escape."""
    try:
        line, _, output = body.partition("\n")
        header = json.loads(line)
        if not isinstance(header, dict):
            raise ValueError
        if "v" not in header:
            code = header.get("error_code")
            if code == "user_helper_refused":
                return _failure("pc_session_unsupported")
            if code in {"user_session_unavailable", "user_helper_timeout", "user_helper_refused",
                        "pc_session_input_uncertain", "pc_session_unsupported", "pc_session_bad_request",
                        "pc_session_user_mode_only", "cwd_not_found"}:
                return _failure(code)
            raise ValueError
        if type(header.get("v")) is not int or header["v"] != 1 or header.get("op") != op or type(header.get("ok")) is not bool:
            raise ValueError
        if op == "status":
            if not header["ok"]:
                code = header.get("code")
                return _failure(code if isinstance(code, str) and re.fullmatch(
                    r"pc_session_[a-z_]+", code) else "pc_session_bad_reply")
            rows = header.get("sessions")
            if not isinstance(rows, list) or not isinstance(header.get("features", []), list):
                raise ValueError
            rows = [r for r in rows or [] if isinstance(r, dict) and r.get("session") == session_id]
            if any(not _valid_metadata(r) for r in rows):
                raise ValueError
            features = [f for f in header.get("features", []) if f in ("pipe", "conpty", "secret_mask")]
            projected = []
            for row in rows:
                info = {key: row[key] for key in ("session", "alive", "ended", "exit_code",
                        "backend", "end_offset", "idle_ms") if key in row}
                info["input_state"] = row.get("input_state") or "unknown"
                state = _program_state(row)
                if state is not None:
                    info["program_state"] = state
                projected.append(info)
            return {"status": "completed", "ok": True, "features": features, "sessions": projected}
        if header.get("session") not in (session_id, None):
            raise ValueError
        if header["ok"] and header.get("session") != session_id:
            raise ValueError
        fields = ("ok", "code", "op", "session", "alive", "ended", "exit_code", "offset",
                  "next_offset", "end_offset", "dropped_bytes", "idle_ms", "ends_with_newline", "backend",
                  "prompt_kind", "waiting_hint", "input_state")
        result = {k: header[k] for k in fields if k in header}
        if not _valid_metadata(result):
            raise ValueError
        # Older helpers do not emit this advisory field; never guess waiting.
        result["input_state"] = result.get("input_state") or "unknown"
        code = result.get("code")
        if code is not None and (not isinstance(code, str) or not re.fullmatch(r"pc_session_[a-z_]+", code)):
            raise ValueError
        for key in ("offset", "next_offset", "end_offset", "dropped_bytes", "idle_ms"):
            if key in result and not _integer(result[key], 0, 2**63 - 1):
                raise ValueError
        if op in {"input", "read"} and header["ok"]:
            start, end, committed = (result.get(k) for k in ("offset", "next_offset", "end_offset"))
            if None not in (start, end, committed):
                if not start <= end <= committed:
                    raise ValueError
                result.update(bytes_returned=end - start, committed_bytes=committed,
                              eof=result.get("alive") is False and end == committed)
        state = _program_state(result)
        if state is not None:
            result["program_state"] = state
        return {**result, "status": "completed" if header["ok"] else "failed", "output": output,
                "answer": _PROGRAM_STATE_ANSWERS.get(state, "PC 세션 상태와 출력을 읽었습니다.")}
    except (TypeError, ValueError, AttributeError):
        return _failure("pc_session_bad_reply")


async def _roundtrip(request, *, identity, session, workspace_id, operation,
                     original_job=None, cwd=None, marker=None,
                     conversation_id=None, history_text=None, record_user_turn=True, input_receipt=None,
                     client_run_id=None):
    from . import mcp_gateway_shell as shell
    from .oracle_mesh_read_return_routes import dispatch_oracle_mesh_command_intent
    from .mcp_gateway_execution import _new_lane_run_id
    history = request.app.state.history_store
    run_id = input_receipt.run_id if input_receipt is not None else client_run_id or _new_lane_run_id()
    if record_user_turn:
        conversation_id = await history.record_chat_pc_drive_run(
            user_id=identity["user_id"], run_id=run_id, workspace_id=workspace_id,
            user_text=history_text if history_text is not None else "PC 세션 요청: " + operation["op"],
            conversation_id=conversation_id,
            action="pc_session" if history_text is not None or input_receipt else "pc_files_query",
            title_prefix="PC 세션: ",
            **({"retain_shell_receipt": True} if input_receipt is not None else {}))
    else:
        # A capability probe is not another owner turn. Keep its existing run
        # correlation without invalidating an unanswered confirmation card.
        if not conversation_id or operation["op"] != "status":
            return _failure("pc_session_bad_request")
        await history.record_claw_run(user_id=identity["user_id"], run_id=run_id,
            workspace_id=workspace_id, conversation_id=conversation_id,
            channel="web", action="pc_session", status="pending", title="PC 세션 상태 확인")
    # The helper keeps the session process after the start reply. Start needs
    # that first reply for the session ID and initial state. An input must get
    # its own write receipt and output offset from the same live session, so
    # neither exchange is staged as a detached one-shot shell.
    starting = operation["op"] == "start"
    response = await dispatch_oracle_mesh_command_intent(
        request, command=build_session_material(operation, cwd=cwd, marker=marker,
            session_scope=original_job[4:] if operation["op"] == "status" else None),
        wire={"run_id": run_id, "device_id": identity["device_id"], "confirmed": True},
        trusted_owner=(session, identity["user_id"], workspace_id),
        user_mode=True, background=starting,
        job_operation={"op": "session"} if starting else None,
        ttl_seconds=300,
        **({"session_input_receipt": input_receipt} if input_receipt is not None else {}),
    )
    payload = shell._response_payload(response)
    row = payload.get("dispatch") if isinstance(payload, dict) else None
    dispatch_id = row.get("dispatch_id") if isinstance(row, dict) else None
    if (getattr(response, "status_code", 0) != 200 or not shell._valid_job_id(dispatch_id)
            or row.get("run_id") != run_id or row.get("device_id") != identity["device_id"]):
        code = shell._dispatch_refusal_code(payload)
        if input_receipt is None:
            await shell._cancel_run(request, uid=identity["user_id"], run_id=run_id)
        if code == "pc_session_input_retry_conflict":
            return _failure(code)
        return _failure("pc_session_input_uncertain" if operation["op"] == "input"
                        else code or "pc_session_unavailable")
    return await _session_result(
        request, identity=identity, dispatch_id=dispatch_id, run_id=run_id,
        job_id=dispatch_id if starting else original_job, conversation_id=conversation_id,
        op=operation["op"], include_conversation=history_text is not None,
    )


async def _session_result(request, *, identity, dispatch_id, run_id, job_id, conversation_id,
                          op, include_conversation):
    session_id = job_id.removeprefix("dsp_")
    receipt = {"job_id": job_id, "_job_receipt": job_id, "run_id": run_id}
    if include_conversation:
        receipt["conversation_id"] = conversation_id
    http_deadline = getattr(getattr(request, "state", None), "mcp_response_deadline", None)
    remaining = None if http_deadline is None else max(0, http_deadline - _NOW())
    # The operation is already queued. Only its status and output reads may
    # be interrupted by the HTTP deadline, including a stalled store read.
    timer = asyncio.timeout(remaining)
    try:
        async with timer:
            if remaining != 0:
                result = await _wait_session_reply(request, identity=identity, run_id=run_id,
                    dispatch_id=dispatch_id, conversation_id=conversation_id,
                    op=op, session_id=session_id)
                return {**result, **receipt}
    except TimeoutError:
        if not timer.expired():
            raise
    answer = ("입력이 접수되었습니다. 입력을 다시 보내기 전에 pc_shell_read로 세션 상태를 확인하세요."
              if op == "input" else
              "세션 요청의 처리 결과를 기다리고 있습니다. pc_shell_read에 같은 작업 ID를 넣어 확인하세요.")
    return {**receipt, "status": "running", "answer": answer}


async def _wait_session_reply(request, *, identity, run_id, dispatch_id, conversation_id, op, session_id):
    from . import mcp_gateway_shell as shell
    from .mcp_pc_session_output import read_session_original
    deadline = _NOW() + ROUNDTRIP_SECONDS
    while True:
        dispatch = await shell._dispatch_row(request, uid=identity["user_id"], dispatch_id=dispatch_id)
        if isinstance(dispatch, dict) and dispatch.get("state") in {"done", "failed"}:
            if dispatch.get("run_id") != run_id:
                break
            body = await read_session_original(request, identity=identity, dispatch=dispatch,
                                               conversation_id=conversation_id)
            if isinstance(body, str):
                return project_session_reply(body, op=op, session_id=session_id)
            break
        if _NOW() >= deadline:
            break
        await asyncio.sleep(min(0.5, max(0, deadline - _NOW())))
    unanswered = _failure("pc_session_input_uncertain" if op == "input" else "pc_session_reply_unavailable")
    # The job keeps running on the PC; its job id reads the reply with pc_shell_read.
    return {**unanswered, "job_id": "dsp_" + session_id, "run_id": run_id}


async def execute_session_tool(request, *, tool_name, arguments, identity,
                               session, subject_id, workspace_id):
    """Return None only when this is an ordinary, unchanged shell operation."""
    from . import mcp_gateway_shell as shell
    starting = tool_name == "pc_shell_start" and arguments.get("interactive") is True
    input_op = tool_name == PC_SHELL_INPUT_TOOL_NAME
    if not pc_session_enabled(request):
        return _failure("pc_session_disabled", status="tool_not_enabled") if starting or input_op else None
    job_id = arguments.get("job_id")
    if not starting:
        if tool_name not in (PC_SHELL_INPUT_TOOL_NAME, "pc_shell_read", "pc_shell_stop"):
            return None
        private = await shell._authorize_job(request, identity=identity, job_id=job_id)
        if private is None:
            return _failure("pc_session_not_found", status="denied") if input_op else None
        public = await shell._dispatch_row(request, uid=identity["user_id"], dispatch_id=job_id)
        if not isinstance(public, dict) or public.get("job_operation") != {"op": "session"}:
            return _failure("pc_session_not_found", status="denied") if input_op else None
        # The MCP gateway resolved an explicitly supplied device into the
        # request identity. Never silently redirect input to the job owner PC.
        if (input_op and isinstance(arguments.get("device"), str)
                and arguments["device"].strip()
                and identity["device_id"] != private["device_id"]):
            return {"status": "denied", "code": "pc_session_device_mismatch",
                    "answer": "지정한 PC가 이 세션을 시작한 PC와 다릅니다."}
        if tool_name == "pc_shell_read" and "wait_seconds" in arguments:
            return _failure("pc_shell_wait_not_supported", status="denied")
        identity = {**identity, "device_id": private["device_id"]}
    result = await execute_authorized_session(
        request, tool_name=tool_name, arguments=arguments,
        identity={**identity, "subject_id": subject_id}, session=session, workspace_id=workspace_id)
    if tool_name == "pc_shell_read" and result.get("status") == "running":
        offset = arguments.get("offset", 0)
        return {**result, "offset": offset, "bytes_returned": 0, "next_offset": offset,
                "committed_bytes": 0, "eof": False}
    return result


async def _input_receipt_context(request, *, identity, workspace_id, arguments,
                                 conversation_id, include_conversation):
    """Resolve the parent session and recover an accepted input without staging one."""
    from . import mcp_gateway_shell as shell
    from .mcp_pc_session_receipt import session_input_receipt

    history = request.app.state.history_store
    uid = identity["user_id"]
    job_id = arguments["job_id"]
    try:
        private = await shell._private_dispatch_row(request, uid=uid, dispatch_id=job_id)
        if (not isinstance(private, dict) or private.get("job_operation") != {"op": "session"}
                or private.get("device_id") != identity["device_id"]):
            return None, None, _failure("pc_session_not_found", status="denied")
        parent = await history.get_claw_run(uid, private["run_id"])
        if (not isinstance(parent, dict) or not parent.get("conversation_id")
                or parent.get("workspace_id") != workspace_id
                or conversation_id is not None and conversation_id != parent["conversation_id"]):
            return None, None, _failure("pc_session_not_found", status="denied")
        cid = parent["conversation_id"]
        receipt = session_input_receipt(
            identity=identity, workspace_id=workspace_id, conversation_id=cid, arguments=arguments,
            settings=request.app.state.settings,
        )
        found = await history.get_oracle_mesh_run_command(
            user_id=uid, run_id=receipt.run_id, command_id=receipt.command_id,
            **({"request_fingerprint": receipt.fingerprint} if receipt.fingerprint is not None else {}),
        )
    except Exception:
        return None, None, _failure("pc_session_input_uncertain", status="unavailable")
    if found is None:
        if receipt.fingerprint is None:
            return None, None, _failure("pc_session_input_not_found", status="unavailable")
        return receipt, cid, None
    if receipt.fingerprint is not None and found.get("receipt_matched") != 1:
        return None, None, _failure("pc_session_input_retry_conflict")
    dispatch_id = found.get("dispatch_id")
    if not shell._valid_job_id(dispatch_id):
        return None, None, _failure("pc_session_input_uncertain", status="unavailable")
    return None, None, await _session_result(
        request, identity=identity, dispatch_id=dispatch_id, run_id=receipt.run_id, job_id=job_id,
        conversation_id=cid, op="input", include_conversation=include_conversation,
    )


async def execute_authorized_session(request, *, tool_name, arguments, identity,
                                     session, workspace_id, conversation_id=None, history_text=None,
                                     record_user_turn=True, run_id=None):
    """Shared transport after the caller verified its own receipt or conversation.

    MCP keeps its token receipt above. The app caller verifies the canonical
    owner, CSRF and the start run's conversation/workspace before reaching here.
    The app caller may name the run, so one request is recorded and sent once.
    """
    from .mcp_gateway_execution import _check_mesh_grant
    from .member_grade_access import verified_pc_tool_limits
    from .pc_work_context import resolve_pc_work_context
    starting = tool_name == "pc_shell_start" and arguments.get("interactive") is True
    input_op = tool_name == PC_SHELL_INPUT_TOOL_NAME
    job_id = arguments.get("job_id")
    if "subject_id" not in identity:
        identity = {**identity, "subject_id": getattr(getattr(session, "subject", None), "subject_id", None)}
    settings = getattr(request.app.state, "settings", None)
    if not (pc_session_enabled(request) and getattr(settings, "mcp_pc_shell_enabled", False)
            and getattr(settings, "mcp_pc_shell_user_mode_enabled", False)):
        return _failure("pc_session_disabled", status="tool_not_enabled")
    if starting and arguments.get("mode", "user") != "user":
        return _failure("pc_session_user_mode_only", status="denied")
    if starting:
        # The start's wait follows the caller's verified grade row (#9098), so a
        # proven administrator is not refused past the member's ten seconds.
        if not validate_pc_session_start_arguments(
                arguments, limits=await verified_pc_tool_limits(request, identity["user_id"])):
            return _failure("pc_session_bad_request")
    input_receipt = None
    if input_op:
        input_limits = await verified_pc_tool_limits(request, identity["user_id"])
        if not validate_pc_session_input_arguments(arguments, limits=input_limits):
            return _failure("pc_session_bad_request")
        if "retry_key" in arguments:
            input_receipt, parent_conversation, result = await _input_receipt_context(
                request, identity=identity, workspace_id=workspace_id, arguments=arguments,
                conversation_id=conversation_id, include_conversation=history_text is not None,
            )
            if result is not None:
                return result
            conversation_id = parent_conversation
    context = await resolve_pc_work_context(
        request, owner_id=identity["user_id"], workspace_id=workspace_id,
        session_id=session.session_id, selected_device_id=identity["device_id"],
        execution_device_id=identity["device_id"])
    if (context.selection_offline or not context.selected_confirmed or not context.tool_available
            or context.selected_device_id != identity["device_id"]
            or context.execution_device_id != identity["device_id"]
            or not await _check_mesh_grant(request, session, device_id=identity["device_id"],
                                          owner_ref=identity["user_id"], denied_reason=[])):
        return _failure("pc_session_unavailable", status="denied")
    common = dict(identity=identity, session=session, workspace_id=workspace_id, original_job=job_id,
                  client_run_id=run_id)
    if history_text is not None:
        common.update(conversation_id=conversation_id, history_text=history_text,
                      record_user_turn=record_user_turn)
    if input_receipt is not None:
        common.update(conversation_id=conversation_id, input_receipt=input_receipt)
    if starting:
        operation = _start_operation(arguments)
        return await _roundtrip(request, operation=operation, cwd=arguments.get("cwd"), **common)
    if arguments.get("status_only") is True:
        return await _roundtrip(request, operation={"v": 1, "op": "status"}, **common)
    op = "input" if input_op else ("read" if tool_name == "pc_shell_read" else "stop")
    operation = {"v": 1, "op": op, "session": job_id[4:]}
    for key in ("offset", "length") + (("wait_ms",) if op != "stop" else ()):
        if key in arguments:
            operation[key] = arguments[key]
    if op in {"read", "input"} and "length" in operation:
        operation["length"] = min(operation["length"], MAX_READ_BYTES)
    if input_op and "wait_ms" in operation:
        # The helper's v1 observation is a single reply window. Further bytes
        # or process states can be read from the same job at the byte cursor.
        # A verified administrator's wait is not cut by this product (#9098).
        from .member_grade_access import verified_pc_tool_limits
        operation["wait_ms"] = _input_wait_under(
            await verified_pc_tool_limits(request, identity["user_id"]), operation["wait_ms"])
    marker = None
    if input_op:
        secret = arguments.get("secret", False)
        if secret:
            probe = {k: v for k, v in common.items() if k != "input_receipt"}
            if history_text is not None or input_receipt is not None:
                probe["record_user_turn"] = False
            capabilities = await _roundtrip(request, operation={"v": 1, "op": "status"}, **probe)
            if capabilities.get("status") == "running":
                return {**capabilities, "input_sent": False,
                        "answer": "도우미의 입력 가리기 기능을 확인하고 있습니다. 입력은 전송되지 않았습니다. pc_shell_read에 같은 작업 ID를 넣어 세션을 확인하세요."}
            if capabilities.get("status") != "completed" or capabilities.get("ok") is not True:
                return capabilities
            if "secret_mask" not in capabilities.get("features", []):
                return _failure("pc_session_unsupported")
            rows = capabilities.get("sessions", [])
            if len(rows) != 1 or rows[0].get("session") != job_id[4:]:
                return _failure("pc_session_not_found")
            if rows[0].get("alive") is not True:
                return _failure("pc_session_expired" if rows[0].get("ended") == "expired"
                                else "pc_session_ended")
        operation.update({k: arguments[k] for k in ("enter", "key", "secret") if k in arguments})
        text = arguments.get("text")
        # The v1 helper treats empty base64 as absent text. A blank submitted
        # line is one newline without a second automatic Enter, before any key.
        if text == "" and arguments.get("enter", True):
            text = "\n"
            operation["enter"] = False
        if text:
            marker = await _deposit_input(request, text, secret=secret)
            if marker is None:
                return _failure("pc_session_input_uncertain")
    return await _roundtrip(request, operation=operation, marker=marker, **common)
