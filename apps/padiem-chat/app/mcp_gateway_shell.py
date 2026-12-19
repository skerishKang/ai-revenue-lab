"""MCP shell adapter over Claw's common background dispatch and OutputStore.

MCP owns only a token-scoped hash receipt. The Claw dispatch owns execution,
state, cancellation and the output handle; this module never creates an
MCP-specific PC file or execution table.
"""
from __future__ import annotations

import asyncio
import base64
import contextvars
import hashlib
import json
import logging
import re
import time
from collections.abc import Mapping

from padiem_ai_core.output_store import PC_OUTPUT_PART_BYTES
from padiem_ai_core.pc_detached_page import PAGE_MAX_BYTES
from padiem_ai_core.pc_device_identity import is_pc_device_id
from padiem_ai_core.pc_gateway import PC_JOBS_RECENT_PAGE_SIZE
from padiem_ai_core.pc_tool_limits import JOBS_RECENT_MAX_RESULTS_MEMBER, MEMBER_LIMITS, limits_for_admin
from padiem_ai_core.pc_shell_selection import (
    PC_SHELL_DEFAULT_NAME,
    PC_SHELL_NAMES,
    PC_SHELL_STREAMS_PREFIX,
    SHELL_BASH,
    SHELL_WHOAMI,
    resolve_shell,
    resolve_user_helper_shell,
    system_launch_env_lines,
)

from .pc_jobs_cursor import (
    CURSOR_CHARS, decode_recent_jobs_cursor, encode_recent_jobs_cursor,
    recent_jobs_cursor_key, valid_admission_id, valid_recent_jobs_cursor_shape,
)
from .pc_dispatch_wait import SKIPPED_TURN_ENDED, SKIPPED_TURN_ENDED_ANSWER, turn_ended
from .pc_job_liveness import liveness_fields
from .pc_queue_line import attach_line_fields, pc_line_fields, wait_answer
from .pc_running_page import is_detached_shell_operation, read_running_job_page, read_reported_shell_page
from .stop_notice import server_stopping
from .swallowed_failure_log import log_swallowed_failure

PC_SHELL_TOOL_NAME = "pc_shell"
PC_SHELL_START_TOOL_NAME = "pc_shell_start"
PC_SHELL_READ_TOOL_NAME = "pc_shell_read"
PC_SHELL_STOP_TOOL_NAME = "pc_shell_stop"
PC_SHELL_INPUT_TOOL_NAME = "pc_shell_input"
PC_JOBS_RECENT_TOOL_NAME = "pc_jobs_recent"
PC_SHELL_TOOL_NAMES = frozenset({
    PC_SHELL_TOOL_NAME, PC_SHELL_START_TOOL_NAME,
    PC_SHELL_READ_TOOL_NAME, PC_SHELL_STOP_TOOL_NAME, PC_SHELL_INPUT_TOOL_NAME,
    PC_JOBS_RECENT_TOOL_NAME,
})
PC_JOBS_RECENT_DEFAULT_LIMIT = 10
PC_JOBS_RECENT_MAX_LIMIT = JOBS_RECENT_MAX_RESULTS_MEMBER
#: Rows read before the receipt filter; the filter costs one lookup per row.
_PC_JOBS_RECENT_SCAN_FACTOR = 2
#: #7188 R4 ② — the tool's shell vocabulary is the shared table's
#: (``padiem_ai_core.pc_shell_selection``); the name stays for the schema and
#: the existing imports.
PC_SHELL_SHELLS = PC_SHELL_NAMES
PC_SHELL_DEFAULT_WAIT_SECONDS = 120
# Member request validation. The transport's handoff and the PC process have
# separate lifetimes.
PC_SHELL_MAX_WAIT_SECONDS = 150
PC_SHELL_MAX_CWD_CHARS = 2_048  # Interactive session framing only.
PC_SHELL_START_TTL_SECONDS = 3600
PC_SHELL_READ_DEFAULT_BYTES = 32_768
# Only an optional readback rides the receipt response. Execution is separate.
PC_SHELL_RECEIPT_RESPONSE_SECONDS = 25  # tier-limit-keep: 3 receiving-side reply window; execution continues and is read with pc_shell_read
PC_SHELL_INLINE_READ_SECONDS = 1.0
PC_SHELL_READ_LONG_POLL_SECONDS = 20.0  # tier-limit-keep: 3 upstream response budget
PC_SHELL_READ_RETRY_SECONDS = 10  # tier-limit-keep: 3 receiving-side re-read interval suggested while a job runs
_UTF8_MAX_BYTES = 4  # tier-limit-keep: 4 the longest UTF-8 character; a window the store cut is short by at most 3 bytes
PC_SHELL_READ_PROBE_SECONDS = 1.0  # tier-limit-keep: 2 avoid duplicate client checks
#: One pc_shell_read reply is the MCP message the client receives: the whole JSON-RPC body.
#: 12-03 04:24 UTC: an admin's read of an 8,640,000-byte stored copy came back as one reply,
#: and the receiving side refused it ("message too large"), closing the connection. The same
#: copy read in 262,144-byte windows, one reply each, came back equal to the original. The
#: receiving side's exact limit is not known here, so the reply is held to 256 KiB, the unit
#: pc_chunk_result.py already checks a PC output against. The output sits in the reply twice,
#: each copy escaped by the JSON encoder, so the window is sized by the measured reply.
PC_SHELL_READ_REPLY_MAX_BYTES = 256 * 1024  # tier-limit-keep: 3 receiving-side MCP message size
_REPLY_ENVELOPE_RESERVE_BYTES = 2 * 1024  # tier-limit-keep: 3 receiving-side MCP message size; room for the JSON-RPC id and protocol fields
_MIN_REPLY_EXPANSION = 2  # the output is in the reply twice (text and structuredContent)
_RETRY_KEY = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_DISPATCH_ID = re.compile(r"dsp_[0-9a-f]{32}\Z")
_OUTPUT_HANDLE = re.compile(r"[0-9a-f]{64}\Z")
#: Ops issue 102: a finished large read whose stored copy is still being made.
PC_OUTPUT_STAGING = "pc_output_staging"
#: #9588: set when the queue did not answer the pin read of an original that is still there.
_PIN_UNANSWERED = contextvars.ContextVar("pc_pin_unanswered", default=False)
_LOGGER = logging.getLogger("padiem_chat.request")


def _exception_name(exc) -> str:
    """One closed token naming the exception class, never its message."""
    name = exc.__class__.__name__
    return name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name) else "Exception"


def _log_store_failure(status: str, exc, started: float) -> None:
    """One line for a swallowed store/reader exception, in the dispatch style.

    The class name and elapsed time only: never the exception message, file
    content or any token-bearing value.
    """
    _LOGGER.warning(json.dumps(
        {"event": "mcp_operation", "status": status, "stage": "mcp_gateway_shell",
         "exception": _exception_name(exc),
         "elapsed_ms": int((time.monotonic() - started) * 1000)},
        separators=(",", ":")))
_NOW = time.monotonic

PC_DEVICE_DESCRIPTION = (
    "대상 PC입니다. pc_devices가 알려 준 표시 이름이나 id6를 씁니다. 비우면 연결의 기본 PC를 씁니다. "
    "다른 PC는 SSH가 아니라 이 device 인자로 고릅니다. 목록은 pc_devices."
)
PC_SHELL_DEVICE_PROPERTY = {
    "type": "string", "maxLength": 128,
    "description": PC_DEVICE_DESCRIPTION,
}
PC_SHELL_MODES = ("system", "user")
PC_SHELL_MODE_PROPERTY = {
    "type": "string", "enum": list(PC_SHELL_MODES),
    "description": "실행 세션입니다. 사용자 모드가 켜진 배포에서 mode를 생략하면 user로 실행합니다. system은 mode=system으로 명시하며, 사용자 모드가 꺼진 배포의 생략 기본값은 system입니다.",
}


def _shell_base_properties(*, max_wait_seconds: int | None = PC_SHELL_MAX_WAIT_SECONDS):
    return {
        "device": dict(PC_SHELL_DEVICE_PROPERTY),
        "retry_key": {
            "type": "string", "minLength": 1, "maxLength": 128,
            "pattern": "^[A-Za-z0-9._:-]+$",
            "description": "새 명령마다 새 키를 쓰고, 응답을 잃어 같은 명령을 다시 요청할 때는 같은 키를 쓰세요. 대화형 세션에는 사용할 수 없습니다.",
        },
        "command": {
            "type": "string", "minLength": 1,
            "description": "연결된 PC에서 실행할 명령입니다. 실행 시간 제한은 없습니다.",
        },
        "cwd": {
            "type": "string", "minLength": 1,
            "description": "실행 폴더입니다. 생략하면 PC의 기본 작업 폴더를 씁니다.",
        },
        "shell": {
            "type": "string", "enum": list(PC_SHELL_SHELLS),
            "description": "사용할 셸입니다. 기본값은 powershell입니다.",
        },
        "wait_seconds": {
            "type": "integer", "minimum": 1,
            **({"maximum": max_wait_seconds} if max_wait_seconds is not None else {}),
            "description": "호환용 응답 대기 옵션입니다. 작업 ID는 접수 직후 돌아오며 PC 명령은 계속 실행됩니다.",
        },
    }


PC_SHELL_PROPERTIES = {**_shell_base_properties(), "mode": dict(PC_SHELL_MODE_PROPERTY)}
PC_SHELL_START_PROPERTIES = {
    key: dict(PC_SHELL_PROPERTIES[key]) for key in ("command", "cwd", "shell", "mode", "device", "retry_key")
}
PC_SHELL_READ_PROPERTIES = {
    "job_id": {"type": "string", "minLength": 36, "maxLength": 36,
               "description": "pc_shell 또는 pc_shell_start가 돌려준 Claw 작업 ID입니다."},
    "offset": {"type": "integer", "minimum": 0,
               "description": "출력 핸들의 시작 위치(바이트)입니다."},
    "length": {"type": "integer", "minimum": 1,
               "description": "읽을 바이트 수입니다. 응답이 나뉘면 next_offset부터 이어 읽습니다."},
    "wait_seconds": {"type": "integer", "minimum": 0,  # tier-limit-keep: 3 existing shell-read reply window
                     "maximum": int(PC_SHELL_READ_LONG_POLL_SECONDS),
                     "description": "일반 명령의 서버 보관 출력만 기다리는 초. 0은 즉시 조회입니다."},
    "device": dict(PC_SHELL_DEVICE_PROPERTY),
}
PC_JOBS_RECENT_PROPERTIES = {
    "device": dict(PC_SHELL_DEVICE_PROPERTY),
    "limit": {"type": "integer", "minimum": 1,
              "description": "한 번에 보여 줄 최근 작업 수입니다. 기본 10건이며 회원은 최대 "
              f"{PC_JOBS_RECENT_MAX_LIMIT}건입니다."},
    "cursor": {"type": "string", "minLength": CURSOR_CHARS, "maxLength": CURSOR_CHARS,
               "description": "관리자는 이전 응답의 next_cursor를 전달해 다음 작업을 읽습니다."},
}
PC_SHELL_STOP_PROPERTIES = {
    "job_id": dict(PC_SHELL_READ_PROPERTIES["job_id"]),
    "device": dict(PC_SHELL_DEVICE_PROPERTY),
}


def pc_shell_read_properties(*, max_read_bytes: int | None = MEMBER_LIMITS.shell_read_max_bytes):
    length = dict(PC_SHELL_READ_PROPERTIES["length"])
    if max_read_bytes is not None:
        length["maximum"] = max_read_bytes
    return {**PC_SHELL_READ_PROPERTIES, "length": length}


def _pc_shell_user_mode_enabled(request_or_settings=None) -> bool:
    if request_or_settings is None:
        return False
    settings = getattr(request_or_settings, "app", None)
    settings = getattr(settings, "state", None)
    settings = getattr(settings, "settings", request_or_settings)
    if getattr(request_or_settings, "app", None) is None and hasattr(request_or_settings, "mcp_pc_shell_user_mode_enabled"):
        settings = request_or_settings
    return bool(getattr(settings, "mcp_pc_shell_user_mode_enabled", False))


def pc_shell_properties(*, user_mode_enabled: bool = False,
                        max_wait_seconds: int | None = PC_SHELL_MAX_WAIT_SECONDS):
    props = _shell_base_properties(max_wait_seconds=max_wait_seconds)
    if user_mode_enabled:
        props["mode"] = dict(PC_SHELL_MODE_PROPERTY)
    return props


def pc_shell_start_properties(*, user_mode_enabled: bool = False):
    base = pc_shell_properties(user_mode_enabled=user_mode_enabled)
    return {key: dict(base[key]) for key in ("command", "cwd", "shell", "device", "retry_key") + (("mode",) if user_mode_enabled else ())}


def _command_material(arguments: Mapping) -> bool:
    key = arguments.get("retry_key")
    if "retry_key" in arguments and (not isinstance(key, str) or not _RETRY_KEY.fullmatch(key)):
        return False
    command = arguments.get("command")
    if (not isinstance(command, str) or not command
            or any(ord(char) < 32 and char not in "\t\r\n" for char in command)):
        return False
    cwd = arguments.get("cwd")
    if cwd is not None and (
            not isinstance(cwd, str) or not cwd or any(ord(char) < 32 for char in cwd)):
        return False
    try:
        command.encode("utf-8")
        if cwd is not None:
            cwd.encode("utf-8")
    except UnicodeEncodeError:
        return False
    shell = arguments.get("shell", PC_SHELL_DEFAULT_NAME)
    return isinstance(shell, str) and shell in PC_SHELL_SHELLS


def _valid_job_id(value) -> bool:
    return isinstance(value, str) and _DISPATCH_ID.fullmatch(value) is not None


def _mode_argument_valid(arguments: Mapping, *, allow_user_mode: bool) -> bool:
    if "mode" not in arguments:
        return True
    mode = arguments.get("mode")
    if not isinstance(mode, str) or mode not in PC_SHELL_MODES:
        return False
    return allow_user_mode or mode == "system"


def validate_pc_shell_arguments(arguments, *, user_mode_enabled: bool | None = None,
                                max_wait_seconds: int | None = PC_SHELL_MAX_WAIT_SECONDS) -> bool:
    allowed = set(pc_shell_properties(user_mode_enabled=True if user_mode_enabled is None else bool(user_mode_enabled)))
    if not isinstance(arguments, Mapping) or not set(arguments) <= allowed:
        return False
    if "command" not in arguments or not _command_material(arguments):
        return False
    if not _mode_argument_valid(arguments, allow_user_mode=True if user_mode_enabled is None else bool(user_mode_enabled)):
        return False
    wait = arguments.get("wait_seconds", PC_SHELL_DEFAULT_WAIT_SECONDS)
    return (type(wait) is int and wait >= 1 and
            (max_wait_seconds is None or wait <= max_wait_seconds))


def validate_pc_shell_start_arguments(arguments, *, user_mode_enabled: bool | None = None,
                                      session_enabled: bool | None = None,
                                      session_limits=MEMBER_LIMITS) -> bool:
    if isinstance(arguments, Mapping) and arguments.get("interactive") is True:
        from .mcp_gateway_session import validate_pc_session_start_arguments
        return session_enabled is not False and validate_pc_session_start_arguments(
            arguments, limits=session_limits)
    if isinstance(arguments, Mapping) and "interactive" in arguments:
        if session_enabled is False or arguments["interactive"] is not False:
            return False
        arguments = {k: v for k, v in arguments.items() if k != "interactive"}
    allowed = set(pc_shell_start_properties(user_mode_enabled=True if user_mode_enabled is None else bool(user_mode_enabled)))
    if not (isinstance(arguments, Mapping) and set(arguments) <= allowed
            and "command" in arguments and _command_material(arguments)):
        return False
    return _mode_argument_valid(arguments, allow_user_mode=True if user_mode_enabled is None else bool(user_mode_enabled))


def validate_pc_shell_read_arguments(arguments, *, session_enabled: bool | None = None,
                                     max_read_bytes: int | None = MEMBER_LIMITS.shell_read_max_bytes,
                                     max_wait: int | None = MEMBER_LIMITS.shell_input_wait_ms) -> bool:
    if isinstance(arguments, Mapping) and "wait_seconds" in arguments:
        wait = arguments["wait_seconds"]
        if (type(wait) is not int or not 0 <= wait <= PC_SHELL_READ_LONG_POLL_SECONDS
                or set(arguments) & {"wait_ms", "status_only"}):
            return False
    if isinstance(arguments, Mapping) and set(arguments) & {"wait_ms", "status_only"}:
        from .mcp_gateway_session import _range_valid
        if (session_enabled is False or not _range_valid(arguments, max_length=max_read_bytes, max_wait=max_wait)
                or type(arguments.get("status_only", False)) is not bool):
            return False
        arguments = {k: v for k, v in arguments.items() if k not in {"wait_ms", "status_only"}}
    if not isinstance(arguments, Mapping) or not set(arguments) <= set(PC_SHELL_READ_PROPERTIES):
        return False
    offset = arguments.get("offset", 0)
    length = arguments.get("length", PC_SHELL_READ_DEFAULT_BYTES)
    return (
        _valid_job_id(arguments.get("job_id"))
        and isinstance(offset, int) and not isinstance(offset, bool) and offset >= 0
        and isinstance(length, int) and not isinstance(length, bool)
        and length >= 1 and (max_read_bytes is None or length <= max_read_bytes)
    )


def validate_pc_shell_stop_arguments(arguments, *, session_enabled: bool | None = None) -> bool:
    if isinstance(arguments, Mapping) and set(arguments) & {"offset", "length"}:
        from .mcp_gateway_session import _range_valid
        if session_enabled is False or not _range_valid(arguments):
            return False
        arguments = {k: v for k, v in arguments.items() if k not in {"offset", "length"}}
    # The advertised schema (PC_SHELL_STOP_PROPERTIES) includes the optional
    # ``device`` selector shared by every PC tool, so an accepted call must not be
    # rejected for passing it. The job id alone names the job; ``device`` is not
    # needed to find it and is not used here.
    if not isinstance(arguments, Mapping) or not set(arguments) <= set(PC_SHELL_STOP_PROPERTIES):
        return False
    device = arguments.get("device")
    if device is not None and not isinstance(device, str):
        return False
    return "job_id" in arguments and _valid_job_id(arguments.get("job_id"))


def validate_shell_tool_arguments(
    tool_name: str, arguments, *, user_mode_enabled: bool | None = None,
    session_enabled: bool | None = None, max_wait_seconds: int | None = PC_SHELL_MAX_WAIT_SECONDS,
    max_read_bytes: int | None = MEMBER_LIMITS.shell_read_max_bytes,
    session_limits=MEMBER_LIMITS,
) -> bool:
    if tool_name == PC_SHELL_TOOL_NAME:
        return validate_pc_shell_arguments(arguments, user_mode_enabled=user_mode_enabled,
                                           max_wait_seconds=max_wait_seconds)
    if tool_name == PC_SHELL_START_TOOL_NAME:
        return validate_pc_shell_start_arguments(
            arguments, user_mode_enabled=user_mode_enabled, session_enabled=session_enabled,
            session_limits=session_limits)
    if tool_name == PC_SHELL_READ_TOOL_NAME:
        return validate_pc_shell_read_arguments(
            arguments, session_enabled=session_enabled, max_read_bytes=max_read_bytes,
            max_wait=session_limits.shell_input_wait_ms)
    if tool_name == PC_SHELL_STOP_TOOL_NAME:
        return validate_pc_shell_stop_arguments(arguments, session_enabled=session_enabled)
    if tool_name == PC_JOBS_RECENT_TOOL_NAME:
        return validate_pc_jobs_recent_arguments(arguments)
    if tool_name == PC_SHELL_INPUT_TOOL_NAME:
        from .mcp_gateway_session import validate_pc_session_input_arguments
        return session_enabled is not False and validate_pc_session_input_arguments(arguments, limits=session_limits)
    return False


def _pc_shell_default_mode(user_mode_enabled: bool) -> str:
    """The one default-mode decision for pc_shell and pc_shell_start."""
    return "user" if user_mode_enabled else "system"


def normalize_pc_shell_arguments(
    arguments: Mapping, *, user_mode_enabled: bool = False,
    max_wait_seconds: int | None = PC_SHELL_MAX_WAIT_SECONDS,
) -> dict:
    if not validate_pc_shell_arguments(arguments, max_wait_seconds=max_wait_seconds):
        raise ValueError("Invalid MCP PC shell arguments")
    wait = arguments.get("wait_seconds", PC_SHELL_DEFAULT_WAIT_SECONDS)
    return {"command": arguments["command"], "cwd": arguments.get("cwd"),
            "shell": arguments.get("shell", PC_SHELL_DEFAULT_NAME),
            "mode": arguments.get("mode", _pc_shell_default_mode(user_mode_enabled)),
            "wait_seconds": wait,
            **({"retry_key": arguments["retry_key"]} if "retry_key" in arguments else {})}


def normalize_pc_shell_start_arguments(
    arguments: Mapping, *, user_mode_enabled: bool = False,
    session_limits=MEMBER_LIMITS,
) -> dict:
    if not validate_pc_shell_start_arguments(arguments, session_limits=session_limits):
        raise ValueError("Invalid MCP PC shell start arguments")
    if arguments.get("interactive") is True:
        return {**arguments, "command": arguments.get("command", ""),
                "cwd": arguments.get("cwd"), "shell": arguments.get("shell", PC_SHELL_DEFAULT_NAME),
                "mode": arguments.get("mode", _pc_shell_default_mode(user_mode_enabled))}
    return {"command": arguments["command"], "cwd": arguments.get("cwd"),
            "shell": arguments.get("shell", PC_SHELL_DEFAULT_NAME),
            "mode": arguments.get("mode", _pc_shell_default_mode(user_mode_enabled)),
            **({"retry_key": arguments["retry_key"]} if "retry_key" in arguments else {})}


def keyed_shell_run_id(*, uid: str, token_id: str, retry_key: str) -> str:
    material = json.dumps(["mcp-shell-retry-v1", uid, token_id, retry_key], separators=(",", ":"))
    return "chat_pcq_" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]


def _shell_retry_fingerprint(device_id: str, arguments: Mapping) -> str:
    # Bind the requested command, not the rendered wrapper, so a restart or
    # rollout between submission and retry cannot change this identity.
    material = [device_id, arguments["command"], arguments.get("cwd"),
                arguments.get("shell", PC_SHELL_DEFAULT_NAME), arguments.get("mode", "system")]
    return hashlib.sha256(json.dumps(material, separators=(",", ":")).encode("utf-8")).hexdigest()


def normalize_pc_shell_read_arguments(
    arguments: Mapping, *, max_read_bytes: int | None = MEMBER_LIMITS.shell_read_max_bytes,
) -> dict:
    if not validate_pc_shell_read_arguments(arguments, max_read_bytes=max_read_bytes):
        raise ValueError("Invalid MCP PC shell read arguments")
    return {"job_id": arguments["job_id"],
            "offset": arguments.get("offset", 0),
            "length": arguments.get("length", PC_SHELL_READ_DEFAULT_BYTES),
            **{k: arguments[k] for k in ("wait_ms", "status_only", "wait_seconds") if k in arguments}}


def validate_pc_jobs_recent_arguments(arguments) -> bool:
    if not isinstance(arguments, Mapping) or not set(arguments) <= set(PC_JOBS_RECENT_PROPERTIES):
        return False
    device = arguments.get("device")
    if device is not None and not isinstance(device, str):
        return False
    limit = arguments.get("limit", PC_JOBS_RECENT_DEFAULT_LIMIT)
    if type(limit) is not int or limit < 1:
        return False
    if "cursor" in arguments and not valid_recent_jobs_cursor_shape(arguments["cursor"]):
        return False
    return True


def normalize_pc_jobs_recent_arguments(arguments: Mapping) -> dict:
    if not validate_pc_jobs_recent_arguments(arguments):
        raise ValueError("Invalid MCP recent PC jobs arguments")
    return {
        "limit": arguments.get("limit", PC_JOBS_RECENT_DEFAULT_LIMIT),
        **({"cursor": arguments["cursor"]} if "cursor" in arguments else {}),
    }


def normalize_pc_shell_stop_arguments(arguments: Mapping) -> dict:
    if not validate_pc_shell_stop_arguments(arguments):
        raise ValueError("Invalid MCP PC shell stop arguments")
    return {"job_id": arguments["job_id"], **{k: arguments[k] for k in ("offset", "length") if k in arguments}}


def _b64(value: str) -> str:
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def build_pc_shell_command(arguments: Mapping, *, output_shell: str | None = None, capture_progress=False) -> str:
    """Encode command material into a static PowerShell dispatcher command.

    The command remains a parameter to the common Claw executor. Long-running
    work is supervised by RemoteBackgroundJobs, not by an MCP-side worker.

    #7188 R4 ② — the script no longer branches on ``$env:PADIEM_MCP_SHELL``.
    The shared table (``padiem_ai_core.pc_shell_selection.resolve_shell``)
    resolves the tool's shell name once, and the resolved launcher travels as
    env assignments for the selected runner. The name itself still
    rides in the command text so a dispatch row says which shell was chosen.
    #7188 R4 ③ — when the table carries candidates (bash: the Git Bash
    roots), the tail probes them in order instead of trusting the PATH: the
    bare ``bash.exe`` hunt picks ``C:\\Windows\\System32\x08ash.exe`` (WSL)
    first, which measured as a failed run on COM1 (#7266 manual check). No
    hit means the same ``shell_unavailable`` exit 127, with no PATH fallback.

    #9530 — cmd and bash receive the command in a temp file, not as a native
    argument. Windows PowerShell 5.1 quotes that argument without escaping
    embedded quotes, and the receiving shell parses the command line again,
    so ``\n`` lost its backslash and quoted commands were truncated. The
    reference path already writes a file; both paths now run the same bytes
    (bash ``--login <file>``, cmd ``/q /d /s /c <file>``) and close the
    child's stdin so a login profile cannot wait on it. This is generated
    PowerShell text, not PC executor code: no executor release is needed.
    """
    if not _command_material(arguments) or (output_shell is not None and output_shell not in PC_SHELL_SHELLS):
        raise ValueError("Invalid MCP PC shell arguments")
    command_b64 = _b64(arguments["command"])
    cwd_b64 = _b64(arguments["cwd"]) if arguments.get("cwd") else ""
    shell = arguments.get("shell", PC_SHELL_DEFAULT_NAME)
    launch = resolve_shell(shell, lane="system")
    script = r"""
$ErrorActionPreference='Continue';$ProgressPreference='SilentlyContinue'
try{[Console]::OutputEncoding=[Text.Encoding]::UTF8}catch{}
$d=$null;if($env:PADIEM_MCP_CWD_B64){$d=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:PADIEM_MCP_CWD_B64));if(-not(Test-Path -LiteralPath $d -PathType Container)){[Console]::Error.WriteLine('cwd_invalid');exit 126};Set-Location -LiteralPath $d}
try {
"""
    if launch.encode_command:
        script += r"""
  $file=(Get-Command $env:PADIEM_MCP_SHELL_FILE -CommandType Application -ErrorAction SilentlyContinue).Source
  if(-not $file){[Console]::Error.WriteLine('shell_unavailable');exit 127}
  $args=@($env:PADIEM_MCP_SHELL_ARGS.Split(' '))
  $nested=@'
$ErrorActionPreference='Continue'
$ProgressPreference='SilentlyContinue'
try{[Console]::OutputEncoding=[Text.Encoding]::UTF8}catch{}
$body=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:PADIEM_MCP_COMMAND_B64))
. ([ScriptBlock]::Create($body))
$success=$?
if($null -ne $LASTEXITCODE){exit [int]$LASTEXITCODE}
if(-not $success){exit 1}
exit 0
'@
"""
    else:
        # Keep the native launcher's argument handling in a child whose
        # stdout and stderr are pipes, before the mesh console formats them.
        script += r"""
  $file=Join-Path $PSHOME 'powershell.exe'
  $args=@('-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-OutputFormat','Text','-EncodedCommand')
  $nested=@'
$ErrorActionPreference='Continue';$ProgressPreference='SilentlyContinue'
try{[Console]::OutputEncoding=[Text.Encoding]::UTF8}catch{}
function _padiem_bash_ok($p){if(-not $p){return $false};$p=([string]$p).Replace('/','\');if(-not (Test-Path -LiteralPath $p -PathType Leaf)){return $false};if($p -imatch [regex]::Escape('\windows\system32\')){return $false};if((Split-Path $p -Leaf) -ieq 'wsl.exe'){return $false};return $true}
$c=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:PADIEM_MCP_COMMAND_B64))
try{$cands=$env:PADIEM_MCP_SHELL_CANDIDATES;if($cands){$file=$null;foreach($k in 'HKLM:\SOFTWARE\GitForWindows','HKLM:\SOFTWARE\WOW6432Node\GitForWindows','HKCU:\SOFTWARE\GitForWindows'){$ip=(Get-ItemProperty -Path $k -ErrorAction SilentlyContinue).InstallPath;if($ip){$p=Join-Path $ip 'bin\bash.exe';if(_padiem_bash_ok $p){$file=$p;break}}};if(-not $file){$g=Get-Command git.exe -ErrorAction SilentlyContinue;if($g){$d=Split-Path $g.Source;foreach($rel in '..\bin\bash.exe','..\..\bin\bash.exe'){$p=[IO.Path]::GetFullPath((Join-Path $d $rel));if(_padiem_bash_ok $p){$file=$p;break}}}};if(-not $file){foreach($cand in $cands.Split(';')){$p=[Environment]::ExpandEnvironmentVariables($cand);if(_padiem_bash_ok $p){$file=$p;break}}};if(-not $file){[Console]::Error.WriteLine('shell_unavailable');exit 127}}else{$file=$env:PADIEM_MCP_SHELL_FILE;if(-not(Get-Command $file -ErrorAction SilentlyContinue)){[Console]::Error.WriteLine('shell_unavailable');exit 127}}
$tmp=[IO.Path]::GetTempPath()+[IO.Path]::GetRandomFileName()
if($cands){[IO.File]::WriteAllText($tmp,$c);$args=@('--login',$tmp)}else{$tmp+='.cmd';[IO.File]::WriteAllText($tmp,('@chcp 65001>nul'+[Environment]::NewLine+$c));$args=@('/q','/d','/s','/c',$tmp)}
& $file @args;$code=0;if($null -ne $LASTEXITCODE){$code=[int]$LASTEXITCODE};exit $code
}catch{[Console]::Error.WriteLine($_.Exception.Message);exit 1}finally{if($tmp){Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue}}
'@
"""
    # The mesh console carries one ASCII record. Preserve both child streams
    # before the console gets a chance to decode the native output.
    script += r"""
  $args+=[Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($nested))
  $start=New-Object Diagnostics.ProcessStartInfo
  $start.FileName=$file
  $start.WorkingDirectory=(Get-Location).ProviderPath
  $start.Arguments=$args -join ' '
  $start.UseShellExecute=$false
  $start.CreateNoWindow=$true
  $start.RedirectStandardOutput=$true
  $start.RedirectStandardError=$true
  if($env:PADIEM_MCP_SHELL_ENC -ne '1'){$start.RedirectStandardInput=$true}
  $out=New-Object IO.MemoryStream
  $err=New-Object IO.MemoryStream
  $process=[Diagnostics.Process]::Start($start)
  try {
    if($env:PADIEM_MCP_SHELL_ENC -ne '1'){try{$process.StandardInput.Close()}catch{}}
    $copyOut=$process.StandardOutput.BaseStream.CopyToAsync($out)
    $copyErr=$process.StandardError.BaseStream.CopyToAsync($err)
    $process.WaitForExit()
    [void]$copyOut.GetAwaiter().GetResult()
    [void]$copyErr.GetAwaiter().GetResult()
    $code=$process.ExitCode
    $stdout=[Convert]::ToBase64String($out.ToArray())
    $stderr=[Convert]::ToBase64String($err.ToArray())
    Write-Output ('@@STREAMS@@'+$stdout+':'+$stderr)
  } finally {
    $process.Dispose()
    $out.Dispose()
    $err.Dispose()
  }
  exit $code
} catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }
""".replace("@@STREAMS@@", PC_SHELL_STREAMS_PREFIX)
    if capture_progress:
        from .pc_system_shell_progress import with_stdout_progress

        script = with_stdout_progress(script)
    script_b64 = base64.b64encode(script.strip().encode("utf-16-le")).decode("ascii")
    # PowerShell command text is fixed, and user values are base64 data only.
    # The executor runs this command inside its own PowerShell envelope and
    # reads the reply marker from that wrapper. An outer exit here would end
    # the wrapper before the envelope is written; the nested shell's code
    # already lands in $LASTEXITCODE, which the executor's sentinel reports.
    # The launcher lines come from the shared table and are table constants,
    # so the single-quote wrapping is exact.
    return (
        "$env:PADIEM_MCP_COMMAND_B64='" + command_b64 + "';"
        "$env:PADIEM_MCP_CWD_B64='" + cwd_b64 + "';"
        "$env:PADIEM_MCP_SHELL='" + (output_shell or shell) + "';"
        + system_launch_env_lines(launch)
        + "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand "
        + script_b64
    )


#: #7076d/#7105/#7188 R4 ② — where this tool's shell vocabulary meets the
#: helper's. The meeting itself now lives in the shared table
#: (``padiem_ai_core.pc_shell_selection``): ``resolve_user_helper_shell`` maps
#: the identity probe to the helper's dedicated ``whoami`` shell; ``bash``,
#: ``powershell`` and ``cmd`` pass through as the shell the user session
#: runs — bash is the helper's Git Bash stage-2 shell now (the owner banned
#: WSL on the PC; the helper's ``wsl`` shell is gone). The names stay here
#: for existing imports.
USER_HELPER_SHELL_FOR_BASH = SHELL_BASH
USER_HELPER_SHELL_FOR_WHOAMI = SHELL_WHOAMI
# #7107: request material only. 0 means the helper has no execution deadline;
# the command runs until it ends and the owner stops it through pc_shell_stop.
USER_HELPER_TIMEOUT_SECONDS = 0


def build_pc_shell_user_material(arguments: Mapping) -> str:
    """#7076d — the helper request material for one ``mode=user`` command.

    The canonical wire contract is #7065 stage-1
    (``claw_connect.user_session_helper``, ``parse_request``/``HelperRequest``):
    a JSON object carrying ``shell``/``command``/``cwd``/``timeout_seconds``/
    ``distro``. The executor unwraps exactly this shape
    (``local_agent_oracle_mesh_executor.py:1550-1570``), and the PC's pipe client
    adds ``request_id`` and the HMAC ``nonce`` because only that PC holds the
    deployment secret they are signed with.

    This is deliberately NOT ``build_pc_shell_command``: that string is the
    SYSTEM lane's PowerShell dispatcher, and sending it here is what made a
    ``mode=user`` request arrive as something the user-session helper can never
    parse.
    """
    if not _command_material(arguments):
        raise ValueError("Invalid MCP PC shell arguments")
    command = arguments["command"]
    shell = arguments.get("shell", PC_SHELL_DEFAULT_NAME)
    helper_shell = resolve_user_helper_shell(shell, command=command)
    return json.dumps({
        "shell": helper_shell,
        "command": command,
        "cwd": arguments.get("cwd"),
        "timeout_seconds": USER_HELPER_TIMEOUT_SECONDS,
        "distro": None,
    }, ensure_ascii=True, separators=(",", ":"))


async def _dispatch_command(request, *, command, run_id, device_id, trusted_owner,
                            user_mode=False, detach_console=False, shell_retry_fingerprint=None,
                            shell_input=False):
    from .oracle_mesh_read_return_routes import dispatch_oracle_mesh_command_intent
    return await dispatch_oracle_mesh_command_intent(
        request, command=command,
        wire={"run_id": run_id, "device_id": device_id, "confirmed": True},
        trusted_owner=trusted_owner, background=True,
        job_operation={"op": "shell", "detached": detach_console},
        ttl_seconds=PC_SHELL_START_TTL_SECONDS,
        user_mode=user_mode,
        **({"shell_input": True} if shell_input else {}),
        **({"shell_retry_fingerprint": shell_retry_fingerprint} if shell_retry_fingerprint else {}),
    )


def _response_payload(response):
    try:
        payload = json.loads(bytes(getattr(response, "body", b"")).decode("utf-8"))
    except (TypeError, ValueError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


async def _dispatch_row(request, *, uid, dispatch_id):
    store = getattr(request.app.state, "history_store", None)
    reader = getattr(store, "get_oracle_mesh_dispatch_for_owner", None)
    if not callable(reader):
        return None
    try:
        return await reader(user_id=uid, dispatch_id=dispatch_id)
    except Exception:
        return None


class _JobLookupUnavailable(Exception):
    """#9588: the job row or its receipt could not be read; it is not a missing job."""


def _queue_unanswered(exc) -> bool:
    from .queue_store_proxy import queue_unanswered
    return queue_unanswered(exc)


async def _private_dispatch_row(request, *, uid, dispatch_id, strict=False):
    store = getattr(request.app.state, "history_store", None)
    reader = getattr(store, "get_pc_output_dispatch_for_owner", None)
    if not callable(reader):
        return None
    try:
        return await reader(user_id=uid, dispatch_id=dispatch_id)
    except Exception:
        if strict:
            raise _JobLookupUnavailable() from None
        return None


async def _read_original(request, *, uid, dispatch, run_row):
    from .claw_local_task_result_projection import result_message_id
    from .history import validate_conversation_id
    store = getattr(request.app.state, "history_store", None)
    reader = getattr(store, "read_oracle_mesh_original", None)
    if not callable(reader):
        return None
    started = time.monotonic()
    try:
        conversation_id = validate_conversation_id(run_row.get("conversation_id"))
        if not conversation_id:
            return None
        message_id = result_message_id(
            conversation_id=conversation_id, command_id=dispatch["command_id"],
            revision_ref=dispatch["revision_ref"],
        )
        stored = await reader(user_id=uid, dispatch_id=dispatch["dispatch_id"],
                              conversation_id=conversation_id, message_id=message_id)
    except Exception as exc:
        if _queue_unanswered(exc):
            # #9588: no answer is not a missing original; a reader can say "finishing".
            _PIN_UNANSWERED.set(True)
            _log_store_failure(PC_OUTPUT_STAGING, exc, started)
            return None
        _log_store_failure("pc_output_unavailable", exc, started)
        return None
    if not isinstance(stored, tuple) or len(stored) != 2:
        return None
    content, digest = stored
    if (not isinstance(content, bytes) or not isinstance(digest, str)
            or hashlib.sha256(content).hexdigest() != digest
            or digest != dispatch.get("result_sha256")
            or len(content) != dispatch.get("result_bytes")):
        return None
    # Display decode only (#9124-10): stored bytes stay raw; BOM, UTF-16
    # and cp949 output is read as the PC printed it instead of vanishing.
    from padiem_ai_core.output_store import decode_output_bytes

    return decode_output_bytes(content)


async def _authorize_job(request, *, identity, job_id, require_receipt=True, allow_read=False,
                         strict=False):
    """Bind a job to (user, token, the PC the job itself names).

    2026-11-04 multi-device: one token can start jobs on several PCs, so the
    job row - not the token's default PC - decides which PC a follow-up read
    or stop touches (the Desktop Commander #599 shape: a job id must reach the
    machine that ran it). The receipt still binds the exact start call:
    (user, token, the PC the job was started on), read from the row.

    With ``strict`` a store that raised is reported as _JobLookupUnavailable instead of
    None, so a read can say "try again" rather than "no such job" (#9588).
    """
    if not _valid_job_id(job_id):
        return None
    row = await _private_dispatch_row(request, uid=identity["user_id"], dispatch_id=job_id,
                                      strict=strict)
    if (not isinstance(row, dict) or row.get("dispatch_id") != job_id
            or (row.get("kind") != "command" and not (allow_read and row.get("kind") == "read"))
            or row.get("user_id") != identity["user_id"]
            or not is_pc_device_id(row.get("device_id"))):
        return None
    if require_receipt:
        mcp_store = getattr(request.app.state, "mcp_gateway_store", None)
        scoped_identity = {**identity, "device_id": row["device_id"]}
        receipt_tool = getattr(mcp_store, "job_receipt_tool", None)
        if callable(receipt_tool):
            try:
                tool = await receipt_tool(identity=scoped_identity, job_id=job_id)
            except Exception:
                if strict:
                    raise _JobLookupUnavailable() from None
                return None
            return {**row, "_mcp_start_tool": tool} if tool else None
        owns = getattr(mcp_store, "owns_job_receipt", None)
        if not callable(owns):
            return None
        try:
            if not await owns(identity=scoped_identity, job_id=job_id):
                return None
        except Exception:
            if strict:
                raise _JobLookupUnavailable() from None
            return None
    return row


async def is_active_job_for_identity(request, *, identity, job_id) -> bool:
    """Used by the transport to keep stop available while the switch is off."""
    row = await _authorize_job(request, identity=identity, job_id=job_id)
    if row is None:
        return False
    public = await _dispatch_row(request, uid=identity["user_id"], dispatch_id=job_id)
    return isinstance(public, dict) and public.get("state") == "pending"


def _status(dispatch: Mapping) -> str:
    if dispatch.get("state") in {"pending", "received"}:
        return "running" if dispatch.get("claimed") is True or dispatch.get("state") == "received" else "queued"
    if dispatch.get("state") == "done":
        return "completed"
    if dispatch.get("state") in {"finishing", "store_failed"}:
        # #9588: store_failed holds a result that arrived and is stored again when the
        # executor resends it; the job has not failed and its output is not lost.
        return "finishing"
    if dispatch.get("termination") == "cancelled":
        return "cancelled"
    if turn_ended(dispatch):
        return "skipped"
    return "failed"


def _recent_status(row: Mapping) -> str:
    if row.get("state") == "pending" and row.get("expired") is True and row.get("claimed") is not True:
        return "expired"
    return _status(row)


async def _pc_jobs_recent_admin(request, identity: Mapping) -> bool:
    """관리자면 회원 상한(20)을 걸지 않는다(#34). 확인 실패는 회원으로 본다."""
    uid = identity.get("user_id")
    if not isinstance(uid, str) or not uid:
        return False
    try:
        from .platform_admin_authority import platform_authority_for
        return await platform_authority_for(request).is_global_model_admin(user_id=uid) is True
    except Exception as exc:
        log_swallowed_failure(
            _LOGGER, event="mcp_gateway_shell", stage="pc_jobs_recent_admin", exc=exc)
        return False


async def execute_pc_jobs_recent(request, *, identity: Mapping, arguments: Mapping) -> dict:
    """List only jobs this token can read on the selected device."""
    store = getattr(request.app.state, "history_store", None)
    mcp_store = getattr(request.app.state, "mcp_gateway_store", None)
    reader = getattr(store, "list_recent_pc_command_dispatches", None)
    page_reader = getattr(store, "page_recent_pc_command_dispatches", None)
    owns = getattr(mcp_store, "owns_job_receipt", None)
    unavailable = {"status": "unavailable", "code": "pc_jobs_unavailable",
                   "answer": "PC 작업 목록을 확인하지 못했습니다."}
    if not callable(owns):
        return unavailable

    grade_limit = limits_for_admin(await _pc_jobs_recent_admin(request, identity)).jobs_recent_max_results
    paginating = grade_limit is None and callable(page_reader)
    key = None
    if paginating:
        settings = getattr(getattr(request.app, "state", None), "settings", None)
        try:
            key = recent_jobs_cursor_key(getattr(settings, "session_secret", None))
        except ValueError:
            return unavailable
    cursor = arguments.get("cursor")
    before, total = None, 0
    if cursor is not None:
        if grade_limit is not None:
            return {"status": "denied", "code": "pc_jobs_cursor_admin_required",
                    "answer": "최근 작업 이어 보기는 관리자 도구입니다."}
        if not paginating:
            return unavailable
        try:
            before, total = decode_recent_jobs_cursor(cursor, identity, key)
        except ValueError:
            return {"status": "denied", "code": "pc_jobs_cursor_invalid",
                    "answer": "이 토큰과 기기에서 받은 다음 페이지 커서를 사용하세요."}
    limit = min(arguments.get("limit", PC_JOBS_RECENT_DEFAULT_LIMIT),
                PC_JOBS_RECENT_PAGE_SIZE if grade_limit is None else grade_limit)
    scan = min(PC_JOBS_RECENT_PAGE_SIZE, _PC_JOBS_RECENT_SCAN_FACTOR * limit)
    scope = {"user_id": identity["user_id"], "device_id": identity["device_id"]}
    has_more = False
    try:
        if paginating:
            page = await page_reader(**scope, limit=scan, before=before)
            if not isinstance(page, dict) or type(page.get("has_more")) is not bool:
                return unavailable
            rows = page.get("rows")
            has_more = page["has_more"]
        elif callable(reader):
            rows = await reader(**scope, limit=scan)
        else:
            return unavailable
    except Exception:
        return unavailable
    if not isinstance(rows, list) or (paginating and (len(rows) > scan or (has_more and not rows))):
        return unavailable

    jobs = []
    position = before
    visited = 0
    for visited, row in enumerate(rows, start=1):
        if paginating:
            admission_id = row.get("admission_id") if isinstance(row, Mapping) else None
            if not valid_admission_id(admission_id) or (position is not None and admission_id >= position):
                return unavailable
            position = admission_id
        if not isinstance(row, Mapping) or not _valid_job_id(row.get("dispatch_id")):
            continue
        try:
            owned = await owns(identity=dict(identity), job_id=row["dispatch_id"])
        except Exception:
            return unavailable
        if owned is not True:
            continue
        jobs.append({
            "job_id": row["dispatch_id"],
            "status": _recent_status(row),
            "exit_code": row.get("exit_code"),
            "has_output": row.get("has_output") is True,
            "result_bytes": row.get("result_bytes"),
            "created_at": row.get("created_at"),
            "expires_at": row.get("expires_at"),
        })
        total += 1
        if len(jobs) >= limit:
            break

    await attach_line_fields(store, user_id=identity["user_id"], device_id=identity["device_id"], jobs=jobs)

    next_cursor = None
    if paginating and (visited < len(rows) or has_more):
        try:
            next_cursor = encode_recent_jobs_cursor(position, total, identity, key)
        except ValueError:
            return unavailable
    if jobs:
        answer = f"이 토큰이 시작한 최근 PC 작업 {len(jobs)}건입니다. 출력은 pc_shell_read에 job_id를 넣어 읽습니다."
    elif next_cursor is not None:
        answer = "이 페이지에 이 토큰이 시작한 작업이 없습니다."
    else:
        answer = "이 기기에서 이 토큰이 시작한 최근 PC 작업이 없습니다."
    if next_cursor is not None:
        answer += " 이어 보려면 next_cursor를 다음 호출의 cursor에 넣으세요."
    result = {"status": "completed", "jobs": jobs, "answer": answer}
    if paginating:
        result.update(next_cursor=next_cursor, eof=next_cursor is None)
        if next_cursor is None:
            # #9124 16a: the last page states the whole list size accumulated
            # from the cursor; earlier pages do not.
            result["total"] = total
    return result


async def _output_reference(request, *, identity, subject_id, dispatch, private, run):
    uid = identity["user_id"]
    run_id = dispatch.get("run_id")
    if (not isinstance(run_id, str) or run.get("run_id") != run_id
            or dispatch.get("state") not in {"done", "failed"}):
        return None
    marker = _PIN_UNANSWERED.set(False)
    try:
        output = await _read_original(request, uid=uid, dispatch=dispatch, run_row=run)
        pin_unanswered = _PIN_UNANSWERED.get()
    finally:
        _PIN_UNANSWERED.reset(marker)
    if output is None and pin_unanswered:
        return {"pending": True}
    if output is None:
        return None
    store = getattr(request.app.state, "history_store", None)
    writer = getattr(store, "store_pc_output", None)
    if not callable(writer):
        return None
    started = time.monotonic()
    try:
        ref = await writer(
            user_id=uid, subject_id=subject_id, run_id=run_id,
            device_id=private["device_id"], dispatch_id=dispatch["dispatch_id"],
            source="mcp_shell", content=output,
        )
    except Exception as exc:
        if _queue_unanswered(exc):
            # #9588: begin/append got no answer. The queue keeps what it took at its
            # durable offset and the original stays pinned, so the next read resumes.
            _log_store_failure(PC_OUTPUT_STAGING, exc, started)
            return {"pending": True}
        _log_store_failure("pc_output_unavailable", exc, started)
        return None
    if isinstance(ref, dict) and ref.get("pending") is True:
        return {"pending": True}
    if (not isinstance(ref, dict) or not _OUTPUT_HANDLE.fullmatch(str(ref.get("handle", "")))
            or type(ref.get("size")) is not int or ref["size"] < 0):
        return None
    return {"handle": ref["handle"], "size": ref["size"], "truncated": ref.get("truncated") is True}


def _verified_empty_terminal(dispatch: Mapping) -> bool:
    return (
        dispatch.get("state") in {"done", "failed"}
        and dispatch.get("termination") == "exited"
        and type(dispatch.get("exit_code")) is int
        and type(dispatch.get("result_bytes")) is int
        and dispatch["result_bytes"] == 0
        and dispatch.get("result_sha256") == hashlib.sha256(b"").hexdigest()
    )


def _terminal_empty_output(result: dict, dispatch: Mapping) -> dict:
    return {
        **result, "output_ref": None, "offset": 0, "next_offset": 0, "eof": True,
        "answer": "출력 없음(0바이트)",
        "audit": {
            "exit_code": dispatch["exit_code"],
            "output_bytes": 0,
            "output_truncated": False,
        },
    }


def _truncated_output_hint(ref: Mapping, next_offset: int) -> str:
    """#35 — 잘린 출력은 이어 읽어야 한다는 한 줄 안내.

    도구 결과의 ``answer``에만 더한다(모델이 읽는 문구). 출력 칸·사용자 화면
    문구·필드 모양은 그대로다. 잘리지 않았으면 빈 문자열이다.
    """
    if next_offset >= ref["size"] and ref.get("truncated") is not True:
        return ""
    hint = " 출력이 잘렸습니다 — output_ref의 handle(" + str(ref["handle"]) + ")에 보관했습니다."
    if next_offset >= ref["size"]:
        return hint + " 다른 범위가 필요하면 같은 job_id와 offset으로 pc_shell_read에서 이어 읽으세요."
    return (hint + " 같은 job_id와 next_offset(" + str(next_offset)
            + ")을 offset에 넣어 pc_shell_read로 이어 읽으세요.")


def _terminal_without_output(result: dict, code: str) -> dict:
    """A finished job keeps its status and exit code when only bytes are missing.

    "The command finished with exit 1 but its stored output cannot be read" is
    not the same fact as "the PC connection is unavailable". The store path
    (#6830/#6833) keeps small bodies for exited/no_reply, so a missing copy is
    an output-store problem, reported with its own code. The job itself is
    still readable by the same id (#29), so the answer says how.
    """
    return {**result, "output": "", "output_ref": None, "code": code,
            "exit_code": result.get("exit_code"), "termination": result.get("termination"),
            "job_id": result.get("job_id"),
            "next": ("같은 job_id로 pc_shell_read를 다시 부르면 종료 코드와 상태는 그대로 읽을 수 있습니다. "
                     "출력 본문은 보관되지 않았을 수 있습니다."),
            "answer": "PC 작업이 끝났지만 출력을 읽지 못했습니다."}


def _stored_read_failed(result: dict, ref: Mapping) -> dict:
    """#9588: the stored copy exists (ref names it); only this read of it failed."""
    return {**_terminal_without_output(result, "pc_output_read_failed"),
            "output_ref": ref, "retryable": True,
            "next": ("출력은 보관되어 있습니다. 같은 job_id와 offset으로 pc_shell_read를 "
                     "다시 부르면 이어서 읽습니다.")}


def _output_page_fields(page, *, offset: int, length: int, size: int) -> dict | None:
    if not isinstance(page, dict) or not isinstance(page.get("content"), str):
        return None
    start = page.get("offset")
    count = page.get("bytes_returned")
    end = page.get("next_offset")
    committed = page.get("committed_bytes")
    if any(type(value) is not int for value in (start, count, end, committed)):
        return None
    expected_start = min(offset, size)
    if (committed != size or not expected_start <= start <= min(expected_start + 3, size)
            or not 0 <= count <= max(4, length) or end != start + count or end > size
            or bool(page["content"]) != bool(count)
            or page.get("eof") is not (end == size) or (not count and end < size)):
        return None
    return {"output": page["content"], "offset": start, "bytes_returned": count,
            "next_offset": end, "committed_bytes": committed, "eof": page["eof"]}


async def _settle_job_run(request, *, uid, run_id, state) -> None:
    """The job has ended, so the run it belongs to has ended.

    A result that reaches this server closes its run where it arrives. A job
    that ends with no result — the PC never answered, the owner stopped it, the
    turn moved on — is closed in the queue, which does not hold the run row.
    Reading the job is where this server learns of that end, so the run is
    closed here. Only a run the connector staged is touched, and a run already
    closed keeps what it has.
    """
    seal = getattr(getattr(request.app.state, "history_store", None), "seal_connector_run", None)
    if not callable(seal) or not isinstance(run_id, str) or not run_id:
        return
    status = state if state in ("completed", "cancelled") else "failed"
    try:
        await seal(user_id=uid, run_id=run_id, summary=status, status=status)
    except Exception as exc:
        log_swallowed_failure(
            _LOGGER, event="mcp_gateway_shell", stage="settle_job_run", exc=exc)
        return


# #9588: a job nobody has claimed after this long is not "about to run" any
# more. The claim normally lands within a second of intake; past the bound
# the read names the delay instead of letting the caller wait on a running
# assumption. Status stays "queued"; the code carries the distinction.
PC_JOB_WAIT_DELAYED_SECONDS = 15  # tier-limit-keep: 3 receiving-side read window; an unclaimed job past this bound is labelled delayed instead of running


def _dispatch_age_seconds(dispatch, *, now=None) -> int | None:
    """Age of a dispatch row from its own created_at; None when it cannot say."""
    from datetime import datetime, timezone

    raw = dispatch.get("created_at")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        created = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    return max(0, int((current - created).total_seconds()))


PAGE_RUNNING_ANSWER = ("PC 작업이 실행 중입니다. 아직 PC에서 새 출력이 도착하지 않았습니다. "
                         "같은 offset으로 pc_shell_read를 다시 부르면 이어서 읽습니다.")
PAGE_READ_ANSWER = ("PC 작업이 실행 중입니다. 출력의 이 범위를 읽었습니다. "
                    "다음 범위는 next_offset을 offset에 넣어 pc_shell_read로 읽으세요.")
PAGE_UNAVAILABLE_ANSWER = "PC 작업 출력 조각을 확인하지 못했습니다. 같은 job_id로 다시 읽으세요."


def _running_page_result(result, state, page):
    """The answer for one page read of a running detached job (#9124 item 11 part 2)."""
    if "refused" in page:
        return {**result, "status": "unavailable", "code": page["refused"],
                "answer": PAGE_UNAVAILABLE_ANSWER, "_paged": True}
    if page.get("running"):
        return {**result, "status": state, "answer": PAGE_RUNNING_ANSWER, "_paged": True,
                "_running_paged": True}
    return {**result, **page, "status": state, "answer": PAGE_READ_ANSWER, "_paged": True}


async def _job_snapshot(request, *, identity, subject_id, job_id, offset, length,
                        require_receipt=True, paged=False, stored_only=False):
    try:
        private = await _authorize_job(request, identity=identity, job_id=job_id,
                                       require_receipt=require_receipt, allow_read=require_receipt,
                                       strict=True)
        lookup_failed = False
    except _JobLookupUnavailable:
        # #9588: a store that did not answer is "could not check", never "no such job".
        private, lookup_failed = {}, True
    if private is None:
        # 남의 작업과 없는 작업은 구분해 알리지 않는다. 상태 모양만 항상 갖추고
        # 거부 문구는 기존 계약 그대로 둔다.
        return {"status": "denied", "code": "pc_job_not_found", "job_id": job_id,
                "output_ref": None, "offset": offset,
                "bytes_returned": 0, "next_offset": offset, "committed_bytes": 0,  # tier-limit-keep: 3 fixed empty read schema, not a usage limit
                "eof": True, "retryable": False,
                "answer": "이 작업을 확인할 수 없습니다."}
    dispatch = None if lookup_failed else await _dispatch_row(
        request, uid=identity["user_id"], dispatch_id=job_id)
    if not isinstance(dispatch, dict) or dispatch.get("run_id") != private.get("run_id"):
        return {"status": "unavailable", "code": "pc_job_status_unavailable", "job_id": job_id,
                "output": "", "output_ref": None, "offset": offset,
                "bytes_returned": 0, "next_offset": offset, "committed_bytes": 0,  # tier-limit-keep: 3 fixed empty read schema, not a usage limit
                "eof": False, "retryable": True,
                "answer": "PC 작업 상태를 확인하지 못했습니다. 잠시 뒤 같은 job_id로 다시 읽어주세요."}
    if stored_only and not (
            private.get("kind") == "command"
            and isinstance(private.get("job_operation"), dict)
            and private["job_operation"].get("op") == "shell"
            and private.get("_mcp_start_tool") in (None, PC_SHELL_TOOL_NAME, PC_SHELL_START_TOOL_NAME)):
        return {"status": "denied", "code": "pc_shell_wait_not_supported",
                "answer": "wait_seconds는 일반 명령에만 사용할 수 있습니다."}
    # #9422: ownership and dispatch correlation were checked above. Only
    # an already claimed pre-epoch job may be marked result-unconfirmed.
    from .pc_queue_failover_uncertain import result_for_prior_claim, CODE as UNKNOWN_CODE
    if dispatch.get("termination") == "unconfirmed":
        from .pc_queue_failover_uncertain import TEXT, MUTATION
        operation = private.get("job_operation")
        op = operation.get("op") if isinstance(operation, dict) else None
        mutating = (op in {"shell", "write", "edit", "delete", "move", "rename", "desktop"}
                    or dispatch.get("kind") in {"command", "desktop"}
                    and dispatch.get("read_only") not in (True, 1))
        return {"status": "failed", "job_id": job_id, "code": UNKNOWN_CODE,
                "termination": "unconfirmed", "exit_code": None,
                "retryable": False, "automatic_retry": False,
                "answer": TEXT + (MUTATION if mutating else ""),
                "output": "", "output_ref": None, "eof": True, "_job_receipt": job_id}
    uncertain = result_for_prior_claim(dispatch, private)
    if uncertain is not None:
        history = getattr(request.app.state, "history_store", None)
        finish = getattr(history, "fail_unconfirmed_pending_dispatch", None)
        persisted = False
        if callable(finish):
            try:
                persisted = await finish(dispatch_id=job_id) is True
            except Exception:
                persisted = False
        if persisted:
            await _settle_job_run(request, uid=identity["user_id"],
                                  run_id=dispatch["run_id"], state="failed")
        # A failed DB write is NOT misrepresented as a durable terminal state.
        return {**uncertain, "status": "failed" if persisted else "unavailable",
                "persisted": persisted, "job_id": job_id, "_job_receipt": job_id}
    from .mcp_browser_job import read_browser_job
    browser = await read_browser_job(request, identity=identity, private=private, dispatch=dispatch)
    if browser is not None:
        return browser
    state = _status(dispatch)
    result = {"status": state, "job_id": job_id, "answer": "PC 작업이 실행 중입니다." if state in {"queued", "running"} else "PC 작업이 끝났습니다.",
              "termination": dispatch.get("termination"), "exit_code": dispatch.get("exit_code"),
              "output": "", "offset": offset, "bytes_returned": 0, "next_offset": offset,
              "committed_bytes": 0, "eof": False, "_job_receipt": job_id}
    if state not in {"queued", "running", "finishing"}:
        # #9588: a finishing job has not ended; its run closes when the result lands.
        await _settle_job_run(request, uid=identity["user_id"], run_id=dispatch["run_id"], state=state)
    if state == "skipped":
        return {**result, "code": SKIPPED_TURN_ENDED, "answer": SKIPPED_TURN_ENDED_ANSWER}
    if state == "finishing":
        return {
            **result,
            "code": PC_OUTPUT_STAGING,
            "output_ref": None,
            "retryable": True,
            "next": "출력을 큐에 마무리하는 중입니다. 같은 job_id로 pc_shell_read를 다시 부르면 이어서 읽습니다.",
            "answer": "PC 작업은 끝났지만 출력 마무리가 끝나지 않았습니다. 잠시 뒤 같은 job_id로 다시 읽어주세요.",
        }
    if state in {"queued", "running"}:
        if dispatch.get("state") == "received" and private.get("kind") == "command":
            # #9588: the result is claimed (bytes pinned) but delivery has not
            # finished, so this is the finishing window, not a running job.
            return {
                **result,
                "status": "finishing",
                "code": PC_OUTPUT_STAGING,
                "output_ref": None,
                "retryable": True,
                "next": "출력을 큐에 마무리하는 중입니다. 같은 job_id로 pc_shell_read를 다시 부르면 이어서 읽습니다.",
                "answer": "PC 작업은 끝났지만 출력 마무리가 끝나지 않았습니다. 잠시 뒤 같은 job_id로 다시 읽어주세요.",
            }
        running_fields = {"retryable": True,
                          "next_check_after_seconds": PC_SHELL_READ_RETRY_SECONDS}
        elapsed = _dispatch_age_seconds(dispatch)
        if isinstance(elapsed, int):
            running_fields["elapsed_seconds"] = elapsed
        if stored_only and is_detached_shell_operation(private.get("job_operation")):
            page = await read_reported_shell_page(
                getattr(request.app.state, "history_store", None), user_id=identity["user_id"],
                job_id=job_id, offset=offset, length=min(length, PAGE_MAX_BYTES))
            if page is not None:
                return {**result, **page, **running_fields,
                        "answer": PAGE_READ_ANSWER if page["bytes_returned"]
                        else PAGE_RUNNING_ANSWER}
        if paged and is_detached_shell_operation(private.get("job_operation")):
            page = await read_running_job_page(
                getattr(request.app.state, "history_store", None), user_id=identity["user_id"],
                job_id=job_id, offset=offset, length=min(length, PAGE_MAX_BYTES),
                wait_seconds=PC_SHELL_READ_LONG_POLL_SECONDS)
            if page is not None:
                paged_result = {**_running_page_result(result, state, page), **running_fields}
                if paged_result.pop("_running_paged", False):
                    live = await liveness_fields(
                        request, dispatch=dispatch,
                        device_id=private.get("device_id") or identity["device_id"])
                    if live:
                        paged_result.update(live)
                return paged_result
        fields = await pc_line_fields(
            getattr(request.app.state, "history_store", None), user_id=identity["user_id"],
            device_id=identity["device_id"], dispatch_id=job_id, status=state)
        # #9124 item 7: a claimed job that says nothing names why it is silent —
        # quiet work, a stale relay, or a PC whose beat has gone. An unclaimed
        # job keeps the waiting-delayed reading below and gets no verdict.
        if state == "running" and dispatch.get("claimed") is True:
            live = await liveness_fields(
                request, dispatch=dispatch, device_id=private.get("device_id") or identity["device_id"])
            if live:
                return {**result, **fields, **running_fields, **live}
        if state == "queued":
            waited = fields.get("queued_seconds")
            if not isinstance(waited, int):
                waited = _dispatch_age_seconds(dispatch)
            if isinstance(waited, int) and waited > PC_JOB_WAIT_DELAYED_SECONDS:
                answer = f"PC 작업이 아직 시작되지 않았습니다. {waited}초째 대기 중입니다."
                ahead = fields.get("queue_position")
                if isinstance(ahead, int):
                    answer += f" 앞에 {ahead}건이 있습니다." if ahead else " 다음 차례입니다."
                answer += (" 실행 주체가 아직 작업을 가져가지 않았습니다. "
                           "잠시 뒤 같은 job_id로 다시 읽어주세요.")
                return {**result, **fields, **running_fields, "code": "pc_job_waiting_delayed",
                        "retryable": True, "wait_seconds": waited, "answer": answer}
        return {**result, **fields, **running_fields, "answer": wait_answer(state, fields)}
    from .mcp_file_mutation_result import read_mcp_file_mutation_result
    mutation = await read_mcp_file_mutation_result(
        request, uid=identity["user_id"], dispatch=dispatch, private=private,
    )
    if mutation is not None:
        return {**result, **mutation}
    from .mcp_gateway_execution import _resume_pc_files, resume_tool_identity
    read_tool = resume_tool_identity(private.get("tool_request_ref"))
    operation = private.get("job_operation")
    chunk = ((read_tool is not None and read_tool[1] == "claw.pc.read_file_chunk")
             or (isinstance(operation, dict) and operation.get("op") == "read_chunk")
             or (private.get("_mcp_start_tool") == "pc_read" and private.get("kind") == "command"))
    if not chunk and (private.get("kind") == "read" or read_tool is not None):
        # Ops issue 102: a finished large read pages through its stored copy.
        from .mcp_pc_read_output import stored_read_page
        page = await stored_read_page(request, identity=identity, subject_id=subject_id, private=private,
                                      dispatch=dispatch, result=result, offset=offset, length=length)
        if page is not None:
            return page
        from .chat_pc_drive import _tool_arguments_for_plan, chat_pc_plan_for_tool
        scope, tool_id = read_tool or ("files", "claw.pc.read_file")
        page = await _resume_pc_files(
            request, uid=identity["user_id"], subject_id=subject_id, device_id=private["device_id"],
            token_id=identity["token_id"], tool_name=private.get("_mcp_start_tool", "pc_read"), scope=scope,
            tool_id=tool_id, job_id=job_id, plan_builder=chat_pc_plan_for_tool,
            plan_arguments=_tool_arguments_for_plan,
        )
        return {**page, "job_id": job_id}
    from .mcp_gateway_store import PC_ENGINE_JOB_TOOLS
    if not chunk and private.get("_mcp_start_tool") in PC_ENGINE_JOB_TOOLS:
        return {**result, "status": "unavailable", "code": "pc_job_operation_unavailable",
                "answer": "원래 PC 작업 종류를 확인하지 못했습니다."}
    if not chunk and _verified_empty_terminal(dispatch):
        return _terminal_empty_output(result, dispatch)
    history = getattr(request.app.state, "history_store", None)
    run_reader = getattr(history, "get_claw_run", None)
    if not callable(run_reader):
        return {"status": "unavailable", "answer": "PC 작업 상태를 확인하지 못했습니다."}
    try:
        run = await run_reader(identity["user_id"], dispatch["run_id"])
    except Exception:
        run = None
    if not isinstance(run, dict):
        return _terminal_without_output(result, "pc_output_unavailable")
    if chunk:
        from .mcp_pc_read_chunk_result import read_chunk_job_result
        page = await read_chunk_job_result(request, identity=identity, private=private, dispatch=dispatch, run=run)
        return {**result, **page}
    ref = await _output_reference(request, identity=identity, subject_id=subject_id,
                                  dispatch=dispatch, private=private, run=run)
    if isinstance(ref, dict) and ref.get("pending") is True:
        return {
            **result,
            "status": "finishing",
            "code": PC_OUTPUT_STAGING,
            "job_id": job_id,
            "output": "",
            "output_ref": None,
            "retryable": True,
            "next": "출력을 큐에 마무리하는 중입니다. 같은 job_id로 pc_shell_read를 다시 부르면 이어서 읽습니다.",
            "answer": "PC 작업은 끝났지만 출력 마무리가 끝나지 않았습니다. 잠시 뒤 같은 job_id로 다시 읽어주세요.",
        }
    if ref is None:
        if dispatch.get("termination") == "cancelled":
            return {**result, "output_ref": None}
        return _terminal_without_output(result, "pc_output_unavailable")
    return await _stored_output_page(request, identity=identity, subject_id=subject_id, dispatch=dispatch,
                                     private=private, result=result, ref=ref, offset=offset, length=length)


def _stored_page_outcome(result, ref, dispatch, output, start, end, committed, eof):
    """The answer for the stored-output bytes [start, end), built the same way whether measured or sent."""
    exit_code = dispatch.get("exit_code")
    return {
        **result, "output": output, "offset": start, "bytes_returned": end - start,
        "next_offset": end, "committed_bytes": committed, "eof": eof, "output_ref": ref,
        "answer": "PC 작업 출력을 읽었습니다." + _truncated_output_hint(ref, end),
        "audit": {
            "exit_code": (exit_code if isinstance(exit_code, int) and not isinstance(exit_code, bool)
                          else None),
            "output_bytes": ref["size"],
            "output_truncated": ref["truncated"],
        },
    }


def _reply_bytes(outcome) -> int:
    """Bytes of the MCP reply that carries this outcome (the transport imports this module)."""
    from .mcp_gateway_transport import reply_body_bytes
    return reply_body_bytes(outcome)


async def _stored_output_page(request, *, identity, subject_id, dispatch, private, result, ref, offset, length):
    """One byte range of a stored output: a command's, or a large read's (ops issue 102).

    The queue answers one transfer window per call, so a range longer than one window is
    joined from successive calls. Each call resumes at the previous next_offset, so the
    pieces meet on character boundaries. The join ends at the requested length, at the end
    of the output, when the time budget is spent, or when the reply is full: one reply is
    one MCP message, and its size is measured with the JSON escaping it really carries
    (#9365 removed the 64 KiB cap on one reply, so the whole range came back as one reply;
    a message past the receiving side's size closes the connection). An answer that stops short carries next_offset, where the next
    read goes on.
    """
    reader = getattr(getattr(request.app.state, "history_store", None), "read_pc_output", None)
    if not callable(reader):
        return _terminal_without_output(result, "pc_output_read_failed")
    bounded_offset = min(offset, ref["size"])
    stop_at = _NOW() + PC_SHELL_READ_LONG_POLL_SECONDS
    budget = PC_SHELL_READ_REPLY_MAX_BYTES - _REPLY_ENVELOPE_RESERVE_BYTES
    parts, start, cursor, wanted = [], bounded_offset, bounded_offset, length
    committed, eof = ref["size"], False
    size = _reply_bytes(_stored_page_outcome(result, ref, dispatch, "", cursor, cursor, committed, eof))
    ratio = _MIN_REPLY_EXPANSION
    accepted = None
    while True:
        asked = int(max(budget - size, 0) / ratio)
        if asked > PC_OUTPUT_PART_BYTES:
            asked = PC_OUTPUT_PART_BYTES
        if asked > wanted:
            asked = wanted
        if not parts:
            if wanted > 0:
                asked = max(asked, 1)  # the first piece always goes ahead
        elif asked < 1:
            break
        piece = candidate = candidate_size = None
        while True:
            try:
                page = await reader(user_id=identity["user_id"], subject_id=subject_id,
                                    run_id=dispatch["run_id"], device_id=private["device_id"],
                                    handle=ref["handle"], offset=cursor, length=asked)
            except Exception:
                return _stored_read_failed(result, ref)
            fields = _output_page_fields(page, offset=cursor, length=asked, size=ref["size"])
            if fields is None:
                return _stored_read_failed(result, ref)
            if parts and fields["bytes_returned"] > asked:
                # The store finishes a character that the window cuts; past the requested
                # length that character waits for the next read, which starts at cursor.
                break
            piece_start = start if parts else fields["offset"]
            candidate = _stored_page_outcome(
                result, ref, dispatch, "".join(parts) + fields["output"], piece_start,
                fields["next_offset"], fields["committed_bytes"], fields["eof"])
            candidate_size = _reply_bytes(candidate)
            if candidate_size <= budget:
                piece = fields
                break
            if asked <= 1:
                break  # not even one more character fits this reply; the next reply starts here
            asked = max(1, asked // 2)
        if piece is None:
            break
        if not parts:
            start = piece["offset"]
        parts.append(piece["output"])
        if piece["bytes_returned"]:
            ratio = max(ratio, (candidate_size - size) / piece["bytes_returned"])
        size, accepted = candidate_size, candidate
        cursor = piece["next_offset"]
        committed, eof = piece["committed_bytes"], piece["eof"]
        wanted -= piece["bytes_returned"]
        # Only a window the store filled leaves more to read; a shorter page ends the answer.
        filled = min(asked, PC_OUTPUT_PART_BYTES) - piece["bytes_returned"] < _UTF8_MAX_BYTES
        if eof or wanted <= 0 or not piece["bytes_returned"] or not filled or _NOW() >= stop_at:
            break
    if accepted is None:
        return _terminal_without_output(result, "pc_output_read_failed")
    return accepted


def _dispatch_refusal_code(payload) -> str | None:
    """The intent route's fixed refusal code, if the payload names one."""
    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    if isinstance(error, dict):
        code = error.get("code")
        if isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_]{2,63}", code):
            return code
    return None


async def execute_pc_shell_start(request, *, uid, workspace_id, device_id, run_id,
                                 session, conversation_id, arguments, detach_console=True):
    from .oracle_mesh_shell_input import requires_reference

    user_mode = arguments.get("mode") == "user"
    reference = requires_reference(arguments)
    if reference:
        command = json.dumps(
            {"shell": arguments.get("shell", PC_SHELL_DEFAULT_NAME),
             "command": arguments["command"], "cwd": arguments.get("cwd")},
            ensure_ascii=False, separators=(",", ":"),
        )
    else:
        command = (build_pc_shell_user_material(arguments) if user_mode
                   else build_pc_shell_command(arguments, capture_progress=detach_console))
    keyed = "retry_key" in arguments
    response = await _dispatch_command(
        request, command=command, run_id=run_id, device_id=device_id,
        trusted_owner=(session, uid, workspace_id), user_mode=user_mode,
        detach_console=detach_console,
        **({"shell_input": True} if reference else {}),
        **({"shell_retry_fingerprint": _shell_retry_fingerprint(device_id, arguments)} if keyed else {}),
    )
    payload = _response_payload(response)
    dispatch = payload.get("dispatch") if isinstance(payload, dict) else None
    job_id = dispatch.get("dispatch_id") if isinstance(dispatch, dict) else None
    if (getattr(response, "status_code", 0) != 200 or not isinstance(dispatch, dict)
            or not _valid_job_id(job_id) or dispatch.get("run_id") != run_id
            or dispatch.get("device_id") != device_id):
        code = _dispatch_refusal_code(payload)
        if code == "pc_shell_retry_conflict":
            return {
                "status": "denied", "code": code, "deny_reason": code,
                "answer": "이미 다른 명령에 사용한 재시도 키입니다. 새 명령에는 새 키를 사용하세요.",
            }
        # A keyed admission can be recovered after an uncertain reply; do not
        # stop an already-staged job or create a replacement for that key.
        answer = "PC 작업 접수를 확인하지 못했습니다. 같은 retry_key로 다시 요청해 작업 ID를 확인하세요."
        if not keyed:
            await _cancel_run(request, uid=uid, run_id=run_id)
            answer = "PC 작업을 시작하지 못했습니다."
        return {"status": "unavailable", "answer": answer, "deny_reason": code or "pc_shell_start_refused"}
    return {
        "status": "queued", "job_id": job_id, "_job_receipt": job_id,
        "answer": "PC 작업을 접수했습니다. pc_shell_read에 작업 ID를 넣어 진행 상태와 출력을 확인하세요.",
    }


def _pc_shell_detaches_console(mode) -> bool:
    """One-shot shells give the console back between execution and status exchanges."""
    return mode in (None, "user", "system")


async def execute_pc_shell(request, *, uid, subject_id, workspace_id, device_id,
                           run_id, session, conversation_id, arguments, token_id):
    deadline = _NOW() + PC_SHELL_INLINE_READ_SECONDS
    http_deadline = getattr(getattr(request, "state", None), "mcp_response_deadline", None)
    if http_deadline is not None:
        deadline = min(deadline, http_deadline)
    started = await execute_pc_shell_start(
        request, uid=uid, workspace_id=workspace_id, device_id=device_id,
        run_id=run_id, session=session, conversation_id=conversation_id,
        detach_console=_pc_shell_detaches_console(arguments.get("mode")),
        arguments={key: arguments[key] for key in ("command", "cwd", "shell", "mode", "retry_key")
                   if key in arguments},
    )
    if started.get("status") != "queued":
        return started
    if (remaining := deadline - _NOW()) > 0:
        snapshot_started = time.monotonic()
        try:
            async with asyncio.timeout(remaining):
                snapshot = await _job_snapshot(
                    request, identity={"user_id": uid, "device_id": device_id, "token_id": token_id},
                    subject_id=subject_id, job_id=started["job_id"], offset=0,
                    length=PC_SHELL_READ_DEFAULT_BYTES, require_receipt=False,
                )
            if snapshot.get("status") in {"completed", "failed", "cancelled"}:
                return snapshot
            if snapshot.get("status") in {"queued", "running"}:
                waiting = {key: snapshot[key] for key in (
                    "status", "queue_position", "queued_seconds", "ahead") if key in snapshot}
                answer = (snapshot["answer"] + " 진행 상태와 출력은 pc_shell_read에 작업 ID를 넣어 확인하세요."
                          if isinstance(snapshot.get("answer"), str) else started["answer"])
                return {**started, **waiting, "answer": answer, "output": "", "next_offset": 0}
        except TimeoutError:
            pass
        except Exception as exc:
            _log_store_failure("pc_shell_inline_read_failed", exc, snapshot_started)
    return {**started, "output": "", "next_offset": 0}


def _pc_shell_read_needs_wait(result, *, offset, stored_only=False):
    """Only a pending job without new output should wait for an update.

    ``finishing`` is an explicit state rather than ``running`` under the hood:
    a later poll of the same job either finds the stored output or still says
    it is finishing, and never returns an empty object.
    """
    if result.get("status") == "finishing":
        return (not result.get("output") and not result.get("bytes_returned")
                and (stored_only or (result.get("committed_bytes") or 0) <= offset))
    return (result.get("status") in {"queued", "running"}
            and result.get("code") != PC_OUTPUT_STAGING
            and not result.get("output")
            and not result.get("bytes_returned")
            and (stored_only or (result.get("committed_bytes") or 0) <= offset))


async def execute_pc_shell_read(request, *, identity, subject_id, arguments):
    offset = arguments.get("offset", 0)
    stored_only = "wait_seconds" in arguments
    params = dict(identity=identity, subject_id=subject_id,
                  job_id=arguments["job_id"], offset=offset,
                  length=arguments.get("length", PC_SHELL_READ_DEFAULT_BYTES), paged=not stored_only)
    if stored_only:
        params["stored_only"] = True
    # Budget begins before the first status read, not after a slow DB lookup.
    deadline = _NOW() + min(arguments.get("wait_seconds", PC_SHELL_READ_LONG_POLL_SECONDS),
                            PC_SHELL_READ_LONG_POLL_SECONDS)
    latest = await _job_snapshot(request, **params)
    if latest.pop("_paged", False):
        return latest
    if not _pc_shell_read_needs_wait(latest, offset=offset, stored_only=stored_only):
        return latest
    http_deadline = getattr(getattr(request, "state", None), "mcp_response_deadline", None)
    if isinstance(http_deadline, (int, float)) and not isinstance(http_deadline, bool):
        deadline = min(deadline, http_deadline - 1.0)  # tier-limit-keep: 3 reserve transport margin
    # #261202: a server that was told to stop answers now with what is known. The job keeps
    # running on its PC and the caller's next read continues from the same offset.
    while not server_stopping() and (remaining := deadline - _NOW()) > 0:
        await asyncio.sleep(min(PC_SHELL_READ_PROBE_SECONDS, remaining))
        if server_stopping() or (remaining := deadline - _NOW()) <= 0:
            break
        try:
            async with asyncio.timeout(remaining):
                latest = await _job_snapshot(request, **params)
        except TimeoutError:
            break
        if not _pc_shell_read_needs_wait(latest, offset=offset, stored_only=stored_only):
            return latest
    return latest


_STOP_CONFIRM_HINT = (
    "pc_shell_read(job_id)에서 termination=cancelled가 보이면 실제로 멈춘 것입니다. "
    "보이지 않으면 같은 job_id로 다시 멈추세요."
)


async def execute_pc_shell_stop(request, *, identity, job_id):
    private = await _authorize_job(request, identity=identity, job_id=job_id)
    if private is None:
        return {"status": "denied", "answer": "이 작업을 중지할 수 없습니다."}
    dispatch = await _dispatch_row(request, uid=identity["user_id"], dispatch_id=job_id)
    if not isinstance(dispatch, dict) or dispatch.get("run_id") != private.get("run_id"):
        return {"status": "denied", "answer": "이 작업을 중지할 수 없습니다."}
    if dispatch.get("state") != "pending":
        return {"status": "completed", "answer": "이미 끝난 작업입니다.", "job_id": job_id,
                "step": "already_finished", "stop_confirmed": False,
                "next": _STOP_CONFIRM_HINT, "_job_receipt": job_id}
    history = getattr(request.app.state, "history_store", None)
    cancel = getattr(history, "cancel_oracle_mesh_dispatches_for_run", None)
    if not callable(cancel):
        return {"status": "unavailable", "answer": "작업 중지 요청을 전달하지 못했습니다."}
    try:
        count = await cancel(user_id=identity["user_id"], run_id=private["run_id"])
    except Exception:
        count = 0
    if count and dispatch.get("claimed") is not True:
        # Still waiting in the line: the stop took it out of the queue, so no PC ever ran it.
        removed = await _dispatch_row(request, uid=identity["user_id"], dispatch_id=job_id)
        if (isinstance(removed, dict) and removed.get("state") != "pending"
                and removed.get("termination") == "cancelled"):
            # Nothing will ever report on work that never left the line.
            await _settle_job_run(request, uid=identity["user_id"], run_id=private["run_id"],
                                  state="cancelled")
            return {"status": "stopping", "stop_confirmed": True, "step": "removed_from_line",
                    "answer": "대기 중이던 작업을 줄에서 뺐습니다. PC에서는 실행되지 않았습니다.",
                    "job_id": job_id, "_job_receipt": job_id}
    if count:
        return {"status": "stopping", "stop_confirmed": False, "step": "requested",
                "answer": "PC 작업 중지 요청을 전달했습니다. PC에서 중지가 확인되기 전까지는 계속 실행 중일 수 있습니다.",
                "next": _STOP_CONFIRM_HINT,
                "job_id": job_id, "_job_receipt": job_id}
    latest = await _dispatch_row(request, uid=identity["user_id"], dispatch_id=job_id)
    if isinstance(latest, dict) and latest.get("state") != "pending":
        return {"status": "completed", "answer": "작업이 중지 요청보다 먼저 끝났습니다.",
                "job_id": job_id, "_job_receipt": job_id}
    return {"status": "unavailable", "answer": "작업 중지 요청을 확인하지 못했습니다.",
            "step": "not_confirmed", "stop_confirmed": False,
            "next": _STOP_CONFIRM_HINT, "job_id": job_id}


async def _cancel_run(request, *, uid, run_id):
    store = getattr(request.app.state, "history_store", None)
    cancel = getattr(store, "cancel_oracle_mesh_dispatches_for_run", None)
    if not callable(cancel):
        return 0
    try:
        return await cancel(user_id=uid, run_id=run_id)
    except Exception as exc:
        # #10034: still "nothing was stopped". The failed stop is logged, because the
        # caller has already told the owner this work did not start.
        log_swallowed_failure(_LOGGER, event="mcp_gateway_shell", stage="cancel_run", exc=exc)
        return 0

