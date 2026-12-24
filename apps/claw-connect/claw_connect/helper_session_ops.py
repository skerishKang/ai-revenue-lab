"""#9124 step six - one operation of an interactive session, taken on the direct path.

The sessions are the pipe's own (``user_session_manager``): one store, so an operation may come either
way. The job is a user command whose text names ``shell`` "session" and the operation; the job's number is
the session's when it opens one, exactly as over the pipe, so the same start can never open two.

An input is not served here. The answer is the store's own reply, a header line and the output; the
server checks it before anybody sees it.
"""
from __future__ import annotations

import base64
import json
import logging
import re
from typing import Any, Mapping

from .swallowed_failure_log import log_swallowed_failure
from .user_session_helper import SHELL_SESSION, USER_HELPER_REFUSED
from .user_session_manager import OP_READ, OP_START, OP_STATUS, OP_STOP, SessionRefusal, decode_document

_LOG = logging.getLogger(__name__)

#: What this helper says at the door beside the two levels before it (``helper_command_input``).
SESSIONS_LEVEL = 3
SERVED = frozenset({OP_START, OP_READ, OP_STOP, OP_STATUS})
_DISPATCH = re.compile(r"dsp_[0-9a-f]{32}")
_MATERIAL = frozenset({"shell", "command", "cwd", "timeout_seconds", "distro"})


def session_request(job: Mapping[str, Any]) -> dict[str, Any] | None:
    """The session operation a taken job is, or None for any other job."""
    if (job.get("kind") != "command" or job.get("read_only") is not False
            or not isinstance(job.get("dispatch_id"), str) or not _DISPATCH.fullmatch(job["dispatch_id"])):
        return None
    try:
        material = json.loads(job.get("command_text") or "")
        if type(material) is not dict or set(material) != _MATERIAL or material["shell"] != SHELL_SESSION:
            return None
        operation = decode_document(material["command"]).get("op")
    except (TypeError, ValueError, SessionRefusal):
        return None
    if operation not in SERVED or not (material["cwd"] is None or isinstance(material["cwd"], str)):
        return None
    return {"request_id": "req_" + job["dispatch_id"][4:], "command": material["command"], "cwd": material["cwd"]}


def serve_session(sessions: Any, request: Mapping[str, Any], sink: Any) -> None:
    """Answer one operation from the store. A refusal of the store is an answer like any other."""
    sink.send({"status": "started"})
    try:
        answer = sessions.handle_command(request["command"], request_id=request["request_id"], cwd=request["cwd"])
    except Exception as exc:  # one bad operation must not end the helper, and is named as over the pipe
        log_swallowed_failure(_LOG, event="helper_session_ops", stage="serve", exc=exc)
        sink.send({"status": "error", "exit_code": None,
                   "stderr_b64": base64.b64encode(USER_HELPER_REFUSED.encode("ascii")).decode("ascii")})
        return
    sink.send({"status": "stdout", "data_b64": base64.b64encode(answer.to_body()).decode("ascii")})
    sink.send({"status": "ok", "exit_code": answer.exit_code})


__all__ = ["SERVED", "SESSIONS_LEVEL", "serve_session", "session_request"]
