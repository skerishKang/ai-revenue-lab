"""#9124 — what the workers of one executor process must see as one.

The opt-in worker pool (#7994, ``ORACLE_MESH_CONCURRENCY`` of 2 or more) gives every
worker its own executor. Most of an executor is the worker's own business: its
opener, its held result, its submission retries. Four things describe the process
instead, and each worker used to keep its own copy:

* the node execution lock (local_agent_oracle_background_shell.py): one PC has one
  lock whichever worker holds the job. Every worker asks worker 0's lock table, so
  the existing lock is reused rather than rebuilt;
* the running dispatches (``active_dispatch_ids``): a cleanup that keeps "every
  dispatch this connector is running" must keep the other workers' jobs as well;
* the line counters (``line_observations``): their names promise process totals;
* a worker's private folder: it exists before a held result needs it, and a result
  the worker executed before a restart is sent again, as worker 0's is in ``main``.

The serial loop never calls into this module, so a deployment with one worker is
unchanged.
"""
from __future__ import annotations

import os
import sys
from typing import Any, Callable, Iterable, Optional

#: Owner-only, like the deployment's own work directory.
WORKER_DIR_MODE = 0o700
#: The counters ``line_observations`` answers with, summed over the workers.
LINE_COUNTERS = ("line_blocked_total", "line_cleared_total")


def prepare_worker_dir(work_dir: Any) -> None:
    """Create a worker's private folder. A failure is one journal line, never a stop.

    Without the folder the worker still runs; only keeping a held result on disk
    fails, exactly as it would for a missing work directory.
    """

    if not isinstance(work_dir, str) or not work_dir:
        return
    try:
        os.makedirs(work_dir, mode=WORKER_DIR_MODE, exist_ok=True)
    except OSError as exc:
        print("oracle-mesh-executor worker folder refused: %s" % type(exc).__name__,
              file=sys.stderr, flush=True)


def restore_held_result(executor: Any) -> None:
    """A restart never re-executes: a worker's persisted result is resent as-is.

    The same two lines ``main`` prints for worker 0.
    """

    try:
        if executor.load_pending():
            print("oracle-mesh-executor restored a held result; resending only",
                  file=sys.stderr)
    except OSError as exc:
        print(f"oracle-mesh-executor pending restore refused: {exc}", file=sys.stderr)


def _distinct(workers: Iterable[Any]) -> list[Any]:
    seen: dict[int, Any] = {}
    for worker in workers:
        seen.setdefault(id(worker), worker)
    return list(seen.values())


def _own(worker: Any, name: str) -> Optional[Callable[[], Any]]:
    """The worker's own answer, read from its class so the shared one is never asked."""

    method = getattr(type(worker), name, None)
    return (lambda: method(worker)) if callable(method) else None


def share_worker_state(workers: Iterable[Any]) -> None:
    """Make the node lock, the running dispatches and the line counters the process's."""

    pool = _distinct(workers)
    if len(pool) < 2:
        return
    first_lock = getattr(pool[0], "_node_execution_lock", None)
    running = [own for own in (_own(w, "active_dispatch_ids") for w in pool) if own]
    counted = [own for own in (_own(w, "line_observations") for w in pool) if own]

    def every_running() -> tuple[str, ...]:
        ids: list[str] = []
        for own in running:
            ids.extend(own())
        return tuple(dict.fromkeys(ids))

    def process_totals() -> dict[str, int]:
        totals = dict.fromkeys(LINE_COUNTERS, 0)
        for own in counted:
            counts = own()
            for key in LINE_COUNTERS:
                value = counts.get(key, 0) if isinstance(counts, dict) else 0
                if isinstance(value, int) and not isinstance(value, bool):
                    totals[key] += value
        return totals

    for worker in pool:
        if callable(first_lock) and callable(getattr(worker, "_node_execution_lock", None)):
            worker._node_execution_lock = first_lock
        if running and callable(getattr(type(worker), "active_dispatch_ids", None)):
            worker.active_dispatch_ids = every_running
        if counted and callable(getattr(type(worker), "line_observations", None)):
            worker.line_observations = process_totals


__all__ = [
    "LINE_COUNTERS",
    "WORKER_DIR_MODE",
    "prepare_worker_dir",
    "restore_held_result",
    "share_worker_state",
]
