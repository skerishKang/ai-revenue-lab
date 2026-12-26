"""Interpret the user helper's final frame after the tagged transport accepts it."""
from __future__ import annotations

import json
import base64
from dataclasses import replace
from typing import Any

from padiem_ai_core.pc_result_text import combine_process_streams, helper_ending
from padiem_ai_core.pc_session_result import read_session_answer, scoped_status as scoped_status_outcome  # noqa: F401
from padiem_ai_core.pc_session_result import session_refused as refused_session

from .local_agent_mesh_user_heartbeat import strip_helper_reply_progress
from .local_agent_user_helper_guards import USER_SESSION_UNAVAILABLE


def _helper_stream_bytes(encoded) -> bytes:
    if not isinstance(encoded, str):
        return b""
    try:
        return base64.b64decode(encoded, validate=True)
    except ValueError:
        return b""


def parse_user_helper_outcome(raw: bytes, *, cwd: str | None = None) -> OracleMeshExecutionOutcome:
    from .local_agent_oracle_mesh_executor import OracleMeshExecutionOutcome
    import json as _json
    if isinstance(raw, (bytes, bytearray)):
        raw = strip_helper_reply_progress(raw)
    text = raw.decode("utf-8", errors="replace").strip() if isinstance(raw, (bytes, bytearray)) else str(raw).strip()
    if not text:
        return OracleMeshExecutionOutcome(termination="no_reply", exit_code=None, body=b"")
    try:
        obj = _json.loads(text)
    except Exception:
        # pipe-unavailable marker emitted by PS client
        if text.startswith(USER_SESSION_UNAVAILABLE):
            return OracleMeshExecutionOutcome(termination="exited", exit_code=1,
                body=_json.dumps({"ok": False, "error_code": USER_SESSION_UNAVAILABLE, "detail": "helper pipe is not available"}, ensure_ascii=True).encode("utf-8"))
        return OracleMeshExecutionOutcome(termination="exited", exit_code=1, body=raw if isinstance(raw,(bytes,bytearray)) else text.encode("utf-8","replace"))
    if not isinstance(obj, dict):
        return OracleMeshExecutionOutcome(termination="exited", exit_code=1, body=raw if isinstance(raw,(bytes,bytearray)) else text.encode("utf-8","replace"))
    status = obj.get("status")
    if status in ("cancelled", "ok"):
        raw_stdout = _helper_stream_bytes(obj.get("stdout_b64"))
        raw_stderr = _helper_stream_bytes(obj.get("stderr_b64"))
        body = combine_process_streams(raw_stdout, raw_stderr)
        code = obj.get("exit_code")
        termination, code = helper_ending(status, code if type(code) is int else None)
        return OracleMeshExecutionOutcome(termination=termination, exit_code=code, body=body,
                                          stream_stdout=raw_stdout, stream_stderr=raw_stderr)
    err = obj.get("error_code") if isinstance(obj.get("error_code"), str) else "user_helper_refused"
    detail = obj.get("detail") if isinstance(obj.get("detail"), str) else ""
    if not detail:
        detail = combine_process_streams(b"", _helper_stream_bytes(obj.get("stderr_b64"))).decode(
            "utf-8", errors="replace"
        )
    if err == "cwd_not_found":
        # #107-6: the helper names the missing working folder itself. Its
        # detail carries no path; the fixed text covers an empty detail.
        detail = detail or "작업 위치가 이 PC 에 없습니다"
    elif err == "user_helper_refused" and isinstance(cwd, str) and cwd.strip() and (
        detail.strip() == "the executable is not on this PC"
    ):
        # The current helper uses this reason for both missing executables and
        # Popen failures, so advise checking cwd without asserting the cause.
        detail += "\n작업 위치(cwd)가 PC 에 있는지도 확인하세요"
    return OracleMeshExecutionOutcome(termination="exited", exit_code=1,
        body=_json.dumps({"ok": False, "error_code": err, "detail": detail}, ensure_ascii=True).encode("utf-8"))


def _ps_quote_hint(command: Any, outcome: "OracleMeshExecutionOutcome") -> "OracleMeshExecutionOutcome":
    """Explain backslash-quote failures, including native argument splitting in PS 5.1."""
    if not isinstance(command, str) or '\\"' not in command:
        return outcome
    if getattr(outcome, "termination", None) != "exited":
        return outcome
    code = getattr(outcome, "exit_code", None)
    if not isinstance(code, int) or isinstance(code, bool) or code == 0:
        return outcome
    body = getattr(outcome, "body", b"") or b""
    text = body.decode("utf-8", errors="replace")
    # A refused helper frame is not PowerShell output. Keep its JSON intact
    # even when the refusal message happens to mention a parser error.
    if text.lstrip().startswith("{"):
        try:
            refusal = json.loads(text)
        except ValueError:
            refusal = None
        if isinstance(refusal, dict) and refusal.get("ok") is False and "error_code" in refusal:
            return outcome
    if not any(marker in text.casefold() for marker in (
        "parsererror", "terminator", "종결자", "arg(s), received", "commandnotfoundexception",
    )):
        return outcome
    hint = ('\n[힌트] PowerShell 5.1에서는 인자 안의 \\" 대신 `\\" 또는 작은따옴표를 쓰세요.').encode("utf-8")
    if body.endswith(hint):
        return outcome
    return replace(outcome, body=body + hint)


def _as_execution(told):
    from .local_agent_oracle_mesh_executor import OracleMeshExecutionOutcome
    return OracleMeshExecutionOutcome(
        termination=told.termination, exit_code=told.exit_code, body=told.body,
        stream_stdout=told.stream_stdout, stream_stderr=told.stream_stderr)


def session_refused(code: str) -> OracleMeshExecutionOutcome:
    return _as_execution(refused_session(code))


def parse_session_helper_outcome(raw: bytes, material: dict, scope: str | None, request_id: str):
    """A session's reply over the pipe, by the one check there is (``padiem_ai_core.pc_session_result``)."""
    return _as_execution(read_session_answer(strip_helper_reply_progress(raw), material, scope, request_id))
