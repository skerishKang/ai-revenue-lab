"""#7994 — feature-flagged concurrent execution for the Oracle mesh executor.

The serial service loop is the default. ``ORACLE_MESH_CONCURRENCY`` is the number of
workers: unset, 0 or 1 keeps the serial loop (#9124: one worker is the serial loop
itself), 2 or more runs that many workers (``on`` means 16, ceiling 16). With two
or more:

* each worker owns its own executor, and therefore its own ``urllib`` opener,
  pending result and background directory — nothing mutable is shared between
  threads except the two registries below;
* a process-wide, per-PC FIFO gate lets one command run on a PC at a time, in
  claim order, while different PCs run in parallel;
* each worker keeps the original idle cadence, so a silent queue backs off exactly as the
  serial loop did; a refused channel backs off the same way in both (#9705, see
  `local_agent_mesh_refusal_backoff`).

The flag is read once at startup. Zero, a negative value or a non-integer keeps
the serial loop byte-for-byte, so an existing deployment sees no change until
an operator opts in.
"""
from __future__ import annotations

import logging
import os
from contextlib import nullcontext
import re
import sys
import threading
import time
from typing import Any, Callable, Optional

from .local_agent_gate_left import GateLeft
from .local_agent_mesh_console_minute import reporting as console_minute_reporting
from .local_agent_mesh_worker_state import (
    prepare_worker_dir,
    restore_held_result,
    share_worker_state,
)
from .local_agent_mesh_refusal_backoff import REFUSAL_BACKOFF_MAX_SECONDS, RefusalBackoff
from .local_agent_oracle_mesh_executor import (
    IDLE_HEARTBEAT_SECONDS,
    IDLE_POLL_BASE_SECONDS,
    ROUND_IDLE,
    ROUND_WORKED,
    OracleMeshChannelRefused,
    channel_refusal_line,
)
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: Opt-in switch. 0 (the default) is the serial loop every deployment runs today.
CONCURRENCY_ENV = "ORACLE_MESH_CONCURRENCY"
#: Workers when the switch is on but no count is named.
DEFAULT_MAX_WORKERS = 16
#: A typo must not start hundreds of clients against one host.
MAX_WORKERS_CEILING = 16
#: Workers that take any job however long, whatever the pool size (#9124): two PCs'
#: long commands never wait for each other; only the rest may be kept for short jobs.
LONG_JOB_WORKERS_MIN = 2
#: How often a claim waiting for its PC's turn asks whether its owner stopped it. This is how
#: soon a stop is noticed, not how long a job may wait: nothing here gives up on a job by time,
#: so a long command ahead is waited for and only the owner can take a job out of the line.
GATE_CHECK_SECONDS = 2.0  # tier-limit-keep: 4 서버 호출 간격(대기 시간 상한이 아님)
#: A claim that waited longer than this for its PC's turn writes one journal line
#: (#8727): a healthy gate is nearly instant, so a long wait is worth seeing.
GATE_WAIT_LOG_SECONDS = 10.0


def _owner_stopped(stopped) -> bool:
    """Whether the owner's stop takes a waiting claim out of the line (#105).

    The executor's stop probe raises when the server gave no confirmed answer;
    this wait keeps its former reading - an unreadable answer is not a stop, so
    the claim keeps waiting. The browser send decision never uses this.
    """
    if stopped is None:
        return False
    try:
        return stopped() is True
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="local_agent_mesh_concurrency", stage="owner_stopped", exc=exc)
        return False


def concurrency_config(env: Any = None) -> tuple[bool, int]:
    """Return ``(enabled, max_workers)``; anything not a positive int is serial."""

    source = os.environ if env is None else env
    raw = str(source.get(CONCURRENCY_ENV, "") or "").strip()
    if not raw:
        return False, DEFAULT_MAX_WORKERS
    try:
        count = int(raw)
    except (TypeError, ValueError):
        if raw.lower() in {"on", "true", "yes"}:
            return True, DEFAULT_MAX_WORKERS
        return False, DEFAULT_MAX_WORKERS
    if count <= 0:
        return False, DEFAULT_MAX_WORKERS
    return True, min(count, MAX_WORKERS_CEILING)


def _log_gate_wait(waited: float, left: bool, label: str, ticket: int) -> None:
    """One journal line for a claim that waited long for its PC's turn (#8727).

    Counts and a dispatch id only: no PC reference, path, command or secret.
    Logging is observational, so a broken stderr never changes the outcome.
    """

    try:
        safe = re.sub(r"[^A-Za-z0-9_.:-]", "?", str(label or ""))[:64] or "-"
        print(
            "oracle-mesh-gate waited_ms=%d left=%d ticket=%d dispatch_id=%s"
            % (int(waited * 1000), 1 if left else 0, ticket, safe),
            file=sys.stderr, flush=True,
        )
    except Exception:
        pass


class _GateHandle:
    """A re-entrant-safe handle on a per-PC gate, acquired in claim order."""

    def __init__(
        self, gate: "_PcGate", ticket: int, label: str = "",
        clock: Optional[Callable[[], float]] = None,
        stopped: Optional[Callable[[], bool]] = None,
    ) -> None:
        self._gate = gate
        self._ticket = ticket
        self._label = label
        self._clock = clock or time.monotonic
        self._stopped = stopped
        self._held = False

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        del blocking, timeout
        started = self._clock()
        left = self._gate._await_turn(self._ticket, self._stopped)
        waited = self._clock() - started
        if waited > GATE_WAIT_LOG_SECONDS:
            _log_gate_wait(waited, left, self._label, self._ticket)
        if left:
            raise GateLeft(self._label)
        self._held = True
        return True

    def release(self) -> None:
        if self._held:
            self._gate._advance(self._ticket)
            self._held = False

    def __enter__(self) -> "_GateHandle":
        self.acquire()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.release()


class _PcGate:
    """One command at a time per PC, served in the order claims were stamped.

    A ticket is served when the one before it is finished or has left the line. Nothing times a
    ticket out: a job waits as long as the commands ahead of it run, and leaves only when its
    owner stops it (or its claim never reached the gate).
    """

    def __init__(self, *, check_seconds: float = GATE_CHECK_SECONDS) -> None:
        self._cond = threading.Condition()
        self._serving = 0  # per-PC tickets start at zero and are served in order
        self._left: set[int] = set()  # tickets that left the line before their turn
        self._check = check_seconds

    def handle(
        self, ticket: int, label: str = "",
        clock: Optional[Callable[[], float]] = None,
        stopped: Optional[Callable[[], bool]] = None,
    ) -> _GateHandle:
        return _GateHandle(self, ticket, label, clock, stopped)

    def _await_turn(self, ticket: int, stopped: Optional[Callable[[], bool]] = None) -> bool:
        """Wait for this ticket's turn; True when the owner took the job out of the line.

        The condition is not held while the owner is asked, so the commands ahead can finish
        and the other waiters can ask for themselves.
        """

        while True:
            with self._cond:
                if ticket <= self._serving:
                    return False
                self._cond.wait(timeout=self._check)
                if ticket <= self._serving:
                    return False
            if _owner_stopped(stopped):
                with self._cond:
                    if ticket <= self._serving:
                        return False  # its turn came while asking; the stop ends it as it runs
                    self.forfeit(ticket)
                return True

    def forfeit(self, ticket: int) -> None:
        """This ticket will never take its turn: serve the ones behind it when theirs comes."""

        with self._cond:
            if ticket >= self._serving:
                self._left.add(ticket)
                self._skip_left()
            self._cond.notify_all()

    def _skip_left(self) -> None:
        while self._serving in self._left:
            self._left.discard(self._serving)
            self._serving += 1

    def _advance(self, ticket: int) -> None:
        with self._cond:
            if ticket >= self._serving:
                self._serving = ticket + 1
                self._skip_left()
            self._cond.notify_all()


_gates_guard = threading.Lock()
_gates: dict[str, _PcGate] = {}


class _ConsoleLine:
    """One PC's MeshCentral ``runcommand`` console: one exchange at a time, in asking order.

    MeshCentral answers a ``runcommand`` that arrives while the console is busy with
    "already busy" and drops it (#52). Every console exchange of this process - a
    command, a read-only list/search page or range read, a file read's path check -
    therefore waits for its turn behind the exchanges that asked before it on the same
    PC. The turn goes in asking order, so a run of read-only pages cannot keep an earlier
    command waiting, and a command cannot keep earlier pages waiting. Nothing here is a
    time limit: a long exchange is waited for, never skipped.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._next = 0
        self._serving = 0

    def enter(self) -> None:
        with self._cond:
            ticket = self._next
            self._next += 1
            while ticket != self._serving:
                self._cond.wait()

    def leave(self) -> None:
        with self._cond:
            self._serving += 1
            self._cond.notify_all()

    def busy(self) -> bool:
        """True while an exchange holds this line or waits for it."""
        with self._cond:
            return self._next != self._serving


class _ConsoleLock:
    """A reusable ``with`` handle on one PC's console line."""

    def __init__(self, line: _ConsoleLine) -> None:
        self._line = line

    def __enter__(self) -> "_ConsoleLock":
        self._line.enter()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._line.leave()


_console_lines: dict[str, _ConsoleLine] = {}
_detached_turns: dict[str, _ConsoleLine] = {}


def console_line(node_ref: str) -> _ConsoleLock:
    """The process-wide console line of one PC, shared by every worker."""

    with _gates_guard:
        return _ConsoleLock(_console_lines.setdefault(node_ref, _ConsoleLine()))


def console_line_busy(node_ref: str) -> bool:
    """True while a command or read holds, or waits for, this PC's console line.

    A background read that has no claim of its own asks first and skips a busy PC, so it
    never queues behind a command that may run for hours.
    """

    with _gates_guard:
        line = _console_lines.get(node_ref)
    return line is not None and line.busy()


def detached_console_turn(node_ref: str) -> _ConsoleLock:
    """Queue launches and observations before they can compete for the worker lock."""
    with _gates_guard:
        return _ConsoleLock(_detached_turns.setdefault(node_ref, _ConsoleLine()))


def pc_gate(node_ref: str) -> _PcGate:
    with _gates_guard:
        return _gates.setdefault(node_ref, _PcGate())


_claims_guard = threading.Lock()
_pc_sequences: dict[str, int] = {}
_claim_tickets: dict[int, int] = {}


def _stamp_claim(dispatch: Any) -> None:
    if dispatch is None:
        return
    node = getattr(dispatch, "node_ref", "")
    with _claims_guard:
        ticket = _pc_sequences.get(node, 0)
        _pc_sequences[node] = ticket + 1
        _claim_tickets[id(dispatch)] = ticket


def _claimed_ticket(dispatch: Any) -> int:
    """The per-PC ticket stamped when this dispatch was claimed."""

    with _claims_guard:
        return _claim_tickets.pop(id(dispatch), 0)


def install_thread_hooks(executor: Any) -> None:
    """Give one worker executor its own claim stamps and per-PC gate.

    ``poll_once`` is wrapped so a claim is stamped while the global claim lock
    is still held: a dispatch claimed first is always served first on its PC.
    ``run_once`` is expected to consult ``_concurrency_gate`` around execution.

    A background claim (``pc_shell`` and friends) is never stamped (#8727):
    ``run_once`` hands it to the background manager and returns before the gate,
    so its ticket would never be served or released and the next ordinary
    command on that PC would wait behind it for good.
    Background work keeps running outside this gate exactly as before.
    """

    original_poll = executor.poll_once

    def stamped_poll_once():
        dispatch = original_poll()
        if (not getattr(dispatch, "background", False)
                and getattr(dispatch, "kind", None) != "read"
                and not getattr(dispatch, "read_only", False)):
            _stamp_claim(dispatch)
        return dispatch

    executor.poll_once = stamped_poll_once
    def execution_gate(dispatch):
        ticket = _claimed_ticket(dispatch)
        if getattr(dispatch, "kind", None) == "read" or getattr(dispatch, "read_only", False):
            return nullcontext()
        probe = getattr(executor, "_cancel_probe", None)
        return pc_gate(dispatch.node_ref).handle(
            ticket, label=getattr(dispatch, "dispatch_id", ""),
            stopped=probe(dispatch) if callable(probe) else None)

    def unused_ticket(dispatch):
        """A claim that ended before the gate took its ticket gives the turn back."""
        ticket = _claim_tickets.pop(id(dispatch), None)
        if ticket is not None:
            pc_gate(dispatch.node_ref).forfeit(ticket)

    executor._concurrency_gate = execution_gate
    executor._concurrency_unused = unused_ticket
    # Console exchanges of every kind - the read-only ones the gate above lets pass
    # included - take the PC's console line (#9124 item 4).
    executor._console_lock = console_line


def _is_channel_refusal(exc: BaseException) -> bool:
    """True for an ``OracleMeshChannelRefused`` from either copy of its module.

    The service runs as ``python -m kagent.local_agent_oracle_mesh_executor``,
    so worker 0 is built from the ``__main__`` copy of that module while this
    module imports the ``kagent.`` copy: the two classes share a name but not
    an identity, and ``isinstance`` misses the refusal worker 0 raises (#8727).
    The executor already tells its own refusals apart by class name elsewhere.
    """

    return isinstance(exc, OracleMeshChannelRefused) or any(
        cls.__name__ == "OracleMeshChannelRefused" for cls in type(exc).__mro__)


def loop_failure_line(exc: BaseException) -> str:
    """The journal line for a round that raised: the refusal line, or a class name.

    A refusal keeps its established wording. Any other exception prints its
    class only, never the message, which may carry a path or a value.
    """

    if _is_channel_refusal(exc):
        return channel_refusal_line(exc)
    return "oracle-mesh-executor round error type=%s" % type(exc).__name__


def _lane_answered(executor: Any) -> bool:
    """True when the round just finished got an answer from the lane (#9705).

    An empty answer or a claimed dispatch proves the server is up. A round this host
    skipped, or one that only resent a held result, proves nothing about the poll lane.
    """

    return getattr(executor, "last_round", None) in (ROUND_IDLE, ROUND_WORKED)


def _refusal_backoff(executor: Any, idle: float) -> RefusalBackoff:
    """The wait schedule after a refused exchange, with the executor's own ceiling (#9705)."""

    ceiling = getattr(executor, "refusal_backoff_max_seconds", REFUSAL_BACKOFF_MAX_SECONDS)
    # Anything that is not a positive number (a stand-in executor, a bad setting) is the
    # default: the schedule must never be the reason a loop stops asking.
    if isinstance(ceiling, bool) or not isinstance(ceiling, (int, float)) or not ceiling > 0:
        ceiling = REFUSAL_BACKOFF_MAX_SECONDS
    return RefusalBackoff(idle, ceiling)


def _serial_round(executor: Any, idle: float) -> None:
    """The original service loop for the flag-off path.

    Its idle cadence is unchanged, and so is its contract: an unexpected exception
    ends the service so systemd restarts it (the entrypoint tests stop this loop
    that way). Only a channel refusal is retried — from either copy of the executor
    module (#8727: the ``__main__`` copy's class was not the one caught here, so every
    refused poll ended the service). The first retry waits ``idle`` as it always did;
    consecutive refusals then wait twice as long each time up to the executor's
    ``refusal_backoff_max_seconds``, and an answered round starts the count over (#9705).
    """

    gap = IDLE_POLL_BASE_SECONDS
    idle_reported_at = None
    refusals = _refusal_backoff(executor, idle)
    while True:
        try:
            result = executor.run_once()
        except Exception as exc:
            if not _is_channel_refusal(exc):
                raise
            print(loop_failure_line(exc), file=sys.stderr)
            gap = IDLE_POLL_BASE_SECONDS
            time.sleep(refusals.next_wait())
            continue
        if _lane_answered(executor):
            refusals.reset()
        if result is None:
            if (executor.last_round == ROUND_IDLE
                    and (idle_reported_at is None
                         or time.monotonic() - idle_reported_at >= IDLE_HEARTBEAT_SECONDS)):
                print("oracle-mesh-executor poll idle", flush=True)
                idle_reported_at = time.monotonic()
            time.sleep(gap)
            gap = (IDLE_POLL_BASE_SECONDS if executor.last_round != ROUND_IDLE
                   else min(gap * 2, executor.idle_poll_max_seconds))
            continue
        gap = IDLE_POLL_BASE_SECONDS
        observations = executor.line_observations()
        print(
            f"oracle-mesh-executor result ok={result.get('ok')} "
            f"retryable={result.get('retryable', False)} "
            f"quarantined={result.get('quarantined', False)} "
            f"line_blocked_total={observations['line_blocked_total']} "
            f"line_cleared_total={observations['line_cleared_total']}",
            flush=True,
        )
        if result.get("ok") is True:
            continue
        wait = result.get("wait_seconds") if isinstance(result, dict) else None
        if not isinstance(wait, int) or isinstance(wait, bool):
            wait = idle
        time.sleep(max(1, min(wait, 300)))


def _worker_round(
    executor: Any, stop: threading.Event, idle: float, clock: Callable[[], float],
) -> None:
    """One worker's poll/execute loop; cadence matches the serial loop.

    ``stop.wait`` replaces ``time.sleep`` so a stopped worker need not finish a
    backoff before exiting. The registered clock drives the idle heartbeat so
    a test can advance time without sleeping.

    A round that raises never ends the worker (#8727): a channel refusal from
    either copy of the executor module, or any other exception, is logged and
    the worker retries: after ``idle`` the first time, then doubling up to the
    executor's ``refusal_backoff_max_seconds`` while rounds keep failing (#9705; one
    counter per worker, so sixteen workers do not all ask a restarting server every five
    seconds). A dead worker thread left its watchdog to restart the whole service 300 s
    later, cutting every PC's running work.
    """

    gap = IDLE_POLL_BASE_SECONDS
    idle_reported_at = None
    refusals = _refusal_backoff(executor, idle)
    while not stop.is_set():
        try:
            result = executor.run_once()
        except Exception as exc:
            print(loop_failure_line(exc), file=sys.stderr)
            gap = IDLE_POLL_BASE_SECONDS
            stop.wait(refusals.next_wait())
            continue
        if _lane_answered(executor):
            refusals.reset()
        if result is None:
            if (executor.last_round == ROUND_IDLE
                    and (idle_reported_at is None
                         or clock() - idle_reported_at >= IDLE_HEARTBEAT_SECONDS)):
                print("oracle-mesh-executor poll idle", flush=True)
                idle_reported_at = clock()
            stop.wait(gap)
            gap = (IDLE_POLL_BASE_SECONDS if executor.last_round != ROUND_IDLE
                   else min(gap * 2, executor.idle_poll_max_seconds))
            continue
        gap = IDLE_POLL_BASE_SECONDS
        observations = executor.line_observations()
        print(
            f"oracle-mesh-executor result ok={result.get('ok')} "
            f"retryable={result.get('retryable', False)} "
            f"quarantined={result.get('quarantined', False)} "
            f"line_blocked_total={observations['line_blocked_total']} "
            f"line_cleared_total={observations['line_cleared_total']}",
            flush=True,
        )
        if result.get("ok") is True:
            continue
        wait = result.get("wait_seconds") if isinstance(result, dict) else None
        if not isinstance(wait, int) or isinstance(wait, bool):
            wait = idle
        stop.wait(max(1, min(wait, 300)))


def _worker_kwargs(base: dict[str, Any], index: int) -> dict[str, Any]:
    """Worker 0 keeps the configured work dir; others get a private one.

    Background receipts are not claimed atomically, so two workers reading the
    same directory could submit one result twice. A private directory per
    additional worker keeps that state isolated. Worker 0 keeps the original
    directory so a pending result from a serial restart is still delivered.
    """

    if index == 0:
        return dict(base)
    kwargs = dict(base)
    work_dir = base.get("work_dir")
    if work_dir:
        kwargs["work_dir"] = os.path.join(str(work_dir), "worker-%d" % index)
    return kwargs


def short_only_seats(max_workers: int) -> int:
    """Seats kept for short jobs: a quarter, at least one, after two take long jobs."""

    if max_workers <= LONG_JOB_WORKERS_MIN:
        return 0
    reserved = max(1, max_workers // 4) if max_workers > 1 else 0
    return min(reserved, max_workers - LONG_JOB_WORKERS_MIN)


def run_concurrent(
    *,
    executor: Any,
    executor_kwargs: dict[str, Any],
    max_workers: int,
    idle: float,
    stop_event: Optional[threading.Event] = None,
    clock: Optional[Callable[[], float]] = None,
    worker_factory: Optional[Callable[[int], Any]] = None,
) -> threading.Event:
    """Start N workers and join them. ``executor`` is worker 0.

    Tests inject ``worker_factory``, ``clock`` and ``stop_event`` so no real PC
    or wall-clock wait is involved. Production builds additional workers from
    ``executor_kwargs`` and lets each own its watchdog.
    """

    if max_workers < 1:
        raise ValueError("max_workers must be positive")
    clock = clock or time.monotonic
    stop = stop_event or threading.Event()
    workers = [executor]
    if worker_factory is None:
        from .local_agent_oracle_mesh_executor import make_oracle_mesh_executor

        def worker_factory(index):  # noqa: F811 - production default
            kwargs = _worker_kwargs(executor_kwargs, index)
            # #9124: the private folder exists before a held result needs it, and a
            # result this worker executed before a restart is sent again.
            prepare_worker_dir(kwargs.get("work_dir"))
            built = make_oracle_mesh_executor(**kwargs)
            restore_held_result(built)
            built.start_channel_watchdog()
            return built

    workers.extend(worker_factory(i) for i in range(1, max_workers))
    reserved = short_only_seats(max_workers)
    for index, worker in enumerate(workers):
        worker._short_only = index >= max_workers - reserved if reserved else False
        install_thread_hooks(worker)
    # #9124: a PC's node lock, the running dispatches and the line counters are the process's.
    share_worker_state(workers)
    threads = [
        threading.Thread(
            target=_worker_round, args=(worker, stop, idle, clock),
            name="oracle-mesh-worker-%d" % index, daemon=True,
        )
        for index, worker in enumerate(workers)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return stop


def run_service_loop(
    executor: Any, executor_kwargs: dict[str, Any], *, idle: float, environ: Any = None,
) -> None:
    """Dispatch to the serial loop (flag off) or the worker pool (flag on)."""

    enabled, max_workers = concurrency_config(environ)
    # Console exchanges are counted only while the service loop runs: one journal
    # line a minute, and no change to what either loop does.
    with console_minute_reporting():
        # #9124: one worker is the serial loop itself, the default every deployment runs.
        if not enabled or max_workers <= 1:
            return _serial_round(executor, idle)
        return run_concurrent(
            executor=executor, executor_kwargs=executor_kwargs,
            max_workers=max_workers, idle=idle,
        )


__all__ = [
    "CONCURRENCY_ENV",
    "DEFAULT_MAX_WORKERS",
    "LONG_JOB_WORKERS_MIN",
    "MAX_WORKERS_CEILING",
    "concurrency_config",
    "install_thread_hooks",
    "loop_failure_line",
    "console_line",
    "console_line_busy",
    "pc_gate",
    "run_concurrent",
    "run_service_loop",
    "short_only_seats",
    "_worker_kwargs",
]
