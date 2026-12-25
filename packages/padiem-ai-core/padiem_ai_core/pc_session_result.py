"""An answer of an interactive session, checked before any of it is kept.

One check for whoever stores the result: the executor, over the pipe or from the queue's inbox, and the
Chat host. A session's answer comes from a program on the member's PC, so nothing of it is kept as it came.
The transport's own errors never carry the request or an echoed script, an answer that is not the one asked
for becomes a refusal, and a status keeps the one session its owner asked about.
"""
from __future__ import annotations

import base64
from dataclasses import replace
import json
import re
from typing import Any

from .pc_file_result import HelperOutcome

__all__ = ["helper_session_outcome", "read_session_answer", "scoped_status", "session_refused",
           "session_transport_failure"]

_DISPATCH = re.compile(r"dsp_[0-9a-f]{32}")


def session_transport_failure(material: dict, *, handed_over: bool = False) -> str:
    """The error code for a transport failure, split by whether it was sent.

    ``handed_over`` means the request reached the PC helper before the reply was
    lost, so the command may already have run: retrying a push could repeat it.
    Before hand-off nothing ran, and a retry is safe (#28).
    """
    if material.get("shell") == "session":
        try:
            # This is the completed frame, whose input now has text_b64.
            operation = json.loads(base64.b64decode(material.get("command", ""), validate=True))
            if isinstance(operation, dict) and operation.get("op") == "input":
                return "pc_session_input_uncertain"
        except (ValueError, TypeError):
            pass
    return "user_session_outcome_uncertain" if handed_over else "user_session_unavailable"


def session_refused(code: str) -> HelperOutcome:
    return HelperOutcome("command", "not_executed", 1,
                         json.dumps({"ok": False, "error_code": code}, separators=(",", ":")).encode("utf-8"))


def read_session_answer(raw: bytes, material: dict, scope: str | None, request_id: str) -> HelperOutcome:
    """The helper's one reply to a session operation, as what may be stored of it.

    A v1 reply is required before any text enters recovery storage or submission.
    """
    refused = session_refused(session_transport_failure(material))
    if raw.strip().startswith(b"user_session_unavailable:"):
        return session_refused("user_session_unavailable")
    try:
        frame = json.loads(raw)
        if not isinstance(frame, dict):
            return refused
        if frame.get("request_id") != request_id:
            return refused
        if frame.get("status") == "cancelled":
            return HelperOutcome("command", "cancelled", None, b"", b"", b"")
        if frame.get("status") != "ok":
            code = frame.get("error_code")
            return session_refused(code) if code in {
                "user_session_unavailable", "user_helper_refused", "user_helper_timeout"
            } else refused
        body = base64.b64decode(frame["stdout_b64"], validate=True)
        first, _, output = body.partition(b"\n")
        header = json.loads(first)
        operation = json.loads(base64.b64decode(material["command"], validate=True))
        if (not isinstance(header, dict) or type(header.get("v")) is not int or header["v"] != 1
                or type(header.get("ok")) is not bool or header.get("op") != operation["op"]):
            return refused
        if type(frame.get("exit_code")) is not int or frame["exit_code"] != (0 if header["ok"] else 1):
            return refused
        outcome = HelperOutcome("command", "exited", frame["exit_code"], body)
        if scope is not None:
            return scoped_status(outcome, scope)
        expected = operation.get("session") if operation["op"] != "start" else request_id[4:]
        sid = header.get("session")
        if (sid is not None and (not isinstance(sid, str) or not re.fullmatch(r"[0-9a-f]{32}", sid))
                or sid != expected and (header["ok"] or sid is not None)):
            return refused
        codes = {None, "pc_session_not_found", "pc_session_ended", "pc_session_expired",
                 "pc_session_limit", "pc_session_start_failed", "pc_session_bad_request",
                 "pc_session_input_timeout", "pc_session_key_unsupported"}
        if (header.get("code") not in codes or header.get("prompt_kind") not in (None, "secret")
                or header.get("waiting_hint") not in (None, "input")
                or header.get("input_state") not in (None, "unknown", "waiting_likely")):
            return refused
        if (any(key in header and type(header[key]) is not bool for key in ("alive", "ends_with_newline"))
                or header.get("ended") not in (None, "exited", "stopped", "expired")
                or header.get("exit_code") is not None and type(header["exit_code"]) is not int
                or "backend" in header and header["backend"] not in ("pipe", "conpty")
                or any(key in header and (type(header[key]) is not int or not 0 <= header[key] < 2**63)
                       for key in ("offset", "next_offset", "end_offset", "dropped_bytes", "idle_ms"))):
            return refused
        projected = {key: header[key] for key in (
            "v", "ok", "code", "op", "session", "alive", "ended", "exit_code", "offset",
            "next_offset", "end_offset", "dropped_bytes", "idle_ms", "ends_with_newline", "backend",
            "prompt_kind", "waiting_hint", "input_state") if key in header}
        return replace(outcome, body=json.dumps(projected, separators=(",", ":")).encode()
                       + b"\n" + output)
    except (ValueError, TypeError, KeyError, AttributeError):
        return refused


def scoped_status(outcome: Any, scope: str | None) -> Any:
    """Remove other sessions before a result can enter recovery files or the DB.

    Status v1 enumerates the whole helper. The authenticated server supplies an
    outer scope for the one job its caller owns; that scope never reaches the
    helper. Unknown fields and output lines are not part of a status projection.
    """
    if scope is None:
        return outcome
    try:
        header = json.loads(outcome.body.split(b"\n", 1)[0])
    except (ValueError, TypeError, AttributeError):
        return session_refused("pc_session_bad_request")
    if not isinstance(header, dict):
        return session_refused("pc_session_bad_request")
    if "v" not in header:
        code = header.get("error_code")
        if code in ("user_session_unavailable", "user_helper_refused", "user_helper_timeout"):
            return replace(outcome, body=json.dumps({"ok": False, "error_code": code}).encode())
        return session_refused("pc_session_bad_request")
    if (type(header.get("v")) is not int or header["v"] != 1 or header.get("op") != "status"
            or header.get("ok") is not True or header.get("code") is not None):
        return session_refused("pc_session_bad_request")
    if (type(header.get("limit")) is not int or header["limit"] != 4
            or not isinstance(header.get("features"), list) or not isinstance(header.get("sessions"), list)):
        return session_refused("pc_session_bad_request")
    rows = []
    for row in header["sessions"]:
        if not isinstance(row, dict) or row.get("session") != scope:
            continue
        if (type(row.get("alive")) is not bool or row.get("ended") not in (None, "exited", "stopped", "expired")
                or (row.get("exit_code") is not None and type(row["exit_code"]) is not int)
                or row.get("backend") not in ("pipe", "conpty")
                or row.get("input_state") not in (None, "unknown", "waiting_likely")
                or any(type(row.get(key)) is not int or row[key] < 0 for key in ("end_offset", "idle_ms"))):
            return session_refused("pc_session_bad_request")
        rows.append({key: row.get(key) for key in
                     ("session", "alive", "ended", "exit_code", "backend", "end_offset", "idle_ms", "input_state")
                     if key in row})
    projected = {"v": 1, "ok": True, "code": None, "op": "status", "limit": 4,  # tier-limit-keep: 3 받는 쪽 한계 - 상태 답 형식 v1에 정해진 값
                 "features": [value for value in header["features"]
                              if isinstance(value, str) and value in {"pipe", "conpty", "secret_mask"}],
                 "sessions": rows}
    return replace(outcome, body=json.dumps(projected, separators=(",", ":")).encode() + b"\n")


def helper_session_outcome(job: dict, dispatch_id: str, stdout: bytes, stderr: bytes) -> HelperOutcome | None:
    """A session operation a PC helper answered over its own path, read as its reply over the pipe is.

    The job names the operation and, for a status, the one session its owner may see (``session``). None
    for a job that does not name them: it is left alone.
    """
    asked = job.get("session")
    if (type(asked) is not dict or set(asked) != {"command", "scope"} or not isinstance(asked["command"], str)
            or not (asked["scope"] is None or isinstance(asked["scope"], str))
            or not isinstance(dispatch_id, str) or not _DISPATCH.fullmatch(dispatch_id)):
        return None
    request_id = "req_" + dispatch_id[4:]
    frame = {"request_id": request_id, "status": job["status"], "exit_code": job["exit_code"],
             "error_code": stderr.decode("ascii", "replace"), "stdout_b64": base64.b64encode(stdout).decode("ascii")}
    return read_session_answer(json.dumps(frame).encode("ascii"),
                               {"shell": "session", "command": asked["command"]}, asked["scope"], request_id)
