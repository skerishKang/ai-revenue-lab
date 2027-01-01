"""#9124 step six: carry a finished helper job to the result route.

When a PC helper runs a command itself (the direct path of #9124), the output reaches the
queue's report inbox (#9292) and never this executor's console. The result still has one way
in, the result route this executor already submits every result to, under the claim the
helper's attempt holds. This module is the hand-over and nothing else:

* Off unless ORACLE_MESH_HELPER_RESULTS=on and a queue origin is configured. Off, no request is
  made and the round is exactly what it was.
* One round asks the queue's finals route (channel secret, queue only) for one finished job. The
  answer carries the attempt's nonce, the node, the status, the exit code and both streams, the
  streams already checked whole against the helper's final by the inbox; they are checked again
  here, and a job whose bytes do not match is left alone.
* The outcome is built the way a helper reply over the pipe is: stdout, then stderr with
  PowerShell's CLIXML rendered. It then goes through ``submit``, so the same payload builder,
  the same durable hold and the same retries apply as for any other result.
* A whole file the helper read (``kind`` "read") becomes the outcome this executor makes of a file it
  fetched itself: the same text decoding, picture envelope and refusals. What the helper could not
  read is one closed word on stderr and becomes the marker this lane already reports.
* A document the helper fetched for a part of it (``kind`` "document") is handed to the result route as
  the bytes it is, in the same frame a screenshot uses; the server's parser reads the part there. What
  could not be fetched is the one JSON line the command would have printed.
* A screen step (``kind`` "desktop") answers with one frame, opened by the rules the Chat host
  opens it by (``padiem_ai_core.pc_desktop_result``).
* An answer of an interactive session (``kind`` "session") passes the same check as one over the pipe, the
  one the Chat host applies too (``padiem_ai_core.pc_session_result``): the job names the operation and,
  for a status, the one session its owner may see. What does not pass is stored as a refusal, never as it came.
* Nothing from the job is logged here; ``submit`` keeps its own bounded phase lines.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import time

from padiem_ai_core.pc_desktop_result import helper_desktop_outcome
from padiem_ai_core.pc_file_result import helper_outcome, is_original_ref
from padiem_ai_core.pc_result_text import helper_ending
from padiem_ai_core.pc_session_result import helper_session_outcome

HELPER_FINALS_PATH = "/api/claw/connector/mesh-reads/helper-finals"
_DISPATCH = re.compile(r"dsp_[0-9a-f]{32}")
_HEX = re.compile(r"[0-9a-f]{64}")
_JOB_KEYS = frozenset({
    "dispatch_id", "nonce", "node_ref", "status", "exit_code",
    "stdout_b64", "stdout_sha256", "stderr_b64", "stderr_sha256",
})
#: The queue now also names the dispatch's own tool_request_ref; older queues omit it.
_JOB_OPTIONAL = frozenset({"tool_request_ref"})


def _stream(job, name):
    try:
        data = base64.b64decode(job[name + "_b64"], validate=True)
    except (binascii.Error, TypeError, ValueError):
        return None
    return data if hashlib.sha256(data).hexdigest() == job[name + "_sha256"] else None


def completed_helper_job(executor):
    """One finished helper job as ``(dispatch, outcome)`` ready for ``submit``, or None."""
    from .local_agent_oracle_mesh_executor import (
        OracleMeshChannelRefused, OracleMeshDispatch, OracleMeshExecutionOutcome,
    )

    if getattr(executor, "_helper_results", False) is not True or executor._queue_origin is None:
        return None
    try:
        status, data = executor._post(HELPER_FINALS_PATH, {})
    except OracleMeshChannelRefused:
        return None
    job = data.get("job") if status == 200 and data.get("ok") is True else None
    kind = job.get("kind") if type(job) is dict else None
    more = {"kind"} if kind in ("read", "document", "desktop") else {"kind", "session"} if kind == "session" else set()
    if (type(job) is not dict or not (_JOB_KEYS | more) <= set(job) <= (_JOB_KEYS | more | _JOB_OPTIONAL)
            or ("tool_request_ref" in job and not isinstance(job["tool_request_ref"], str))
            or not isinstance(job["dispatch_id"], str) or not _DISPATCH.fullmatch(job["dispatch_id"])
            or not isinstance(job["nonce"], str) or not _HEX.fullmatch(job["nonce"])
            or not isinstance(job["node_ref"], str) or not job["node_ref"]
            or not isinstance(job["status"], str) or helper_ending(job["status"], None) is None
            or not (job["exit_code"] is None or type(job["exit_code"]) is int)
            or not all(isinstance(job[name + "_sha256"], str) and _HEX.fullmatch(job[name + "_sha256"])
                       for name in ("stdout", "stderr"))):
        return None
    stdout, stderr = _stream(job, "stdout"), _stream(job, "stderr")
    if stdout is None or stderr is None:
        return None
    original = is_original_ref(job.get("tool_request_ref"))
    if original and kind == "read" and job["status"] == "ok" and job["exit_code"] == 0 and not stderr and stdout:
        a_file = True
        dispatch = OracleMeshDispatch(
            dispatch_id=job["dispatch_id"], nonce=job["nonce"], node_ref=job["node_ref"],
            file_path="file", command_id="", run_id="", kind="read",
            tool_request_ref=job.get("tool_request_ref"),
        )
        executor._trace_read(dispatch, "read_ok_original", time.monotonic(), bytes=len(stdout))
        outcome = OracleMeshExecutionOutcome(
            termination="exited", exit_code=0, body=stdout, stream_stdout=None, stream_stderr=None,
            content_is_image=None, note="",
        )
        return dispatch, outcome
    if kind == "desktop":
        told = helper_desktop_outcome(job, stdout)
    elif kind == "session":
        told = helper_session_outcome(job, job["dispatch_id"], stdout, stderr)
    else:
        told = helper_outcome(kind or "command", job["status"], job["exit_code"], stdout, stderr)
    if told is None:
        return None
    a_file = kind in ("read", "document")
    dispatch = OracleMeshDispatch(
        dispatch_id=job["dispatch_id"], nonce=job["nonce"], node_ref=job["node_ref"],
        file_path="file" if a_file else "command", command_id="", run_id="", kind=told.kind,
        tool_request_ref=job.get("tool_request_ref"),
        **({"user_mode": True} if kind in (None, "session") else {}),
    )
    if told.shape is not None and told.shape.phase is not None:
        executor._trace_read(dispatch, told.shape.phase, time.monotonic(), **told.shape.facts)
    outcome = OracleMeshExecutionOutcome(
        termination=told.termination, exit_code=told.exit_code, body=told.body,
        stream_stdout=told.stream_stdout, stream_stderr=told.stream_stderr, content_is_image=told.content_is_image,
        note=told.note,
    )
    return dispatch, outcome
