"""#9124 step six - helper 0.4 takes its own PC's jobs, runs them itself and reports them.

This is the helper's half of the commands (the queue's half is #9542): take a job at the jobs
door (#9533), run it in this user session with the helper's own runner, and report it piece by
piece to the report inbox (#9292) under the per-PC key (#9480). The Mesh console is not used.

* Off unless the settings file is there (``helper_direct_settings``) and the per-PC key file is
  usable. Off, nothing is imported, read or started beyond looking for that file.
* Nothing new is invented. The take is signed under the jobs door's context and the reports
  under the report inbox's context, with a fresh nonce and the door's time on every request.
  The wire names are copies of the server's; a parity test holds them equal.
* Gated by the connect door. The helper first knocks (#9520, ``helper_door_client``) with that
  client's quiet pacing; only a connected helper asks for jobs. A refused take goes back to
  knocking; one that was not answered is asked again soon (``HelperDoorClient.lost``).
* Several jobs at once. A job never holds the console, so the helper runs as many as this PC
  has processors, never more than its own connection workers (``MAX_CONNECTION_THREADS``), and
  writes how many it runs to a small status file a measurement on one managed PC can read.
  A job whose final report was taken gives its place back at once; asking whether the result is kept,
  and sending it again, goes on beside the jobs (``JobRun.place``).
* Pacing from the door's own numbers: every ask says how long this helper waits for its answer
  (``X-Padiem-Device-Wait``), and the server answers when a job is there or when it holds the
  request no longer, then with a word to ask again at once. A server that does not say that word
  (an older one) is asked again after half of the first wait. Both stay inside the one-lease window
  in which the queue counts this helper as present; a taken job is followed by another ask at once
  while there is room. Reports renew the job's lease every third
  of the lease the take answer named, and a report that did not get through is sent again, same
  sequence and body, new nonce, after the same interval.
* Quiet. One short line per change; never a key, a signature, a nonce, a command, its output or
  a whole PC identity.
* File reads (#9124 files). On Windows the helper also says at every take that it runs file reads
  (``X-Padiem-Device-Files: 1``, and which level of them in ``X-Padiem-Device-Files-Level``) and
  accepts a job that carries ``file_op``: a listing, a name search page or a text range, done by the helper itself in this user session (``helper_file_ops``), never as a
  shell command. A read may run again after its lease ran out; it changes nothing on the PC.
* File changes (#9124 files level 3). A job that carries ``file_op`` with the bytes in ``file_data`` is
  a write, an edit, a new folder, a move, a delete or a piece of a chat attachment, made by the helper
  itself in this user session (``helper_file_write``, ``helper_file_move``). Like a browser step it starts only after the strict stop read confirms it
  is not stopped, and is never run twice.
* More commands (``helper_command_input``). On Windows the helper also says that it runs the server's fixed
  read-only commands and commands with a large input (``X-Padiem-Device-Commands-Level``). The input's
  bytes are asked for like those of a large write, and nothing starts before they are whole.
* Fewer requests (``helper_one_trip``). The helper says that it reads the stop state from the job's own answer and
  sends what it has to report together; it does both only for a job whose answer says the server knows them.
* Browser steps (#105). On Windows the helper says at every take that it runs browser steps
  (``X-Padiem-Device-Browser: 1``, beside the stop opt-in) and accepts a job that names one
  (``browser_op``). Such a job starts only after the strict stop read confirms it is not stopped,
  runs the server's text unchanged (``helper_browser_step``) and is never run twice.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from .helper_door_client import (
    CONNECTED, FIRST_WAIT, PROOF_HEADER, PUBLIC_KEY_HEADER, NONCE_HEADER, TIME_HEADER,
    DoorAnswer, HelperDoorClient, Post,
)
from .helper_command_input import (
    COMMANDS_LEVEL, COMMANDS_LEVEL_HEADER, gather_input, input_request, is_read_only_request, serve_with_input,
)
from .helper_desktop_jobs import (DESKTOP_ACTIONS_OPT_IN_HEADER, DESKTOP_OPT_IN_HEADER,
                                  default_desktop_execute, job_shapes, step_runner)
from .helper_file_wire import FILES_LEVEL, READ_LENGTH_MAX
from .helper_one_trip import NOT_TOGETHER, ONE_TRIP_FIELD, ONE_TRIP_HEADER, Since, bundle, stop_said, take_word
from .helper_session_ops import SESSIONS_LEVEL, serve_session, serve_session_input, session_request
from .phone_files import build_phone_request
from .swallowed_failure_log import log_and_return

_LOG = logging.getLogger(__name__)

#: #9533 and #9292 wire names (``app.pc_device_key_wire``, ``app.oracle_mesh_helper_report``), copied
#: for the EXE; a parity test holds them equal.
JOBS_TAKE_PATH = "/api/pc/helper/jobs/take"
JOBS_SIGNATURE_DOMAIN = "padiem-pc-device-jobs:v1"
REPORT_PATH = "/api/claw/connector/mesh-reads/helper-report"
REPORT_SIGNATURE_DOMAIN = "padiem-pc-device-report:v1"
DISPATCH_HEADER = "X-Padiem-Report-Dispatch"
SEQ_HEADER = "X-Padiem-Report-Seq"
REPORT_PROOF_HEADER = "X-Padiem-Report-Proof"
CANCEL_OPT_IN_HEADER = "X-Padiem-Device-Cancel"
BROWSER_OPT_IN_HEADER = "X-Padiem-Device-Browser"
FILES_OPT_IN_HEADER = "X-Padiem-Device-Files"
FILES_LEVEL_HEADER = "X-Padiem-Device-Files-Level"
WAIT_HEADER = "X-Padiem-Device-Wait"
REPORT_PIECE_BYTES = 256 * 1024  # tier-limit-keep: 3 one output piece, the inbox's own value; longer output is more pieces, never a cut
#: How much goes together in one request: what one full piece takes on the wire. A full piece goes alone.
TOGETHER_BYTES = len(base64.b64encode(bytes(REPORT_PIECE_BYTES)))
HELPER_SHELLS = frozenset({"powershell", "cmd", "bash"})
STATUS_NAME = "helper-direct-status.json"

#: A told result stays in memory until the server says it is kept. One this long keeps its job's whole
#: place meanwhile, a shorter one that part of it. So many small results wait side by side, and long ones
#: hold new jobs back as they did when every job kept its place until then (at most one place more).
PLACE_OF_WAITING = 64 * REPORT_PIECE_BYTES

#: While idle, ask again after half of the first wait: inside the one lease in which the queue
#: counts this helper as present (#9542), and far inside the jobs door's budget (#9533).
IDLE_TAKE = FIRST_WAIT / 2
#: How long one ask waits for a job at the door: a third of the first wait, so an ask that is lost
#: on the way (a PC that slept, a network that changed) still leaves room for the next one inside
#: that lease. The connection itself is given its usual time on top.
HELD_TAKE = FIRST_WAIT / 3
#: While a file change of this helper is being told and let go, ask again this soon (seconds): the next
#: change of the same PC (an attachment's next piece) waits for exactly that. It is half of what the
#: jobs door allows one PC in a minute, and only as long as such a job is there.
SOON_TAKE = 2
_DISPATCH = re.compile(r"dsp_[0-9a-f]{32}")
_MATERIAL = frozenset({"shell", "command", "cwd", "timeout_seconds", "distro"})
_JOB_FIELDS = frozenset({"dispatch_id", "attempt", "lease_until", "kind", "command_text",
                         "operation", "read_only", "expires_at"})
_JOB_CANCEL_FIELDS = frozenset({"cancel_poll_url", "cancel_token"})
_JOB_BROWSER_FIELDS = _JOB_FIELDS | _JOB_CANCEL_FIELDS | {"browser_op"}
_JOB_FILES_FIELDS = _JOB_FIELDS | _JOB_CANCEL_FIELDS | {"file_op"}
_JOB_WRITE_FIELDS = _JOB_FILES_FIELDS | {"file_data"}
_JOB_INPUT_FIELDS = _JOB_FIELDS | _JOB_CANCEL_FIELDS | {"input"}
_CANCEL_TOKEN = re.compile(r"[0-9a-f]{64}")  # tier-limit-keep: 3 server capability format


def jobs_message(sent_at: str, nonce: str, body_sha256: str) -> bytes:
    return "\n".join((JOBS_SIGNATURE_DOMAIN, "POST", JOBS_TAKE_PATH, sent_at, nonce,
                      body_sha256)).encode("ascii")


def report_message(dispatch_id: str, seq: int, sent_at: str, nonce: str, body_sha256: str) -> bytes:
    return "\n".join((REPORT_SIGNATURE_DOMAIN, "POST", REPORT_PATH, dispatch_id, str(seq),
                      sent_at, nonce, body_sha256)).encode("ascii")


def _json(body: bytes) -> Any:
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


def _epoch(text: Any) -> int | None:
    try:
        return int(datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp())
    except (TypeError, ValueError):
        return None


class JobsDoor:
    """The two signed requests of the direct path: take a job, report a piece of one."""

    #: What the last take answer said the server wants reported (helper_status_report); None: nothing said.
    status_wanted: Any = None

    def __init__(self, *, door: HelperDoorClient, key: Any, take_post: Post, report_post: Post,
                 cancel_host: str | None = None, browser: bool = False, files: bool = False,
                 desktop: bool = False, desktop_actions: bool = False,
                 commands: bool = False, sessions: bool = False) -> None:
        self.door = door
        self._key = key
        self._take_post = take_post
        self._report_post = report_post
        self._cancel_host = cancel_host
        #: #105: this helper runs browser steps, so it says so and takes jobs that name one.
        self._browser = browser is True
        #: #9124 files: this helper runs file reads, so it says so and takes jobs that carry one.
        self._files = files is True
        #: #9124 desktop: this helper runs screen steps, so it says so and takes jobs that carry one.
        self._desktop = desktop is True
        self._desktop_actions = desktop_actions is True
        #: This helper runs the fixed read-only commands and large inputs as well, so it says so.
        self._commands = commands is True
        #: ... and the interactive sessions, from the store it shares with the pipe.
        self._sessions = sessions is True

    def _headers(self, message: Callable[[str, str], bytes]) -> dict[str, str]:
        sent_at, nonce = str(self.door.now()), secrets.token_hex(16)
        return {PUBLIC_KEY_HEADER: self._key.public_hex, TIME_HEADER: sent_at, NONCE_HEADER: nonce,
                "proof": self._key.sign(message(sent_at, nonce)).hex(),
                "Content-Type": "application/json"}

    def take(self) -> tuple[str, dict | None, int | None]:
        """("job", job, None), ("empty", None, None), ("again", None, None) for "ask at once", or a
        refusal word with an optional wait."""
        body = json.dumps({"node": self._key.node}, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        headers = self._headers(lambda sent_at, nonce: jobs_message(sent_at, nonce, digest))
        headers[PROOF_HEADER] = headers.pop("proof")
        # A newer helper accepts a per-dispatch cancel capability. Older queue
        # versions omit it, in which case this run behaves exactly as before.
        headers[CANCEL_OPT_IN_HEADER] = "1"
        headers[ONE_TRIP_HEADER] = "1"
        headers[WAIT_HEADER] = str(int(HELD_TAKE))
        if self._browser:
            headers[BROWSER_OPT_IN_HEADER] = "1"
        if self._files:
            headers[FILES_OPT_IN_HEADER] = "1"
            # Beside the first slice's word, which an older server still understands on its own.
            headers[FILES_LEVEL_HEADER] = str(FILES_LEVEL)
        if self._desktop:
            headers[DESKTOP_OPT_IN_HEADER] = "1"
        if self._desktop and self._desktop_actions:
            headers[DESKTOP_ACTIONS_OPT_IN_HEADER] = "1"
        if self._commands:
            headers[COMMANDS_LEVEL_HEADER] = str(SESSIONS_LEVEL if self._sessions else COMMANDS_LEVEL)
        sent = Since()
        try:
            answer = self._take_post(JOBS_TAKE_PATH, headers, body)
        except Exception:
            return "unreachable", None, None
        if not isinstance(answer, DoorAnswer):
            return "unreachable", None, None
        payload = _json(answer.body)
        server_time = payload.get("server_time") if type(payload) is dict else None
        self.door.learn(answer, server_time)
        if answer.status == 429:
            retry = answer.headers.get("retry-after", "")
            return "throttled", None, int(retry) if retry.isdecimal() and int(retry) > 0 else None
        if answer.status >= 500:
            return "unreachable", None, None
        if answer.status != 200 or type(payload) is not dict or payload.get("ok") is not True:
            return "refused", None, None
        self.status_wanted = payload.get("status_wanted")
        job = payload.get("job")
        if job is None:
            return "again" if payload.get("ask_again") is True else "empty", None, None
        shapes = ((_JOB_FIELDS, _JOB_FIELDS | _JOB_CANCEL_FIELDS)
                  + ((_JOB_BROWSER_FIELDS,) if self._browser else ())
                  + ((_JOB_FILES_FIELDS, _JOB_WRITE_FIELDS) if self._files else ())
                  + (job_shapes(_JOB_FIELDS | _JOB_CANCEL_FIELDS) if self._desktop else ())
                  + ((_JOB_INPUT_FIELDS,) if self._commands else ()))
        word = take_word(job, sent) if type(job) is dict else None
        if type(job) is not dict or set(job) not in shapes:
            return "refused", None, None
        if word is not None:
            job[ONE_TRIP_FIELD] = word
        return "job", job, None

    def data(self, job: dict, offset: int) -> tuple[str, Any, int | None]:
        """The bytes of a large write from ``offset`` on: ("piece", (content, whole size), None), or a refusal
        word with an optional wait. The same door and signature as a take; the body names the job."""
        from .helper_change_data import piece_of

        body = json.dumps({"node": self._key.node, "dispatch_id": job["dispatch_id"], "attempt": job["attempt"],
                           "offset": offset}, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        headers = self._headers(lambda sent_at, nonce: jobs_message(sent_at, nonce, digest))
        headers[PROOF_HEADER] = headers.pop("proof")
        try:
            answer = self._take_post(JOBS_TAKE_PATH, headers, body)
        except Exception:
            return "unreachable", None, None
        if not isinstance(answer, DoorAnswer) or answer.status >= 500:
            return "unreachable", None, None
        if answer.status == 429:
            retry = answer.headers.get("retry-after", "")
            return "throttled", None, int(retry) if retry.isdecimal() and int(retry) > 0 else None
        payload = _json(answer.body)
        piece = piece_of(payload, offset) if type(payload) is dict and payload.get("ok") is True else None
        return ("piece", piece, None) if piece is not None else ("refused", None, None)

    def _cancel_answer(self, job: dict, *, strict: bool) -> Any:
        """The per-job stop read's JSON answer, or None for anything but an answer to read."""
        dispatch, token = job["dispatch_id"], job["cancel_token"]
        url = urlsplit(job["cancel_poll_url"])
        if (not isinstance(dispatch, str) or not _DISPATCH.fullmatch(dispatch)
                or not isinstance(token, str) or not _CANCEL_TOKEN.fullmatch(token)
                or url.scheme != "https" or not url.hostname or url.username or url.password
                or url.port not in (None, 443) or url.query or url.fragment  # tier-limit-keep: 3 pinned HTTPS port
                or not url.path.startswith("/")
                or (self._cancel_host is not None and url.hostname != self._cancel_host)):
            return None
        ask = {"dispatch_id": dispatch, "token": token, **({"strict": True} if strict else {})}
        body = json.dumps(ask, separators=(",", ":")).encode()
        answer = self._report_post(url.path, {"Content-Type": "application/json"}, body)
        return _json(answer.body) if isinstance(answer, DoorAnswer) and answer.status == 200 else None  # tier-limit-keep: 3 HTTP success

    def cancel(self, job: dict) -> bool:
        """Read the per-job stop flag; any malformed or failed read keeps the job running."""
        if (said := stop_said(job)) is not None:
            return said
        try:
            payload = self._cancel_answer(job, strict=False)
            return type(payload) is dict and payload.get("ok") is True and payload.get("cancelled") is True
        except Exception as exc:
            return log_and_return(exc, "helper_direct_jobs", "cancel_flag", False)

    def cancel_state(self, job: dict) -> str:
        """#105: the strict stop read before a browser step: "running" only on a confirmed no.

        "cancelled" on a confirmed yes; "unconfirmed" for an error, a failed or refused read, or
        an answer of any other shape (#9994: work is never released on a read that did not
        happen). The word that came with the job is such a read, while it is young (helper_one_trip).
        """
        if (said := stop_said(job)) is not None:
            return "cancelled" if said else "running"
        try:
            payload = self._cancel_answer(job, strict=True)
        except Exception:
            return "unconfirmed"
        if (type(payload) is not dict or set(payload) != {"ok", "cancelled"} or payload["ok"] is not True
                or type(payload["cancelled"]) is not bool):
            return "unconfirmed"
        return "cancelled" if payload["cancelled"] else "running"

    def report(self, dispatch_id: str, seq: int, body: bytes) -> tuple[str, int | None, int | None]:
        """One signed report: (outcome, next_seq, retry_after)."""
        outcome, next_seq, retry, _ = self._report(dispatch_id, seq, body)
        return outcome, next_seq, retry

    def report_together(self, dispatch_id: str, seq: int, body: bytes) -> tuple[str, int | None, int | None, bool]:
        """Several reports in one request, the first at ``seq``: as ``report``, and whether the job was stopped
        meanwhile. "alone": this server does not take them together."""
        outcome, next_seq, retry, payload = self._report(dispatch_id, seq, body)
        error = payload.get("error")
        if outcome == "stop" and type(error) is dict and error.get("code") in NOT_TOGETHER:
            outcome = "alone"
        return outcome, next_seq, retry, payload.get("cancelled") is True

    def _report(self, dispatch_id: str, seq: int, body: bytes) -> tuple[str, int | None, int | None, dict]:
        digest = hashlib.sha256(body).hexdigest()
        headers = self._headers(
            lambda sent_at, nonce: report_message(dispatch_id, seq, sent_at, nonce, digest))
        headers[REPORT_PROOF_HEADER] = headers.pop("proof")
        headers[DISPATCH_HEADER], headers[SEQ_HEADER] = dispatch_id, str(seq)
        try:
            answer = self._report_post(REPORT_PATH, headers, body)
        except Exception:
            return "unreachable", None, None, {}
        if not isinstance(answer, DoorAnswer):
            return "unreachable", None, None, {}
        self.door.learn(answer)
        payload = _json(answer.body)
        payload = payload if type(payload) is dict else {}
        next_seq = payload.get("next_seq") if type(payload.get("next_seq")) is int else None
        if answer.status == 200 and payload.get("released") is True:
            return "released", None, None, payload
        if answer.status == 200 and payload.get("received") in ("accepted", "duplicate"):
            return "accepted", next_seq, None, payload
        if answer.status == 429:
            retry = answer.headers.get("retry-after", "")
            return "throttled", None, int(retry) if retry.isdecimal() and int(retry) > 0 else None, payload
        if answer.status >= 500:
            return "unreachable", None, None, payload
        code = (payload.get("error") or {}).get("code") if type(payload.get("error")) is dict else None
        if code == "helper_report_out_of_order" and next_seq is not None:
            return "out_of_order", next_seq, None, payload
        if code == "helper_report_stale_attempt":
            # #9124-11: the job belongs to a newer attempt now. End this run's
            # reporting instead of resending old pieces over its output.
            return "stale_attempt", next_seq, None, payload
        return "stop", None, None, payload


def build_request(job: dict, secret: bytes):
    """The helper's own pipe request for one job, signed with the helper's own secret."""
    from .user_session_helper import parse_request, request_nonce

    if (not isinstance(job.get("dispatch_id"), str) or not _DISPATCH.fullmatch(job["dispatch_id"])
            or job.get("kind") != "command" or type(job.get("read_only")) is not bool):
        return None
    try:
        material = json.loads(job.get("command_text") or "")
    except (TypeError, ValueError):
        return None
    if type(material) is not dict or set(material) != _MATERIAL or material["shell"] not in HELPER_SHELLS:
        return None
    if job["read_only"] and not is_read_only_request(material):
        return None
    payload = {"request_id": "req_" + job["dispatch_id"][4:], "nonce": "",
               "shell": material["shell"], "cwd": material["cwd"], "command": material["command"],
               "timeout_seconds": material["timeout_seconds"], "distro": material["distro"]}
    try:
        provisional = parse_request(payload)
        return parse_request({**payload, "nonce": request_nonce(secret, provisional)})
    except Exception:
        return None


class JobRun:
    """One taken job: run it, and report every piece of it in order until it is let go."""

    def __init__(self, job: dict, *, jobs: JobsDoor, execute: Callable, request: Any,
                 wait: Callable[[float], bool], clock: Callable[[], int],
                 strict_start: bool = False) -> None:
        self.dispatch_id = job["dispatch_id"]
        #: How much of one of the helper's places this job takes: all of it until it has ended here and
        #: its final report was taken, then only what its kept result weighs (``PLACE_OF_WAITING``).
        self.place = 1.0
        self.told = False
        self.on_told: Callable[[], None] | None = None
        self._left = {"child", "final"}
        #: #105: start only after the strict stop read confirmed the job is not stopped.
        self._strict_start = strict_start is True
        self._file_change = "file_data" in job
        self.stop = threading.Event()
        self._jobs = jobs
        self._execute = execute
        self._request = request
        self._cancel_job = job if _JOB_CANCEL_FIELDS <= set(job) else None
        #: What there is to report goes together: only for a job of a server that takes it so.
        self._together = ONE_TRIP_FIELD in job
        self._wait = wait
        self._clock = clock
        now = clock()
        lease = job["lease_until"] - now if type(job.get("lease_until")) is int else 0
        #: Renew (and retry) every third of the lease the take answer named.
        self.every = lease / 3 if lease > 0 else FIRST_WAIT / 3
        self._expires = _epoch(job.get("expires_at"))
        self._bodies: list[bytes] = []
        self._queue: list[bytes] = []
        self._ready = threading.Condition()
        self._sizes = {"stdout": 0, "stderr": 0}
        self._digests = {"stdout": hashlib.sha256(), "stderr": hashlib.sha256()}
        self._finished = False
        # #9124-11: name this attempt on every report, so the inbox can tell
        # a restarted helper's pieces from a resend of this attempt's.
        attempt = job.get("attempt")
        self._attempt = attempt if type(attempt) is int and attempt >= 1 else None

    # -- the sink the runner writes frames to -----------------------------------------
    def _push(self, report: dict) -> None:
        if self._attempt is not None:
            report = {**report, "attempt": self._attempt}
        with self._ready:
            self._queue.append(json.dumps(report, separators=(",", ":")).encode("utf-8"))
            self._ready.notify_all()

    def _output(self, stream: str, data: bytes) -> None:
        self._sizes[stream] += len(data)
        self._digests[stream].update(data)
        for start in range(0, len(data), REPORT_PIECE_BYTES):
            piece = data[start:start + REPORT_PIECE_BYTES]
            self._push({"kind": stream, "data": base64.b64encode(piece).decode("ascii")})

    def _finish(self, status: str, exit_code: Any) -> None:
        if self._finished:
            return
        self._finished = True
        if status == "ok" and type(exit_code) is not int:
            status = "error"
        self._push({"kind": "final", "status": status,
                    "exit_code": exit_code if type(exit_code) is int else None,
                    "stdout_bytes": self._sizes["stdout"],
                    "stdout_sha256": self._digests["stdout"].hexdigest(),
                    "stderr_bytes": self._sizes["stderr"],
                    "stderr_sha256": self._digests["stderr"].hexdigest()})

    def send(self, frame: dict) -> bool:
        status = frame.get("status")
        if status == "started":
            self._push({"kind": "started"})
        elif status in ("stdout", "stderr"):
            data = base64.b64decode(frame.get("data_b64") or "")
            if data:
                self._output(status, data)
        elif status in ("ok", "cancelled"):
            self._finish(status, frame.get("exit_code") if status == "ok" else None)
        elif status == "error":
            reason = base64.b64decode(frame.get("stderr_b64") or "")
            if reason:
                self._output("stderr", reason)
            self._finish("error", frame.get("exit_code"))
        return True

    # -- the run ------------------------------------------------------------------------
    def run(self) -> str:
        """Run and report; the word says how the job ended for this helper."""
        runner = threading.Thread(target=self._run_and_leave, name="padiem-helper-job", daemon=True)
        runner.start()
        try:
            return self._report_all()
        finally:
            self.stop.set()
            runner.join()

    def _run_child(self) -> None:
        try:
            if self._strict_start:
                state = self._start_state()
                if state == "cancelled":
                    self._finish("cancelled", None)
                    return
                if state != "running" and self._file_change:
                    self.send({"status": "started"})
                    self.send({"status": "error", "exit_code": None, "stderr_b64": base64.b64encode(
                        b"cancel_query_unconfirmed").decode("ascii")})
                    return
                if state != "running":
                    from .helper_browser_step import closed_refusal

                    self.send({"status": "started"})
                    closed_refusal(self, "cancel_query_unconfirmed")
                    return
            elif self._cancel_job is not None and self._is_cancelled():
                self._finish("cancelled", None)
                return
            done = threading.Event()
            watcher = None
            if self._cancel_job is not None:
                watcher = threading.Thread(target=self._watch_cancel, args=(done,), daemon=True)
                watcher.start()
            try:
                self._execute(self._request, self)
            finally:
                done.set()
                if watcher is not None:
                    watcher.join()
        except Exception:
            self.send({"status": "error", "exit_code": None})
        self._finish("error", None)

    def _run_and_leave(self) -> None:
        try:
            self._run_child()
        finally:
            self._leave("child")

    def _leave(self, part: str) -> None:
        """The child ended, or the final report was taken; after both the place is free."""
        with self._ready:
            if part not in self._left:
                return
            self._left.discard(part)
            if self._left:
                return
            # Only the reports are needed from here on, to be sent again if the server asks.
            self._request = self._cancel_job = None
            self.told = True
            kept = sum(map(len, self._bodies))
            if kept < PLACE_OF_WAITING:
                self.place = kept / PLACE_OF_WAITING
        if self.on_told is not None:
            self.on_told()

    def _start_state(self) -> str:
        if self._cancel_job is None:
            return "unconfirmed"
        try:
            return self._jobs.cancel_state(self._cancel_job)
        except Exception:
            return "unconfirmed"

    def _is_cancelled(self) -> bool:
        try:
            return self._jobs.cancel(self._cancel_job) is True
        except Exception as exc:
            return log_and_return(exc, "helper_direct_jobs", "cancel_check", False)

    def _watch_cancel(self, done: threading.Event) -> None:
        while not done.wait(self.every):
            if self._is_cancelled():
                self.stop.set()
                return

    def _next_bodies(self) -> list[bytes]:
        """What is to be reported now: the next one, or everything there is when it goes together."""
        with self._ready:
            if not self._queue:
                self._ready.wait(self.every)
            count = len(self._queue) if self._together else 1
            bodies = self._queue[:count]
            del self._queue[:count]
        return bodies

    def _report_all(self) -> str:
        final_seq = None
        while True:
            if final_seq is None:
                bodies = self._next_bodies()
                if not bodies:
                    # Nothing new to say this third of a lease: say it is still running.
                    report = {"kind": "running"}
                    if self._attempt is not None:
                        report["attempt"] = self._attempt
                    bodies = [json.dumps(report, separators=(",", ":")).encode("utf-8")]
                first = len(self._bodies) + 1
                self._bodies.extend(bodies)
                if json.loads(bodies[-1])["kind"] == "final":
                    final_seq = len(self._bodies)
                word = self._deliver_from(first)
            else:
                if self._expires is not None and self._clock() > self._expires:
                    return "expired"
                if self._wait(self.every):
                    return "stopped"
                word = self._deliver(final_seq)
            if word == "released":
                return "released"
            if word != "accepted":
                return word
            if final_seq is not None:
                self._leave("final")

    def _deliver_from(self, seq: int) -> str:
        """Send every report from ``seq`` on: together while the server takes them so, else one by one."""
        while self._together and seq <= len(self._bodies):
            body, count = bundle(self._bodies[seq - 1:], TOGETHER_BYTES)
            outcome, next_seq, retry, stopped = self._jobs.report_together(self.dispatch_id, seq, body)
            if stopped:
                self.stop.set()
            if outcome == "accepted":
                seq += count
            elif outcome == "out_of_order" and next_seq is not None and 1 <= next_seq < seq:
                seq = next_seq
            elif outcome in ("unreachable", "throttled"):
                if self._wait(max(self.every, retry or 0)):
                    return "stopped"
            elif outcome == "alone":
                # The very same texts, one by one, for the rest of this job.
                self._together = False
            else:
                return "refused" if outcome == "stop" else outcome
        while seq <= len(self._bodies):
            word = self._deliver(seq)
            if word != "accepted":
                return word
            seq += 1
        return "accepted"

    def _deliver(self, seq: int) -> str:
        """Send one sequence until the inbox took it, resending earlier ones it asks for."""
        while True:
            outcome, next_seq, retry = self._jobs.report(self.dispatch_id, seq, self._bodies[seq - 1])
            if outcome in ("accepted", "released"):
                return outcome
            if outcome == "out_of_order" and next_seq is not None and 1 <= next_seq < seq:
                if self._deliver(next_seq) not in ("accepted",):
                    return "stop"
                continue
            if outcome in ("unreachable", "throttled"):
                pause = max(self.every, retry or 0)
                if self._wait(pause):
                    return "stopped"
                continue
            return "refused" if outcome == "stop" else outcome


class DirectHelper:
    """Knock, then take and run jobs side by side, as many as this PC has processors."""

    #: Tells the server this helper's own state when it wants it or it changed (helper_status_report).
    tell_status: Callable | None = None

    def __init__(self, *, door: HelperDoorClient, jobs: JobsDoor, secret: bytes, limit: int,
                 execute: Callable, status_path: Path | None = None,
                 job_wait: Callable[[float], bool] | None = None,
                 phone_execute: Callable | None = None,
                 browser_execute: Callable | None = None,
                 file_execute: Callable | None = None,
                 write_execute: Callable | None = None,
                 clean_backups: Callable[[], None] | None = None,
                 desktop_execute: Callable | None = None, sessions: Any = None) -> None:
        self.door = door
        self.jobs = jobs
        self._secret = secret
        if type(limit) is not int or limit < 1:
            raise ValueError("the direct path runs at least one job at a time")
        self.limit = limit
        self._execute = execute
        self._status_path = status_path
        self._job_wait = job_wait
        self._phone_execute = phone_execute
        #: #105: the browser step runner, on Windows only; without it a browser job is refused.
        self._browser_execute = browser_execute
        #: #9124 files: the file read runner; without it a job that carries a file operation is refused.
        self._file_execute = file_execute
        #: #9124 files level 3: the file change runner; without it a change is refused.
        self._write_execute = write_execute
        #: #9124 desktop: the screen step runner; it keeps its own mark of every input it began.
        self._desktop_execute = desktop_execute
        #: Its cleaning of old originals, once for every day this helper sees, changes or none.
        self._clean_backups = clean_backups
        self._cleaned_on: Any = None
        #: The helper's one session store, the pipe's as well (user_session_manager).
        self.sessions = sessions
        #: Browser steps and file changes this helper has started, until their job expires: never
        #: run one twice.
        self._started_once: dict[str, int] = {}
        self._runs: dict[str, JobRun] = {}
        self._lock = threading.Lock()
        self._status_lock = threading.Lock()
        self._status_stale = False
        self._room = threading.Event()
        self._room.set()
        self.taken = 0
        self.finished = 0

    def running(self) -> int:
        with self._lock:
            return len(self._runs)

    def _pause(self) -> float:
        with self._lock:
            return SOON_TAKE if any(run._file_change for run in self._runs.values()) else IDLE_TAKE

    def _write_status(self) -> None:
        if self._status_path is None:
            return
        # One writer at a time, and the counts read inside the same turn: the file never goes
        # back to an older picture than the one before it.
        with self._status_lock:
            with self._lock:
                waiting = sum(run.told for run in self._runs.values())
                status = {"limit": self.limit, "running": len(self._runs) - waiting,
                          "waiting": waiting, "taken": self.taken, "finished": self.finished,
                          "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            try:
                self._status_path.parent.mkdir(parents=True, exist_ok=True)
                pending = self._status_path.with_name(self._status_path.name + ".new")
                pending.write_text(json.dumps(status, sort_keys=True) + "\n", encoding="utf-8")
                os.replace(pending, self._status_path)
                self._status_stale = False
            except OSError:
                # Somebody may be reading it right now; the next quiet round writes it again.
                self._status_stale = True

    def _browser_step(self, job: dict) -> Any:
        """The step a browser job names, once: None for one this helper does not run (again)."""
        from .helper_browser_step import browser_step

        return self._once(job, browser_step(job) if self._browser_execute is not None else None)

    def _once(self, job: dict, request: Any) -> Any:
        """``request`` the first time this helper starts the job, None for every later time."""
        now = self.door.now()
        self._started_once = {key: until for key, until in self._started_once.items() if until >= now}
        expires, dispatch_id = _epoch(job.get("expires_at")), job.get("dispatch_id")
        if request is None or expires is None or dispatch_id in self._started_once:
            return None
        self._started_once[dispatch_id] = expires
        return request

    def _start(self, job: dict, stop: threading.Event) -> None:
        dispatch_id = job.get("dispatch_id")
        with self._lock:
            if dispatch_id in self._runs:
                return
        if "browser_op" in job:
            step = self._browser_step(job)
            run = JobRun(job, jobs=self.jobs, execute=self._browser_execute if step else _refuse,
                         request=step, wait=self._job_wait or stop.wait, clock=self.door.now,
                         strict_start=step is not None)
            self._launch(run)
            return
        if "desktop_op" in job:
            execute = _refuse if self._desktop_execute is None else step_runner(
                self._desktop_execute, job, jobs=self.jobs, expires=_epoch(job.get("expires_at")))
            self._launch(JobRun(job, jobs=self.jobs, execute=execute, request=None,
                                wait=self._job_wait or stop.wait, clock=self.door.now))
            return
        if "file_data" in job:
            from .helper_file_write import write_request

            change = self._once(job, write_request(job) if self._write_execute is not None else None)
            if change is not None and change["data"] is None:
                change["gather"] = lambda stopped, job=job, op=change["op"]: self._gather(job, op, stopped)
            run = JobRun(job, jobs=self.jobs, execute=self._write_execute if change else _refuse,
                         request=change, wait=self._job_wait or stop.wait, clock=self.door.now,
                         strict_start=change is not None)
            self._launch(run)
            return
        if "file_op" in job:
            from .helper_file_ops import file_request

            file_op = file_request(job) if self._file_execute is not None else None
            run = JobRun(job, jobs=self.jobs, execute=self._file_execute if file_op else _refuse,
                         request=file_op, wait=self._job_wait or stop.wait, clock=self.door.now)
            self._launch(run)
            return
        if (session := session_request(job)) is not None:
            once = self._once(job, session) if self.sessions is not None else None
            serve = serve_session_input if "document" in session else serve_session
            run = JobRun(job, jobs=self.jobs, execute=partial(serve, self.sessions) if once else _refuse,
                         request=once, wait=self._job_wait or stop.wait, clock=self.door.now)
            session.update(gather=lambda: gather_input(**self._asking(job, run.stop)),
                           taken=lambda size: self.jobs.data(job, size))
            self._launch(run)
            return
        if "input" in job:
            large = self._once(job, input_request(job, lambda whole: build_request(whole, self._secret)))
            run = JobRun(job, jobs=self.jobs, execute=serve_with_input if large else _refuse,
                         request=large, wait=self._job_wait or stop.wait, clock=self.door.now)
            if large is not None:
                large.update(execute=self._execute, gather=lambda: gather_input(**self._asking(job, run.stop)))
            self._launch(run)
            return
        request = build_request(job, self._secret)
        phone_request = None
        if request is None and self._phone_execute is not None:
            # #9758 stage 1: a non-Windows phone lane takes structured file
            # jobs only; shell material still refuses on this platform.
            phone_request = build_phone_request(job)
        chosen_execute: Callable = _refuse
        chosen_request: Any = request
        if request is None and phone_request is not None and self._phone_execute is not None:
            chosen_execute = self._phone_execute
            chosen_request = phone_request
        elif request is not None:
            chosen_execute = self._execute
        run = JobRun(job, jobs=self.jobs, execute=chosen_execute,
                     request=chosen_request,
                     wait=self._job_wait or stop.wait, clock=self.door.now)
        self._launch(run)

    def _count_places(self) -> None:
        """Under the lock: is there a place for one more job?"""
        if sum(run.place for run in self._runs.values()) < self.limit:
            self._room.set()
        else:
            self._room.clear()

    def _told(self) -> None:
        with self._lock:
            self._count_places()
        self._write_status()

    def _asking(self, job: dict, stopped: threading.Event) -> dict[str, Callable]:
        """How one job's bytes are asked for: until they are here, the job is stopped or its time is up."""
        expires = _epoch(job["expires_at"]) or 0

        def pause(seconds: Any) -> bool:
            return stopped.wait(seconds if seconds is not None else SOON_TAKE) or self.door.now() > expires

        return {"ask": lambda offset: self.jobs.data(job, offset), "pause": pause}

    def _gather(self, job: dict, op: dict, stopped: threading.Event) -> dict[str, bytes]:
        """The bytes of one large write."""
        from .helper_change_data import gather

        return gather(op, **self._asking(job, stopped))

    def _launch(self, run: JobRun) -> None:
        run.on_told = self._told
        with self._lock:
            self._runs[run.dispatch_id] = run
            self.taken += 1
            self._count_places()
        self._write_status()

        def work() -> None:
            try:
                word = run.run()
            finally:
                with self._lock:
                    self._runs.pop(run.dispatch_id, None)
                    self.finished += 1
                    self._count_places()
                self._write_status()
            if word not in ("released",):
                _LOG.info("helper_direct job_end=%s", word)

        threading.Thread(target=work, name="padiem-helper-job-report", daemon=True).start()

    def _clean_once_a_day(self) -> None:
        today = datetime.now().date()
        if self._clean_backups is None or today == self._cleaned_on:
            return
        self._cleaned_on = today
        threading.Thread(target=self._clean_backups, name="padiem-helper-backup-clean", daemon=True).start()

    def run(self, stop: threading.Event, *, wait: Callable[[float], bool] | None = None) -> None:
        pause_for = wait or stop.wait
        connected = holds = False
        self._write_status()
        while not stop.is_set():
            self._clean_once_a_day()
            if not connected:
                knock = self.door.knock()
                pause = self.door.next_wait(knock)
                self.door._note(knock, pause)
                connected = knock.outcome == CONNECTED
                if not connected and pause_for(pause):
                    break
                continue
            if not self._room.is_set():
                self._room.wait(IDLE_TAKE)
                continue
            outcome, job, retry = self.jobs.take()
            if self.tell_status is not None and outcome in ("job", "empty", "again"):
                self.tell_status(getattr(self.jobs, "status_wanted", None))
            holds = holds or outcome == "again"
            if outcome in ("job", "again") or (outcome == "empty" and not holds):
                self.door.heard()
            if outcome == "job":
                self._start(job, stop)
                continue
            if outcome in ("empty", "again"):
                if self._status_stale:
                    self._write_status()
                # A server that holds an ask lets it go without a word only when it is about to stop.
                if outcome == "empty" and pause_for(
                        self.door.let_go(self._pause()) if holds else self._pause()):
                    break
                continue
            if outcome == "unreachable":
                pause, connected = self.door.lost()
                _LOG.info("helper_direct state=waiting reason=take_unreachable next=%ds", int(pause))
                if pause and pause_for(pause):
                    break
                continue
            _LOG.info("helper_direct state=waiting reason=take_%s", outcome)
            if outcome == "throttled" and retry:
                # The door knows this helper and named the time: wait it out and ask again. Knocking
                # first would spend the connect door's much smaller budget and wait minutes there.
                if pause_for(retry):
                    break
                continue
            connected = False
        self.stop_runs()

    def stop_runs(self) -> None:
        with self._lock:
            runs = list(self._runs.values())
        for run in runs:
            run.stop.set()


def _refuse(request: Any, sink: JobRun) -> None:
    """A job this helper cannot run ends at once, as an error, instead of waiting out its lease."""
    sink.send({"status": "started"})
    sink.send({"status": "error", "exit_code": None,
               "stderr_b64": base64.b64encode(b"this helper does not run this job").decode("ascii")})


def _serve(request: Any, sink: JobRun) -> None:
    from .user_helper_service import _serve_streaming

    _serve_streaming(None, request, attachment=sink)


def processor_limit() -> int:
    """As many jobs as this PC has processors, never more than the helper's own workers."""
    from .user_helper_service import MAX_CONNECTION_THREADS

    count = os.cpu_count() or 1
    return count if count < MAX_CONNECTION_THREADS else MAX_CONNECTION_THREADS


class DirectHandle:
    def __init__(self, helper: DirectHelper, thread: threading.Thread, stop: threading.Event) -> None:
        self.helper = helper
        self._thread = thread
        self._stop = stop

    @property
    def thread(self) -> threading.Thread:
        return self._thread

    def stop(self) -> None:
        from .enrollment_http import DEFAULT_TIMEOUT_SECONDS

        self._stop.set()
        # The loop may be waiting at the door; what is running here does not wait for it.
        self.helper.stop_runs()
        self._thread.join(DEFAULT_TIMEOUT_SECONDS)


def status_path() -> Path | None:
    local = os.environ.get("LOCALAPPDATA", "")
    return Path(local) / "Padiem" / STATUS_NAME if local else None


def start_direct_helper(*, secret_file: str | None, secret: bytes, read_settings: Callable | None = None,
                        load_key: Callable | None = None, post_factory: Callable | None = None,
                        execute: Callable = _serve, limit: int | None = None,
                        phone_execute: Callable | None = None,
                        browser_execute: Callable | None = None,
                        file_execute: Callable | None = None,
                        write_execute: Callable | None = None,
                        desktop_execute: Callable | None = None, sessions: Any = None) -> DirectHandle | None:
    """Start the direct path when its settings file is there and the key is usable; else nothing."""
    if not secret_file:
        return None
    from .helper_direct_settings import DirectSettingsRefused, read_direct_settings

    try:
        settings = (read_settings or read_direct_settings)(Path(secret_file).parent)
    except DirectSettingsRefused as refused:
        _LOG.info("helper_direct state=off reason=%s", refused.code)
        return None
    if settings is None:
        return None
    from .device_key_storage import load_device_key
    from .helper_device_key import DeviceKeyRefused
    from .helper_door_client import https_post
    from .helper_kept_post import kept_https_post

    try:
        key = (load_key or load_device_key)(None)
    except DeviceKeyRefused as refused:
        _LOG.info("helper_direct state=off reason=%s", refused.code)
        return None
    if phone_execute is None and sys.platform != "win32":
        # #9758 stage 1: off Windows the direct lane runs the phone file
        # executor instead of the Windows shell service.
        from .phone_files import default_phone_execute

        phone_execute = default_phone_execute()
    if browser_execute is None and sys.platform == "win32":
        # #105: browser steps run only where the verified bundle and a Job exist: on Windows.
        from .helper_browser_step import serve_browser_step

        browser_execute = serve_browser_step
    if file_execute is None and sys.platform == "win32":
        # #9124 files: file reads are plain file calls in this user session, on Windows.
        from .helper_file_ops import serve_file_op

        file_execute = serve_file_op
    clean_backups = None
    if write_execute is None and sys.platform == "win32":
        from .helper_backup_store import clean_all
        from .helper_file_write import serve_file_write

        write_execute, clean_backups = serve_file_write, clean_all
    if desktop_execute is None and sys.platform == "win32":
        desktop_execute = default_desktop_execute(status_path())
    make_post = post_factory or https_post
    door_post = make_post(settings.door_host)
    # A change's bytes come with its job, so only this one answer may be longer than a door answer.
    # The asks and the reports of a job follow one another closely: their connections are kept.
    take_post = (post_factory(settings.door_host) if post_factory is not None
                 else kept_https_post(settings.door_host, answer_bytes=READ_LENGTH_MAX, waits=HELD_TAKE))
    report_post = (post_factory or partial(kept_https_post, name="report"))(settings.report_host)
    door = HelperDoorClient(key=key, post=door_post)
    jobs = JobsDoor(door=door, key=key, take_post=take_post, report_post=report_post,
                    cancel_host=settings.report_host, browser=browser_execute is not None,
                    files=file_execute is not None, desktop=desktop_execute is not None,
                    desktop_actions=desktop_execute is not None,
                    commands=sys.platform == "win32", sessions=sessions is not None)
    helper = DirectHelper(door=door, jobs=jobs, secret=secret,
                          limit=processor_limit() if limit is None else limit,
                          execute=execute, status_path=status_path(),
                          phone_execute=phone_execute, browser_execute=browser_execute,
                          file_execute=file_execute, write_execute=write_execute,
                          clean_backups=clean_backups, desktop_execute=desktop_execute, sessions=sessions)
    from .helper_status_report import status_report

    helper.tell_status = status_report(key=key, door=door, post=door_post)
    stop = threading.Event()
    thread = threading.Thread(target=helper.run, args=(stop,), name="padiem-helper-direct", daemon=True)
    thread.start()
    _LOG.info("helper_direct state=on limit=%d", helper.limit)
    return DirectHandle(helper, thread, stop)
