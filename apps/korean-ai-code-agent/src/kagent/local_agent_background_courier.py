"""#9588 — a finished background job's result leaves the PC lane when the job ends.

The old path: a detached (or other background) job runs in its own watch thread, and the thread
writes the finished result to its receipt. Nothing sent that receipt to the server except the
worker's next ``run_once``. A worker busy with another foreground command, a held result being
resent, or an idle wait therefore left the job's queue row ``pending`` for as long as it stayed
busy, and a read of that job answered "running, 0 bytes" although the PC had finished.

The courier is that delivery as a thread of its own:

* the watch thread calls ``wake`` the moment the receipt is on disk, so the result goes out at
  once, whatever the worker is doing;
* it sends through a delivery lane, a copy of the executor that shares its ports and channel but
  keeps its own held result (memory, folder, backoff). A foreground result the worker holds is never
  overwritten by a background one, nor the other way round;
* a send the server did not take stays held in the lane's folder and is sent again, the same bytes,
  after the executor's own 5 -> 60 second backoff (``wait_seconds`` of the report), then the
  receipt is acknowledged. The receipt itself stays unacknowledged until then, so a restart sends
  the result again from the receipt and never runs the job again;
* results go one at a time, oldest start first; a held one is delivered before the next goes out;
* when it is on, the worker's ``run_once`` no longer reads these receipts, so one result has one
  sender. A result the worker itself still holds (restored by a restart) stays the worker's: the
  courier skips that dispatch, and the worker's resend and acknowledgement hold ``turn()``, so the
  courier never sees the receipt between the two;
* a result the server refuses for good is set aside by the executor's own policy and its receipt is
  marked, so it is not sent again; one that cannot be sent waits the longest backoff, never spins;
* a pass also runs by itself every ``COURIER_SWEEP_SECONDS``, so a result whose wake-up was lost
  (a watcher that died while writing) still leaves within that time.

``ORACLE_MESH_BACKGROUND_COURIER=off`` restores the old path exactly.
"""
from __future__ import annotations

import copy
import os
import re
import sys
import threading
import time
from typing import Any, Callable, Optional

#: Anything but one of the OFF words keeps the courier on; off is the rollback.
COURIER_ENV = "ORACLE_MESH_BACKGROUND_COURIER"
_OFF_WORDS = frozenset({"off", "0", "false", "no"})
#: The lane's held-result folder, under the worker's own work directory.
LANE_FOLDER = "courier"
#: How often a pass looks for finished receipts without being woken: the longest a result whose
#: wake-up was lost can wait. It is not a limit on any job or result.
COURIER_SWEEP_SECONDS = 10  # tier-limit-keep: 4 영수증 폴더 점검 간격(작업·결과의 시간 상한이 아님)


def courier_enabled(env: Any = None) -> bool:
    """On unless the deployment names an OFF word."""
    source = os.environ if env is None else env
    return str(source.get(COURIER_ENV, "") or "").strip().lower() not in _OFF_WORDS


class BackgroundCourier:
    """Delivers finished background results from its own thread, one at a time."""

    def __init__(
        self, executor: Any, *, clock: Callable[[], float] = time.monotonic,
        sweep: float = COURIER_SWEEP_SECONDS,
    ) -> None:
        self._executor = executor
        self._clock = clock
        self._sweep = sweep
        self._manager: Any = None
        self._lane: Any = None
        self._retry_at = 0.0
        self._skipped: set[str] = set()
        self._turn = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def wake(self) -> None:
        """A result was written: look now."""
        self._wake.set()

    def start(self, manager: Any, *, thread: bool = True) -> None:
        """Take over delivery of this manager's receipts. ``thread=False`` leaves passes to the caller."""
        self._manager = manager
        self._lane = self._delivery_lane(manager)
        try:
            if self._lane.load_pending():
                print("oracle-mesh-courier restored a held result; resending only",
                      file=sys.stderr, flush=True)
        except OSError as exc:
            print("oracle-mesh-courier pending restore refused: %s" % type(exc).__name__,
                  file=sys.stderr, flush=True)
        if thread:
            self._thread = threading.Thread(
                target=self._run, name="oracle-mesh-background-courier", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=5)  # tier-limit-keep: 4 종료 때 스레드 정리 대기(결과 전달과 무관)

    def turn(self) -> threading.Lock:
        """Held by whoever is delivering a background result: one sender at a time."""
        return self._turn

    def step(self) -> float:
        """One pass. Returns the seconds until the next one is due."""
        with self._turn:
            return self._pass()

    # ---- internals -------------------------------------------------------
    def _delivery_lane(self, manager: Any) -> Any:
        """The executor's copy with its own held result, and nothing else of its own."""
        from .local_agent_mesh_worker_state import prepare_worker_dir

        base = self._executor._pending_dir_path()
        lane = copy.copy(self._executor)
        lane._background_jobs = manager
        lane._pending = None
        lane._pending_body = None
        lane._rejections = 0
        lane._transients = 0
        lane._pending_dir = os.path.join(base, LANE_FOLDER) if base else None
        prepare_worker_dir(lane._pending_dir)
        return lane

    def _pass(self) -> float:
        lane = self._lane
        sent: set[str] = set()  # one send per result in a pass, whatever the receipt says afterwards
        while True:
            if lane._pending is None:
                found = self._next_finished(sent)
                if found is None:
                    return self._sweep
                dispatch, outcome = found
                sent.add(dispatch.dispatch_id)
                report = lane.submit(dispatch, outcome)
            else:
                waited = self._retry_at - self._clock()
                if waited > 0:
                    return waited
                dispatch = lane._pending[0]
                report = lane.resend_pending_result()
            lane._ack_background_delivery(dispatch, report)
            self._journal(dispatch, report)
            if lane._pending is not None:
                wait = self._held_wait(report)
                self._retry_at = self._clock() + wait
                return wait

    def _next_finished(self, sent: set[str]) -> Optional[tuple[Any, Any]]:
        executor = self._executor
        held = executor._pending
        worker_holds = held[0].dispatch_id if held is not None else None
        for record, body in self._manager.pending_results():
            job = record.get("job_id")
            if job == worker_holds or job in self._skipped or job in sent:
                continue
            try:
                return executor._background_result(record, body)
            except Exception as exc:
                self._skipped.add(job)
                print("oracle-mesh-courier unreadable receipt skipped error=%s" % type(exc).__name__,
                      file=sys.stderr, flush=True)
        return None

    @staticmethod
    def _held_wait(report: Any) -> float:
        """The wait the executor named for this result; the longest backoff when it named none."""
        wait = report.get("wait_seconds") if isinstance(report, dict) else None
        if isinstance(wait, int) and not isinstance(wait, bool) and wait > 0:
            return wait
        from .local_agent_oracle_mesh_executor import _BACKOFF_MAX_SECONDS

        return _BACKOFF_MAX_SECONDS

    @staticmethod
    def _journal(dispatch: Any, report: Any) -> None:
        """One line per attempt: counts and a dispatch id, never a path, a command or a body."""
        try:
            safe = re.sub(r"[^A-Za-z0-9_.:-]", "?", str(getattr(dispatch, "dispatch_id", "")))[:64] or "-"  # tier-limit-keep: 4 저널 한 줄에 싣는 id 길이(결과·시간 상한이 아님)
            report = report if isinstance(report, dict) else {}
            print("oracle-mesh-courier result ok=%s retryable=%s quarantined=%s dispatch_id=%s" % (
                report.get("ok"), report.get("retryable", False), report.get("quarantined", False), safe),
                flush=True)
        except Exception:
            pass

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                delay = self.step()
            except Exception as exc:
                # A failed pass never ends the courier; the next one is a sweep away.
                print("oracle-mesh-courier pass failed error=%s" % type(exc).__name__,
                      file=sys.stderr, flush=True)
                self._retry_at = self._clock() + self._sweep
                delay = self._sweep
            self._pause(delay)

    def _pause(self, delay: float) -> None:
        """Wait for a wake-up, for at most ``delay`` seconds."""
        self._wake.wait(delay)
        self._wake.clear()


__all__ = ["COURIER_ENV", "COURIER_SWEEP_SECONDS", "BackgroundCourier", "courier_enabled"]
