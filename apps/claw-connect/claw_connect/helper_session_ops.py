"""#9124 step six - one operation of an interactive session, taken on the direct path.

The sessions are the pipe's own (``user_session_manager``): one store, so an operation may come either
way. The job is a user command whose text names ``shell`` "session" and the operation; the job's number is
the session's when it opens one, exactly as over the pipe, so the same start can never open two.

An input's text is not in the job. It is asked for at the door, kept in memory only, checked against the
lengths the job names (and the first letters of its digest, which a secret has none of), and given to the
program once. Until it is whole nothing reaches the program; from then on nothing is sent again, and what
cannot be told ends as ``pc_session_input_uncertain``. The answer is the store's own reply, a header line and the output; the
server checks it before anybody sees it.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
from typing import Any, Mapping

from .helper_file_ops import FileOpRefused
from .swallowed_failure_log import log_swallowed_failure
from .user_session_helper import SHELL_SESSION, USER_HELPER_REFUSED
from .user_session_manager import (
    MAX_INPUT_CHARS, OP_INPUT, OP_READ, OP_START, OP_STATUS, OP_STOP, SessionRefusal, SessionReply, decode_document,
)

_LOG = logging.getLogger(__name__)

#: What this helper says at the door beside the two levels before it (``helper_command_input``):
#: 3 is the sessions without their inputs, 4 is all of it.
SESSIONS_LEVEL = 4
SERVED = frozenset({OP_START, OP_READ, OP_STOP, OP_STATUS, OP_INPUT})
INPUT_UNCERTAIN = "pc_session_input_uncertain"
#: The fields of an input only this helper writes, never the job.
_OWN_FIELDS = {"text_b64", "transfer", "part", "part_count"}
_LENGTHS = {"chars", "bytes"}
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
        document = decode_document(material["command"])
    except (TypeError, ValueError, SessionRefusal):
        return None
    if document.get("op") not in SERVED or not (material["cwd"] is None or isinstance(material["cwd"], str)):
        return None
    request = {"request_id": "req_" + job["dispatch_id"][4:], "command": material["command"], "cwd": material["cwd"]}
    told = job.get("input")
    if document["op"] != OP_INPUT:
        return request if told is None else None
    if set(document) & _OWN_FIELDS or (told is None and not isinstance(document.get("key"), str)):
        return None
    if told is not None and (type(told) is not dict or set(told) - {"sha256_prefix"} != _LENGTHS
                             or not all(type(told[name]) is int and told[name] > 0 for name in _LENGTHS)):
        return None
    return {**request, "document": document, "told": told}


def _whole_text(request: Mapping[str, Any]) -> str | None:
    """The input's text when it is exactly as long as the job says, else None. Nothing of it is logged."""
    told = request["told"]
    try:
        raw = request["gather"]()
        text = raw.decode("utf-8")
    except FileOpRefused as refused:
        if refused.code == "file_op_stopped":
            raise
        _LOG.warning("helper_session_ops stage=gather code=%s", refused.code)
        return None
    except UnicodeDecodeError:
        return None
    if (len(raw), len(text)) != (told["bytes"], told["chars"]):
        return None
    prefix = told.get("sha256_prefix")
    return text if prefix is None or hashlib.sha256(raw).hexdigest().startswith(prefix) else None


def _documents(request: Mapping[str, Any], text: str | None) -> list[dict[str, Any]]:
    """The operations that make one input: itself, or for a long text its pieces and then itself."""
    document = request["document"]
    if text is None:
        return [document]
    if len(text) <= MAX_INPUT_CHARS:
        return [{**document, "text_b64": base64.b64encode(text.encode("utf-8")).decode("ascii")}]
    transfer = request["request_id"][4:]
    pieces = [text[start:start + MAX_INPUT_CHARS] for start in range(0, len(text), MAX_INPUT_CHARS)]
    return [{"v": document["v"], "op": OP_INPUT, "session": document.get("session"), "transfer": transfer,
             "part": number, "text_b64": base64.b64encode(piece.encode("utf-8")).decode("ascii")}
            for number, piece in enumerate(pieces)] + [{**document, "transfer": transfer, "part_count": len(pieces)}]


def _answered(sink: Any, answer: SessionReply) -> None:
    sink.send({"status": "stdout", "data_b64": base64.b64encode(answer.to_body()).decode("ascii")})
    sink.send({"status": "ok", "exit_code": answer.exit_code})


def _uncertain(sink: Any) -> None:
    sink.send({"status": "error", "exit_code": None,
               "stderr_b64": base64.b64encode(INPUT_UNCERTAIN.encode("ascii")).decode("ascii")})


def serve_session_input(sessions: Any, request: Mapping[str, Any], sink: Any) -> None:
    """Give one input to its program, once. A long text reaches it only with the last operation."""
    sink.send({"status": "started"})
    try:
        text = None if request["told"] is None else _whole_text(request)
        if request["told"] is not None:
            if text is None:
                _uncertain(sink)
                return
            request["taken"](request["told"]["bytes"])          # the server may forget it now
        for document in _documents(request, text):
            if sink.stop.is_set():
                raise FileOpRefused("file_op_stopped")
            answer = sessions.handle(document, request_id=request["request_id"])
            if not answer.ok:
                break
    except FileOpRefused:
        sink.send({"status": "cancelled"})
        return
    except Exception as exc:  # it may or may not have reached the program: never told as done or not done
        log_swallowed_failure(_LOG, event="helper_session_ops", stage="input", exc=exc)
        _uncertain(sink)
        return
    _answered(sink, answer)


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
    _answered(sink, answer)


__all__ = ["SERVED", "SESSIONS_LEVEL", "serve_session", "serve_session_input", "session_request"]
