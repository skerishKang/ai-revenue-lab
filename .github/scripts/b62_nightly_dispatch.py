"""Dispatch the nightly full browser QA run and watch it (#9662).

The dispatch job used to inline `gh run list` / `gh run watch` in shell,
so one transient GitHub API error (HTTP 502/503/504, or a 404 for a run
that is not visible yet) failed the night even when the child run itself
succeeded. Read-only queries now retry with backoff. The dispatch POST
itself is never retried (it carries no idempotency key), and permanent
statuses such as 401/403/422 still fail at once.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from typing import Callable, List, Optional

MAX_ATTEMPTS = 5  # tier-limit-keep: 3 transient retries for read-only GitHub API queries; the dispatch POST stays single-shot
BACKOFF_BASE_SECONDS = 2  # tier-limit-keep: 3 first retry wait for a GitHub API query, doubled per attempt
BACKOFF_MAX_SECONDS = 30  # tier-limit-keep: 3 ceiling for one retry wait inside the nightly dispatch job
POLL_ATTEMPTS = 60  # tier-limit-keep: 3 checks for the dispatched run to appear in the run list
POLL_INTERVAL_SECONDS = 10  # tier-limit-keep: 3 spacing between run-list checks while waiting for dispatch
RETRYABLE_STATUSES = frozenset({502, 503, 504})
_HTTP_STATUS = re.compile(r"HTTP (\d{3})")
WORKFLOW = "b62-browser-qa-unified.yml"

Runner = Callable[[List[str]], subprocess.CompletedProcess]
Sleeper = Callable[[float], None]


def _default_runner(args: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, check=False)


def http_status_of(stderr: str) -> Optional[int]:
    match = _HTTP_STATUS.search(stderr or "")
    return int(match.group(1)) if match else None


def _backoff_seconds(attempt: int) -> float:
    return min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * (2 ** attempt))


def run_gh(args: List[str], *, allow_404: bool = False,
           runner: Optional[Runner] = None, sleeper: Optional[Sleeper] = None,
           max_attempts: int = MAX_ATTEMPTS) -> subprocess.CompletedProcess:
    """Run one gh query, retrying transient HTTP statuses with backoff.

    502/503/504 always retry. 404 retries only when ``allow_404`` names a
    lookup whose target may legitimately be invisible yet (watching a
    just-dispatched run). Anything else returns at once so permanent
    failures keep their exact exit behaviour.
    """
    run = runner or _default_runner
    sleep = sleeper or time.sleep
    proc: Optional[subprocess.CompletedProcess] = None
    for attempt in range(max_attempts):
        proc = run(args)
        if proc.returncode == 0:
            return proc
        status = http_status_of(getattr(proc, "stderr", "") or "")
        retryable = status in RETRYABLE_STATUSES or (allow_404 and status == 404)
        if not retryable or attempt == max_attempts - 1:
            return proc
        sleep(_backoff_seconds(attempt))
    return proc  # type: ignore[return-value]


def _latest_run_id(runner: Runner, sleeper: Sleeper) -> subprocess.CompletedProcess:
    return run_gh(["gh", "run", "list", "-w", WORKFLOW, "-L", "1",
                   "--json", "databaseId"], runner=runner, sleeper=sleeper)


def _run_id_of(proc: subprocess.CompletedProcess) -> int:
    try:
        rows = json.loads(proc.stdout or "[]")
        return int(rows[0]["databaseId"])
    except (ValueError, TypeError, KeyError, IndexError):
        return 0


def dispatch_and_watch(runner: Optional[Runner] = None,
                       sleeper: Optional[Sleeper] = None) -> int:
    run = runner or _default_runner
    sleep = sleeper or time.sleep
    previous_proc = _latest_run_id(run, sleep)
    if previous_proc.returncode != 0:
        print(previous_proc.stderr or "", end="", file=sys.stderr)
        return previous_proc.returncode or 1
    previous = _run_id_of(previous_proc)
    dispatched = run(["gh", "workflow", "run", WORKFLOW])
    if dispatched.returncode != 0:
        print(dispatched.stderr or "", end="", file=sys.stderr)
        return dispatched.returncode or 1
    run_id = 0
    for _ in range(POLL_ATTEMPTS):
        latest_proc = _latest_run_id(run, sleep)
        latest = _run_id_of(latest_proc) if latest_proc.returncode == 0 else 0
        if latest and latest != previous:
            run_id = latest
            break
        sleep(POLL_INTERVAL_SECONDS)
    if not run_id:
        print("B62_NIGHTLY_BROWSER_QA_RUN=NOT_DISPATCHED", file=sys.stderr)
        return 1
    print(f"B62_NIGHTLY_BROWSER_QA_RUN={run_id}")
    watched = run_gh(["gh", "run", "watch", str(run_id), "--exit-status"],
                     allow_404=True, runner=run, sleeper=sleep)
    if watched.stdout:
        print(watched.stdout, end="")
    if watched.returncode != 0 and watched.stderr:
        print(watched.stderr, end="", file=sys.stderr)
    return watched.returncode


def main() -> int:
    return dispatch_and_watch()


if __name__ == "__main__":
    raise SystemExit(main())
