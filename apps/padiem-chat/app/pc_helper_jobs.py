"""The door a PC helper takes its own jobs at, with its own key (#9124, step five).

Step five of the helper's direct connection: key (#9480) -> door (#9520) -> job table -> commands.
This is the way out of the job table and nothing behind it: the helper is handed a job, it runs
nothing here (step six). The request is the connect door's, under a signing context of its own.

* It exists only when the operator sets MESH_QUEUE_PC_HELPER_JOBS=on in the Chat host AND the
  helper door is open (MESH_QUEUE_PC_HELPER_DOOR=on on top of MESH_QUEUE_PC_DEVICE_KEYS=on).
  With any of the three off the route is not registered at all, so the path answers exactly
  what any unknown path answers today.
* It answers only on the dedicated direct door, like the connect door.
* A refusal is always the same 404, whichever check failed. Which check it was is written to
  the queue's audit line and nowhere a caller can read. A request that is allowed and has no
  job is not a refusal: it is a 200 with ``"job": null``.

    POST /api/pc/helper/jobs/take
    X-Padiem-Device-Public-Key / -Time / -Nonce / X-Padiem-Device-Proof   (as the connect door)
    body: {"node": "<the PC's own Mesh node identity>"}

The signed text joins, with newlines and no trailing one: the jobs domain, POST, this path, the
time, the nonce and the SHA-256 of the body. The key must belong to the link of that very PC.

    200 {"ok": true, "job": null, "server_time": <Unix seconds>}
    200 {"ok": true, "job": {"dispatch_id", "attempt", "lease_until", "kind", "command_text",
         "operation", "read_only", "expires_at"}, "server_time": <Unix seconds>}

A job's command text of a large command is the reference the queue stores, not its body;
handing the body over is step six.

#105: with MESH_QUEUE_PC_HELPER_BROWSER=on in the Chat host as well, a helper that sends
``X-Padiem-Device-Browser: 1`` beside the stop opt-in says it runs browser steps; only then is
that said to the queue, and a browser step it is handed carries ``"browser_op"`` (one of the
four ops). Off, the header is never passed on and the answer is the one above.

#9124 files: with MESH_QUEUE_PC_HELPER_FILES=on in the Chat host as well, a helper that sends
``X-Padiem-Device-Files: 1`` beside the stop opt-in says it runs file reads; only then is that said
to the queue, and a file read it is handed carries ``"file_op"`` (the checked operation, see
padiem_ai_core.pc_file_op_wire). Off, the header is never passed on and the answer is the one above.
``X-Padiem-Device-Files-Level: 2`` beside it says the helper also runs the second slice's reads; a
helper that does not send it is given the first slice's two only. ``3`` adds the changes (write, edit,
new folder), ``4`` the moves, deletes and chat attachments, and only while MESH_QUEUE_PC_HELPER_FILE_WRITES=on in the Chat host too: such a job
carries ``"file_op"``, the bytes it names in ``"file_data"``, and no command text. ``5`` adds one whole
file and is a read, so it goes by the reads switch: a job of kind ``read`` with its ``"file_op"``. ``6``
adds the searches inside files and the file panel's search by name, reads as well. A
helper that says either is also given a change staged before the changes switch went off.

``7`` adds the writes too long for one answer: such a job names ``write_large`` with an empty
``"file_data"``, and the same signed request with the job named in its body asks for the bytes, a piece
at a time (pc_helper_job_data_door). ``8`` adds the edits too long for one answer (``edit_large``), the same way.

``X-Padiem-Device-Commands-Level: 2`` beside the stop opt-in says the helper also runs the server's two
fixed read-only commands and commands with a large input. The latter carry ``"input"`` with the digest of
the material, and the helper asks for its bytes like those of a large write.

``3`` says it serves the interactive sessions as well: such a job is a command whose text names
``"shell":"session"`` and the operation, and only a queue with MESH_QUEUE_PC_HELPER_SESSIONS=on hands one over. ``4`` adds the inputs: ``"input"`` then
names the text's lengths, and its digest's first letters unless it is a secret.

Screen steps have a switch and a header of their own on the same ground: pc_helper_desktop_door. So has the
stop state that comes with a job: pc_helper_one_trip_door.

A helper that sends ``X-Padiem-Device-Wait: <seconds>`` waits for its next job: with none there
the request is held until one is assigned to its PC, for at most that long and never longer than
the queue holds one. An empty answer then carries ``"ask_again": true`` when the helper should ask
again at once. While the status door is open (pc_helper_status) every answer also carries
``"status_wanted"``: what the server wants the helper to report, usually nothing. Without the header, or with a queue that does not know the wait, the answer is
immediate and is the one above.
"""
from __future__ import annotations

import hashlib
import os
import time
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from padiem_ai_core.pc_file_op_wire import (
    LEVEL_CONTENT, LEVEL_FILE, LEVEL_FIRST, LEVEL_LARGE, LEVEL_LARGE_EDIT, LEVEL_MOVE, LEVEL_SEARCH,
    files_level_under, LARGE_OPS, LEVEL_WRITE, SWITCH_ENV as HELPER_FILES_ENV,
    checked_file_data, checked_file_op, is_change, op_level,
)

from .claw_pc_browser_command import PC_BROWSER_CLAIMED_OPS
from .direct_door import door_host
from .held_request import CallerGone, ServerStopping, answer_while_connected
from .oracle_mesh_http import _error, _response
from .pc_device_key_wire import JOBS_TAKE_PATH, hex_32_bytes
from .pc_file_write_direct import writes_switch_on
from .pc_helper_desktop_door import desktop_actions_asked, desktop_asked, desktop_fields, desktop_switch_on
from .pc_helper_job_data_door import data_ask, job_data_answer
from .pc_helper_one_trip_door import one_trip_asked, one_trip_field, one_trip_switch_on
from .pc_helper_door import bounded_body, door_proof, node_of_body, waiting_answer
from .pc_helper_result_store import install_pc_helper_results
from .pc_helper_status import status_wanted
from .queue_store_proxy import QueueUnavailable

HELPER_JOBS_ENV = "MESH_QUEUE_PC_HELPER_JOBS"
HELPER_BROWSER_ENV = "MESH_QUEUE_PC_HELPER_BROWSER"
CANCEL_OPT_IN_HEADER = "X-Padiem-Device-Cancel"
BROWSER_OPT_IN_HEADER = "X-Padiem-Device-Browser"
FILES_OPT_IN_HEADER = "X-Padiem-Device-Files"
FILES_LEVEL_HEADER = "X-Padiem-Device-Files-Level"
COMMANDS_LEVEL_HEADER = "X-Padiem-Device-Commands-Level"
MORE_COMMANDS = 2
#: ... and the interactive sessions, whichever way they were opened.
SESSION_COMMANDS = 3
SESSION_INPUTS = 4
WAIT_HEADER = "X-Padiem-Device-Wait"
PC_HELPER_JOBS_TAKE_PATH = JOBS_TAKE_PATH
_JOB_FIELDS = (
    "dispatch_id", "attempt", "lease_until", "kind", "command_text", "operation",
    "read_only", "expires_at",
)

__all__ = [
    "BROWSER_OPT_IN_HEADER", "COMMANDS_LEVEL_HEADER", "FILES_LEVEL_HEADER", "FILES_OPT_IN_HEADER", "HELPER_BROWSER_ENV", "HELPER_FILES_ENV",
    "HELPER_JOBS_ENV", "PC_HELPER_JOBS_TAKE_PATH",
    "WAIT_HEADER", "helper_jobs_requested",
    "install_pc_helper_jobs", "pc_helper_take",
]


def helper_jobs_requested(env: Any) -> bool:
    return str(env.get(HELPER_JOBS_ENV, "") or "").strip().lower() == "on"


def install_pc_helper_jobs(app: Any, env: Any = None) -> bool:
    """Register the jobs door only when its switch and the helper door are on; else change nothing."""
    env = os.environ if env is None else env
    if not helper_jobs_requested(env):
        return False
    if getattr(app.state, "pc_helper_door_enabled", False) is not True:
        print("pc_helper_jobs=off reason=helper_door_off", flush=True)
        return False
    app.router.routes.insert(0, Route(PC_HELPER_JOBS_TAKE_PATH, pc_helper_take, methods=["POST"]))
    app.state.pc_helper_jobs_enabled = True
    # #105: Chat passes a helper's "I run browser steps" on only with its own switch on as well.
    app.state.pc_helper_browser_enabled = (
        str(env.get(HELPER_BROWSER_ENV, "") or "").strip().lower() == "on")
    # #9124 files: the same for "I run file reads".
    app.state.pc_helper_files_enabled = (
        str(env.get(HELPER_FILES_ENV, "") or "").strip().lower() == "on")
    app.state.pc_helper_file_writes_enabled = writes_switch_on(env)
    app.state.pc_helper_desktop_enabled = desktop_switch_on(env)
    app.state.pc_helper_one_trip_enabled = one_trip_switch_on(env)
    # #9124: with its own switch on as well, this host stores the helpers' results itself.
    install_pc_helper_results(app, env)
    return True


def _files_level(request: Request) -> int:
    """The level of file work this ask may be given: the helper's own word under this host's switches."""
    if request.headers.get(FILES_OPT_IN_HEADER) != "1":
        return 0
    levels = {str(level): level for level in (
        LEVEL_FIRST, LEVEL_SEARCH, LEVEL_WRITE, LEVEL_MOVE, LEVEL_FILE, LEVEL_CONTENT, LEVEL_LARGE,
        LEVEL_LARGE_EDIT)}
    return files_level_under(
        levels.get(request.headers.get(FILES_LEVEL_HEADER), LEVEL_FIRST),
        reads=getattr(request.app.state, "pc_helper_files_enabled", False) is True,
        writes=getattr(request.app.state, "pc_helper_file_writes_enabled", False) is True)


def _job(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not set(_JOB_FIELDS) <= set(value):
        return None
    job = {name: value[name] for name in _JOB_FIELDS}
    if (not isinstance(job["dispatch_id"], str) or not job["dispatch_id"]
            or type(job["attempt"]) is not int or job["attempt"] < 1
            or type(job["lease_until"]) is not int or job["lease_until"] <= 0
            or not isinstance(job["kind"], str) or type(job["read_only"]) is not bool
            or not (job["command_text"] is None or isinstance(job["command_text"], str))
            or not (job["operation"] is None or isinstance(job["operation"], dict))
            or not isinstance(job["expires_at"], str)):
        return None
    return job


def _input(value: Any, commands_level: int) -> dict[str, Any] | None:
    """A large input as the helper is told of it, its digest and nothing else; or a session input's lengths."""
    if commands_level >= SESSION_INPUTS and isinstance(value, dict) and set(value) - {"sha256_prefix"} == {"chars", "bytes"}:
        prefix = value.get("sha256_prefix", "0" * 8)
        good = (type(value["chars"]) is int and type(value["bytes"]) is int and 0 < value["chars"] <= value["bytes"]
                and isinstance(prefix, str) and len(prefix) == 8 and set(prefix) <= set("0123456789abcdef"))
        return dict(value) if good else None
    digest = value.get("sha256") if isinstance(value, dict) and set(value) == {"sha256"} else None
    return {"sha256": digest} if isinstance(digest, str) and hex_32_bytes(digest) else None


def _answer(outcome: Any, *, cancel_opt_in: bool = False, browser_opt_in: bool = False,
            files_level: int = 0, desktop_opt_in: bool = False, desktop_actions_opt_in: bool = False,
            commands_level: int = 0, one_trip: bool = False,
            status: dict[str, Any] | None = None) -> JSONResponse:
    if not isinstance(outcome, dict):
        return _error(503, "pc_helper_door_unavailable")
    waiting = waiting_answer(outcome)
    if waiting is not None:
        return waiting
    word, moment = outcome.get("outcome"), outcome.get("server_time")
    if type(moment) is not int or moment <= 0:
        return _error(404, "not_found")
    if word == "empty":
        return _response({"ok": True, "job": None, "server_time": moment, **(status or {}),
                          **({"ask_again": True} if outcome.get("ask_again") is True else {})})
    job = _job(outcome.get("job")) if word == "taken" else None
    if job is not None:
        if cancel_opt_in:
            original = outcome["job"]
            url, token = original.get("cancel_poll_url"), original.get("cancel_token")
            if isinstance(url, str) and url and isinstance(token, str) and token:
                job.update(cancel_poll_url=url, cancel_token=token)
                if one_trip:
                    job.update(one_trip_field(original))
        if browser_opt_in and outcome["job"].get("browser_op") in PC_BROWSER_CLAIMED_OPS:
            job["browser_op"] = outcome["job"]["browser_op"]
        if "input" in outcome["job"]:
            told = _input(outcome["job"]["input"], commands_level) if commands_level >= MORE_COMMANDS else None
            if told is None:
                return _error(404, "not_found")
            job["input"] = told
        if files_level:
            file_op = checked_file_op(outcome["job"].get("file_op"))
            if file_op is not None and op_level(file_op) <= files_level:
                job["file_op"] = file_op
                if is_change(file_op):
                    data = outcome["job"].get("file_data")
                    # A change without exactly the bytes it names is no job for anybody.
                    if (data != {} if file_op["op"] in LARGE_OPS else checked_file_data(file_op, data) is None):
                        return _error(404, "not_found")
                    job.update(file_data=data, command_text=None)
        if job["kind"] == "desktop":
            # Validate the job's shape independently of the helper version so an older helper gets
            # an explicit update-required response, never a malformed job or an input attempt.
            step = desktop_fields(outcome["job"], actions=True) if desktop_opt_in else None
            if step is None:
                return _error(404, "not_found")
            if step["desktop_op"]["op"] in {"scroll", "double_click", "right_click", "drag"} and not desktop_actions_opt_in:
                return _error(409, "pc_helper_update_required")
            job.update(step)
        return _response({"ok": True, "job": job, "server_time": moment, **(status or {})})
    return _error(404, "not_found")


def _wait(request: Request) -> int:
    """How long this helper says it waits; anything but a plain number of seconds is no wait."""
    said = request.headers.get(WAIT_HEADER, "")
    return int(said) if len(said) <= len("60") and said.isascii() and said.isdecimal() else 0


async def _take(request: Request, call: Any, arguments: dict[str, Any], newer: dict[str, Any]) -> Any:
    """``newer``: what a queue may be too old to know, the newest word first."""
    refused = None
    while True:
        asked = call("take_pc_helper_job", **arguments, **newer)
        try:
            outcome = await (answer_while_connected(request, asked) if "wait" in newer else asked)
        except QueueUnavailable as away:
            if away.status_code != 502 or not newer:
                raise
            # A queue from before the word does not know it and refused it before it read the request, so the
            # same request is asked without it. If it had been read, its nonce is spent and the answer is a
            # refusal, which says nothing about this helper.
            refused, newer = away, dict(list(newer.items())[1:])
            continue
        if refused is not None and isinstance(outcome, dict) and outcome.get("outcome") == "unknown":
            raise refused
        return outcome


async def pc_helper_take(request: Request) -> JSONResponse:
    """Verify one signed take request and ask the queue for this PC's next job."""
    if (getattr(request.app.state, "pc_helper_jobs_enabled", False) is not True
            or door_host(request.scope) is None):
        return _error(404, "not_found")
    call = getattr(getattr(request.app.state, "queue_client", None), "call", None)
    proof = door_proof(request)
    if not callable(call) or proof is None or not hex_32_bytes(proof["public"]):
        return _error(404, "not_found")
    try:
        raw = await bounded_body(request)
    except Exception:
        return _error(400, "pc_helper_door_invalid")
    if raw is None:
        return _error(413, "pc_helper_door_too_large")
    asked = data_ask(raw)
    if asked is not None:
        return await job_data_answer(call, asked, raw, proof)
    node = node_of_body(raw)
    if node is None:
        return _error(404, "not_found")
    cancel_opt_in = request.headers.get(CANCEL_OPT_IN_HEADER) == "1"
    browser_opt_in = (cancel_opt_in and request.headers.get(BROWSER_OPT_IN_HEADER) == "1"
                      and getattr(request.app.state, "pc_helper_browser_enabled", False) is True)
    files_level = _files_level(request) if cancel_opt_in else 0
    desktop_opt_in = cancel_opt_in and desktop_asked(request)
    desktop_actions_opt_in = cancel_opt_in and desktop_actions_asked(request)
    one_trip = cancel_opt_in and one_trip_asked(request)
    wait = _wait(request)
    commands_level = {str(level): level for level in (MORE_COMMANDS, SESSION_COMMANDS, SESSION_INPUTS)}.get(
        request.headers.get(COMMANDS_LEVEL_HEADER), 0) if cancel_opt_in else 0
    try:
        options = {"cancel_opt_in": True} if cancel_opt_in else {}
        if commands_level:
            options["commands_level"] = commands_level
        if browser_opt_in:
            options["browser_opt_in"] = True
        if files_level:
            options["files_opt_in"] = True
        if files_level > LEVEL_FIRST:
            options["files_level"] = files_level
        if desktop_opt_in:
            options["desktop_opt_in"] = True
            options["desktop_actions_opt_in"] = desktop_actions_opt_in
        outcome = await _take(request, call, dict(
            node=node, body_sha256=hashlib.sha256(raw).hexdigest(), device_proof=proof, **options),
            {**({"one_trip": True} if one_trip else {}), **({"wait": wait} if wait else {})})
    except (CallerGone, ServerStopping):
        # Nobody hears this, or the server is going away: no job, and the helper's usual pause.
        return _response({"ok": True, "job": None, "server_time": int(time.time())})
    except Exception:
        return _error(503, "pc_helper_door_unavailable")
    return _answer(outcome, cancel_opt_in=cancel_opt_in, browser_opt_in=browser_opt_in,
                   files_level=files_level, desktop_opt_in=desktop_opt_in,
                   desktop_actions_opt_in=desktop_actions_opt_in, commands_level=commands_level, one_trip=one_trip,
                   status=status_wanted(request.app.state, outcome))
