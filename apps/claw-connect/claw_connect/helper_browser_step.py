"""#105 on the helper's direct path (#9124): run one browser step exactly as the server sent it.

The queue hands a browser step only to a helper that said it runs them, and only a step the
server's own builder made, byte for byte (``browser_step_op`` on the server). This module runs
that step and nothing else. What the console path does around a step, it does here too:

* Unchanged text. The command is the server's: the verified-bundle preamble (#9907), the pinned
  helper hash (#9994) and the broker's own Job are inside it. It is not edited, wrapped or
  re-quoted: its bytes go, as they are, to Windows PowerShell's standard input, where a fixed
  loader (``STEP_LOADER``) reads them whole and runs them. No file is written; the step is
  about 14 KB, past what ``-EncodedCommand`` can carry on one Windows command line.
* Confirmed not stopped. The job run asks the per-job stop read in its strict form before the
  step exists and starts it only on a confirmed ``cancelled: false`` (#9994; see ``JobRun``).
* Inside its Job. The PowerShell is created suspended, put into a kill-on-close Job and only
  then resumed (``launch_helper_child``, #9970). No Job, no step: ``browser_job_unavailable``
  (#9980).
* A browser it opened stays. A step that exited 0 clears its Job's kill-on-close before the
  handle closes, as the console wrapper does (``dispatch_job_release_ps``). A stop ends the
  whole tree; any other end closes the Job with the limit on.
* One document out. Progress records are off and the console writes UTF-8 without a mark, so
  the step's standard output is the browser child's own JSON answer, as the result route reads
  it. A refusal here is the console's own closed shape: ``{"ok":"false","code":...}``, exit 1.
* Once. Nothing here runs a step again; a lost report leaves its result unknown.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import json
import logging
import queue
import re
import subprocess
import sys
import threading
import time
from typing import Any, Callable

from .helper_child_process import _REAP_TIMEOUT_SECONDS, ChildJobError, launch_helper_child

_LOG = logging.getLogger(__name__)

#: The four ops of the browser lane and the first bytes of every step the server's builder makes
#: (``app.claw_pc_browser_command``, ``padiem_ai_core.pc_browser_dispatch``), copied for the EXE;
#: a parity test holds them equal.
BROWSER_OPS = frozenset({"browser_open", "browser_read", "browser_screenshot", "browser_act"})
BROWSER_COMMAND_PREFIX = (
    "$ErrorActionPreference='SilentlyContinue';"
    "$req=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String("
)
#: The fixed loader, the only text this helper adds: progress off, UTF-8 without a mark, the
#: whole of standard input run here, and the step's own exit code (none at all is a failure).
STEP_LOADER = (
    "$ProgressPreference='SilentlyContinue';"
    "try{[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)}catch{};"
    "$__padiem_step=[Console]::In.ReadToEnd();"
    "$global:LASTEXITCODE=$null;"
    ". ([ScriptBlock]::Create($__padiem_step));"
    "if($null -eq $global:LASTEXITCODE){exit 1};exit [int]$global:LASTEXITCODE"
)
_DISPATCH = re.compile(r"dsp_[0-9a-f]{32}")
_CANCEL_FIELDS = frozenset({"cancel_poll_url", "cancel_token"})
#: How often the step's own pipes are looked at; never a limit on the step.
_LOOK = 0.2


@dataclass(frozen=True)
class BrowserStep:
    dispatch_id: str
    op: str
    command: str


def browser_step(job: dict) -> BrowserStep | None:
    """The browser step one taken job names, when this helper runs it as one; else None."""
    command, operation = job.get("command_text"), job.get("operation")
    op = job.get("browser_op")
    if (op not in BROWSER_OPS or job.get("kind") != "command" or job.get("read_only") is not False
            or not isinstance(job.get("dispatch_id"), str) or not _DISPATCH.fullmatch(job["dispatch_id"])
            or not isinstance(command, str) or not command.isascii()
            or not command.startswith(BROWSER_COMMAND_PREFIX)
            or not _CANCEL_FIELDS <= set(job)
            or not (operation is None or (type(operation) is dict and op == "browser_act"
                                          and operation.get("op") == op))):
        return None
    return BrowserStep(job["dispatch_id"], op, command)


def step_argv(executable: str) -> list[str]:
    """Windows PowerShell with the fixed loader; the step itself never rides the command line."""
    loader = base64.b64encode(STEP_LOADER.encode("utf-16-le")).decode("ascii")
    return [executable, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-EncodedCommand", loader]


def closed_refusal(sink: Any, code: str) -> None:
    """The console's own closed answer for a step that did not run: one document, exit 1."""
    document = json.dumps({"ok": "false", "code": code}, separators=(",", ":")).encode("ascii")
    sink.send({"status": "stdout", "data_b64": base64.b64encode(document).decode("ascii")})
    sink.send({"status": "ok", "exit_code": 1})


def _end_tree(process: subprocess.Popen, job: Any) -> None:
    try:
        if job.terminate_tree():
            return
    except Exception:
        pass
    try:
        process.kill()
    except Exception:
        pass


def serve_browser_step(step: BrowserStep, sink: Any, *, launch: Callable | None = None,
                       executable: str | None = None, argv: list[str] | None = None) -> None:
    """Run one step in its own Job and stream what it says to ``sink`` (a ``JobRun``)."""
    sink.send({"status": "started"})
    if launch is None:
        if sys.platform != "win32":
            closed_refusal(sink, "browser_job_unavailable")
            return
        launch = launch_helper_child
    if argv is None:
        if executable is None:
            from .user_session_helper import windows_powershell_executable

            executable = windows_powershell_executable()
        if executable is None:
            closed_refusal(sink, "browser_child_execution_failed")
            return
        argv = step_argv(executable)
    if sink.stop.is_set():
        sink.send({"status": "cancelled", "exit_code": None})
        return
    from .user_session_helper import UserHelperError, working_directory

    try:
        process, job = launch(argv, cwd=working_directory(None), stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    except ChildJobError:
        closed_refusal(sink, "browser_job_unavailable")
        return
    except (OSError, UserHelperError):
        closed_refusal(sink, "browser_child_execution_failed")
        return
    if job is None:
        # Never let a step run outside a Job, whatever the launcher did.
        _end_tree(process, None)
        process.wait()
        closed_refusal(sink, "browser_job_unavailable")
        return
    from .helper_direct_jobs import REPORT_PIECE_BYTES

    events: queue.Queue = queue.Queue()

    def pump(name: str, stream) -> None:
        try:
            while True:
                chunk = stream.read(REPORT_PIECE_BYTES)
                if not chunk:
                    return
                events.put((name, chunk))
        except (OSError, ValueError):
            return
        finally:
            events.put((name, None))

    def feed() -> None:
        try:
            with process.stdin:
                process.stdin.write(step.command.encode("ascii"))
        except (OSError, ValueError):
            pass

    for target, args in ((pump, ("stdout", process.stdout)), (pump, ("stderr", process.stderr)),
                         (feed, ())):
        threading.Thread(target=target, args=args, daemon=True).start()
    pending, cancelled, exited_at, exit_code = 2, False, None, None

    def forward(name: str, chunk: bytes | None) -> None:
        nonlocal pending
        if chunk is None:
            pending -= 1
        else:
            sink.send({"status": name, "data_b64": base64.b64encode(chunk).decode("ascii")})

    try:
        while True:
            if not cancelled and sink.stop.is_set():
                cancelled = True
                _end_tree(process, job)
            if exited_at is None and process.poll() is not None:
                exited_at = time.monotonic()
            # Ended and every pipe closed; or ended while something it started still holds a
            # pipe, in which case its answer is already in.
            if exited_at is not None and (
                    not pending or time.monotonic() - exited_at > _REAP_TIMEOUT_SECONDS):
                break
            try:
                forward(*events.get(timeout=_LOOK))
            except queue.Empty:
                continue
        while True:
            try:
                forward(*events.get_nowait())
            except queue.Empty:
                break
        exit_code = process.wait()
    finally:
        if process.poll() is None:
            _end_tree(process, job)
            process.wait()
        if not cancelled and process.returncode == 0 and not job.release():
            # The safer of the two mistakes: with the limit still on, the tree ends with the Job.
            _LOG.info("helper_browser state=job_kept reason=release_failed")
        job.close()
    sink.send({"status": "cancelled", "exit_code": None} if cancelled
              else {"status": "ok", "exit_code": exit_code})
