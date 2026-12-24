"""#9124 desktop - run a checked screen step at most once, with a stop look before each.

Not called by anything yet: helper_direct_jobs will hand a taken job here
(docs/architecture/PADIEM_PC_HELPER_DESKTOP_PARTS.md names the places).

* Before every step ``confirm`` is asked; only its "running" lets the step begin (the strict stop
  read of ``JobsDoor.cancel_state``). A row of steps asks again before each and ends at the first
  one that did not do what it was asked.
* A click, a text or a combo leaves a mark on disk before it begins (``StartMarks``): the job's id
  and when it expires, nothing else. Met again, by this helper or by the next one after a crash, it
  is not run: ``unknown``, ``already_started``. The mark goes only when it is certain that nothing
  was pressed. A capture leaves no mark and may run again.
* One step at a time in this process, never as SYSTEM.
* One log line for each step: operation, state, reason word, text length. Never the text, the
  picture, the combo, a coordinate or a window's title.
"""
from __future__ import annotations

import base64
import logging
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Callable, Iterable

from .helper_desktop_capture import capture
from .helper_desktop_input import act
from .helper_desktop_wire import (
    ACTED, CANCELLED, CAPTURED, OP_CAPTURE, REFUSED, UNAVAILABLE, UNKNOWN, DesktopOutcome, DesktopRequest,
)
from .helper_file_ops import running_as_system
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

_ONE_AT_A_TIME = threading.Lock()
_MARK = ".desktop-started"


class StartMarks:
    """One small file for each input that was begun, in a private folder of this user."""

    def __init__(self, directory: Path, *, now: Callable[[], float] = time.time) -> None:
        self._directory, self._now = Path(directory), now

    def _path(self, dispatch_id: str) -> Path:
        return self._directory / (dispatch_id + _MARK)

    def begin(self, dispatch_id: str, expires: int) -> bool:
        """True the first time only. OSError when no mark can be left: then nothing may begin."""
        self._directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._forget_expired()
        try:
            handle = os.open(self._path(dispatch_id), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return False
        try:
            with os.fdopen(handle, "w", encoding="ascii") as mark:
                mark.write(str(int(expires)))
                mark.flush()
                os.fsync(mark.fileno())
        except OSError:
            self.undo(dispatch_id)
            raise
        return True

    def expired(self, expires: int) -> bool:
        return expires < self._now()

    def undo(self, dispatch_id: str) -> None:
        self._path(dispatch_id).unlink(missing_ok=True)

    def _forget_expired(self) -> None:
        for path in self._directory.glob("dsp_*" + _MARK):
            try:
                if int(path.read_text(encoding="ascii")) < self._now():
                    path.unlink(missing_ok=True)
            except (OSError, ValueError) as exc:
                # An unreadable mark still says "begun": it stays.
                log_swallowed_failure(_LOG, event="helper_desktop", stage="marks", exc=exc,
                                      expected=(ValueError, FileNotFoundError))


def _windows() -> Any:
    from .helper_desktop_win32 import DesktopWindows

    return DesktopWindows()


def _input_once(request: DesktopRequest, win: Any, marks: StartMarks, expires: int,
                stopped: Callable[[], bool]) -> DesktopOutcome:
    if marks.expired(expires):
        return DesktopOutcome(REFUSED, "job_expired")  # its mark would not be kept either
    try:
        first = marks.begin(request.dispatch_id, expires)
    except OSError as exc:
        log_swallowed_failure(_LOG, event="helper_desktop", stage="mark", exc=exc)
        return DesktopOutcome(REFUSED, "start_mark_failed")
    if not first:
        return DesktopOutcome(UNKNOWN, "already_started")
    outcome = act(win, request, stopped=stopped)
    if outcome.state == REFUSED:
        try:
            marks.undo(request.dispatch_id)
        except OSError as exc:
            log_swallowed_failure(_LOG, event="helper_desktop", stage="unmark", exc=exc)
    return outcome


def _said(confirm: Callable[[], str]) -> str:
    try:
        return confirm()
    except Exception as exc:
        log_swallowed_failure(_LOG, event="helper_desktop", stage="confirm", exc=exc)
        return "unconfirmed"


def run_desktop_step(request: DesktopRequest, *, marks: StartMarks, expires: int,
                     confirm: Callable[[], str], stopped: Callable[[], bool] = lambda: False,
                     win: Any = None) -> DesktopOutcome:
    """Run one checked step, once when it is an input. Never raises for a step that failed."""
    looking = request.name == OP_CAPTURE
    with _ONE_AT_A_TIME:
        said = _said(confirm)
        if said == "cancelled" or stopped():
            outcome = DesktopOutcome(CANCELLED, "stopped")
        elif said != "running":
            outcome = DesktopOutcome(REFUSED, "cancel_query_unconfirmed")
        elif win is None and sys.platform != "win32":
            outcome = DesktopOutcome(REFUSED, "not_windows")
        elif running_as_system():
            outcome = DesktopOutcome(REFUSED, "not_user_session")
        else:
            try:
                win = _windows() if win is None else win
                outcome = capture(win) if looking else _input_once(request, win, marks, expires, stopped)
            except Exception as exc:  # a fault in these modules ends the step, loudly in the log
                log_swallowed_failure(_LOG, event="helper_desktop", stage="step", exc=exc)
                outcome = (DesktopOutcome(UNAVAILABLE, "capture_failed") if looking
                           else DesktopOutcome(UNKNOWN, "input_failed"))
    _LOG.info("helper_desktop op=%s state=%s reason=%s chars=%d", request.name, outcome.state,
              outcome.reason or "-", len(request.text or ""))
    return outcome


def run_desktop_steps(requests: Iterable[DesktopRequest], **how: Any) -> list[DesktopOutcome]:
    """Steps in a row: a stop look before each, and none after one that did not succeed.

    Each step is a job of its own with its own id, as the server stages them today.
    """
    outcomes: list[DesktopOutcome] = []
    for request in requests:
        outcomes.append(run_desktop_step(request, **how))
        if outcomes[-1].state not in (CAPTURED, ACTED):
            break
    return outcomes


def serve_desktop_step(request: DesktopRequest, sink: Any, **how: Any) -> None:
    """Run one step through the direct helper's frame sink (``JobRun.send``)."""
    sink.send({"status": "started"})
    stop = getattr(sink, "stop", None)
    outcome = run_desktop_step(request, stopped=stop.is_set if stop is not None else lambda: False, **how)
    if outcome.state == CANCELLED:
        sink.send({"status": "cancelled", "exit_code": None})
        return
    sink.send({"status": "stdout", "data_b64": base64.b64encode(outcome.frame()).decode("ascii")})
    sink.send({"status": "ok", "exit_code": 0 if outcome.state in (CAPTURED, ACTED) else 1})
