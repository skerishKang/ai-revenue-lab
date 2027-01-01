"""#9124 desktop - a taken screen step on its way to the hands that do it (helper_desktop_step).

The jobs door names the step in ``desktop_op`` and carries a typed text in ``desktop_text``; there is no
command text. What comes back is always one frame: also for a step this helper cannot read, so the
server hears "nothing was done" instead of having to guess.

* ``confirm`` is the strict stop read of the job itself, asked right before the step begins.
* The marks of inputs that were begun live in this member's own folder, beside the direct path's status
  file, so the next helper after a crash finds them.
"""
from __future__ import annotations

import base64
from functools import partial
from pathlib import Path
from typing import Any, Callable

from .helper_desktop_step import StartMarks, serve_desktop_step
from .helper_desktop_wire import REFUSED, DesktopOutcome, desktop_request

DESKTOP_OPT_IN_HEADER = "X-Padiem-Device-Desktop"
DESKTOP_ACTIONS_OPT_IN_HEADER = "X-Padiem-Device-Desktop-Actions"
MARKS_FOLDER = "helper-desktop-started"


def job_shapes(base: frozenset) -> tuple[frozenset, ...]:
    """The fields a screen step's job has, on top of the ones every stoppable job has."""
    return base | {"desktop_op"}, base | {"desktop_op", "desktop_text"}


def default_desktop_execute(status_path: Path | None) -> Callable | None:
    """The runner of screen steps for this member, or None where no mark could be kept."""
    if status_path is None:
        return None
    return partial(serve_desktop_step, marks=StartMarks(status_path.parent / MARKS_FOLDER))


def step_runner(execute: Callable, job: dict, *, jobs: Any, expires: int | None) -> Callable:
    """What ``JobRun`` calls for one taken step."""
    request = desktop_request(job)

    def run(_request: Any, sink: Any) -> None:
        if request is None or expires is None:
            sink.send({"status": "started"})
            frame = DesktopOutcome(REFUSED, "invalid_step").frame()
            sink.send({"status": "stdout", "data_b64": base64.b64encode(frame).decode("ascii")})
            sink.send({"status": "ok", "exit_code": 1})
            return
        execute(request, sink, confirm=lambda: jobs.cancel_state(job), expires=expires)

    return run
