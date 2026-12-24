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
* A screen step (``kind`` "desktop") answers with the frame local_agent_helper_desktop_result opens.
* Nothing from the job is logged here; ``submit`` keeps its own bounded phase lines.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import time

from .local_agent_shell_streams import combine_process_streams

HELPER_FINALS_PATH = "/api/claw/connector/mesh-reads/helper-finals"
_TERMINATION = {"ok": "exited", "error": "exited", "cancelled": "cancelled"}
_DISPATCH = re.compile(r"dsp_[0-9a-f]{32}")
_HEX = re.compile(r"[0-9a-f]{64}")
_JOB_KEYS = frozenset({
    "dispatch_id", "nonce", "node_ref", "status", "exit_code",
    "stdout_b64", "stdout_sha256", "stderr_b64", "stderr_sha256",
})
#: The words a helper ends a whole-file read with; any other is the general one.
_READ_REFUSALS = frozenset({
    "link_refused", "not_found", "too_large", "access_denied", "changed_during_read", "read_failed"})


def _read_outcome(executor, dispatch, status, exit_code, stdout, stderr):
    from .local_agent_oracle_mesh_executor import PC_FILE_ERROR_PREFIX, OracleMeshExecutionOutcome

    if status == "cancelled":
        return OracleMeshExecutionOutcome(termination="cancelled", exit_code=None)
    if status == "ok" and exit_code == 0 and not stderr:
        return executor._shape_read(dispatch, stdout, time.monotonic())
    word = stderr.decode("ascii", "replace")
    marker = PC_FILE_ERROR_PREFIX + (word if word in _READ_REFUSALS else "read_failed")
    return OracleMeshExecutionOutcome(termination="exited", exit_code=1, body=marker.encode("ascii"))


#: The same words as the document command prints them.
_DOCUMENT_REFUSALS = {
    "link_refused": "link_refused", "not_found": "not_a_file", "too_large": "source_limit_exceeded",
    "access_denied": "access_denied", "changed_during_read": "source_changed",
}


def _document_result(job, stdout, stderr):
    """A fetched document as its own bytes, or the line that says why there is none."""
    from .local_agent_oracle_mesh_executor import OracleMeshDispatch, OracleMeshExecutionOutcome

    fetched = job["status"] == "ok" and job["exit_code"] == 0 and not stderr
    source = fetched and bool(stdout)
    dispatch = OracleMeshDispatch(
        dispatch_id=job["dispatch_id"], nonce=job["nonce"], node_ref=job["node_ref"], file_path="file",
        command_id="", run_id="", kind="document" if source else "command")
    if job["status"] == "cancelled":
        return dispatch, OracleMeshExecutionOutcome(termination="cancelled", exit_code=None)
    word = "invalid_document" if fetched else _DOCUMENT_REFUSALS.get(
        stderr.decode("ascii", "replace"), "read_failed")
    body = stdout if source else ('{"ok":false,"error":"%s"}' % word).encode("ascii")
    return dispatch, OracleMeshExecutionOutcome(termination="exited", exit_code=0, body=body)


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
    if (type(job) is not dict or set(job) != (_JOB_KEYS | {"kind"} if kind in ("read", "document", "desktop") else _JOB_KEYS)
            or not isinstance(job["dispatch_id"], str) or not _DISPATCH.fullmatch(job["dispatch_id"])
            or not isinstance(job["nonce"], str) or not _HEX.fullmatch(job["nonce"])
            or not isinstance(job["node_ref"], str) or not job["node_ref"]
            or job["status"] not in _TERMINATION
            or not (job["exit_code"] is None or type(job["exit_code"]) is int)
            or not all(isinstance(job[name + "_sha256"], str) and _HEX.fullmatch(job[name + "_sha256"])
                       for name in ("stdout", "stderr"))):
        return None
    stdout, stderr = _stream(job, "stdout"), _stream(job, "stderr")
    if stdout is None or stderr is None:
        return None
    if kind == "desktop":
        from .local_agent_helper_desktop_result import desktop_result

        return desktop_result(job, stdout)
    if kind == "document":
        return _document_result(job, stdout, stderr)
    if kind == "read":
        dispatch = OracleMeshDispatch(dispatch_id=job["dispatch_id"], nonce=job["nonce"], node_ref=job["node_ref"],
                                      file_path="file", command_id="", run_id="", kind="read")
        return dispatch, _read_outcome(executor, dispatch, job["status"], job["exit_code"], stdout, stderr)
    termination, exit_code = _TERMINATION[job["status"]], job["exit_code"]
    if termination == "cancelled":
        exit_code = None
    elif exit_code is None:
        termination = "no_exit_code"
    dispatch = OracleMeshDispatch(
        dispatch_id=job["dispatch_id"], nonce=job["nonce"], node_ref=job["node_ref"],
        file_path="command", command_id="", run_id="", kind="command", user_mode=True,
    )
    outcome = OracleMeshExecutionOutcome(
        termination=termination, exit_code=exit_code, body=combine_process_streams(stdout, stderr),
        stream_stdout=stdout, stream_stderr=stderr,
    )
    return dispatch, outcome
