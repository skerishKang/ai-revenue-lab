"""#9124 — different PCs run at the same time; one PC runs one command at a time.

Real ``OracleMeshExecutor`` workers run the real claim, gate and console path of the
opt-in worker pool. Only the two network edges are fakes: the queue (the executor's
transport) and the MeshCentral command port. The fake port turns a second exchange
away with "already busy" while a PC's console is in use, as MeshCentral does, so an
overlap shows up as data instead of a race. No real PC, server or long wait is used.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

import kagent.local_agent_mesh_concurrency as concurrency
import kagent.local_agent_oracle_mesh_executor as executor_module
from kagent.local_agent_mesh_concurrency import (
    CONCURRENCY_ENV, run_concurrent, run_service_loop, short_only_seats)
from kagent.local_agent_mesh_failover import ACTIVE_ORACLE
from kagent.local_agent_mesh_failover_wiring import configured_claim_gate
from kagent.local_agent_meshcentral_command_port import MeshCentralCommandOutcome
from kagent.local_agent_oracle_mesh_executor import (
    POLL_PATH, RESULT_PATH, OracleMeshDispatch, OracleMeshExecutor)
from kagent.local_agent_queue_failover import UNCONFIRMED_MUTATION

SECRET = "deployment-channel-secret-value-9124-pool"
CHAT = "https://chat.example.invalid"
WAIT = 10.0  # an upper bound for a wait that ends on its own event
BUSY = b"already busy"


def _until(predicate, timeout=WAIT):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat()


class _Queue:
    """The claim queue: hands each scripted dispatch out once and keeps the results.

    ``one_per_pc`` is the server's claim slot: no second command for a PC while one
    is active there. A short-only poll is answered with short (read-only) work only.
    """

    def __init__(self, dispatches, *, one_per_pc=False):
        self._lock = threading.Lock()
        self._waiting = list(dispatches)
        self._one_per_pc = one_per_pc
        self._active = set()
        self.claimed, self.results, self.polls = [], {}, 0

    def transport(self, path, payload, *, short_only=False):
        with self._lock:
            if path == POLL_PATH:
                self.polls += 1
                for index, item in enumerate(self._waiting):
                    if self._one_per_pc and item["node_ref"] in self._active:
                        continue
                    if short_only and not item.get("read_only"):
                        continue
                    self._waiting.pop(index)
                    self._active.add(item["node_ref"])
                    self.claimed.append(item["dispatch_id"])
                    return 200, {"ok": True, "dispatch": item}
                return 200, {"ok": True, "dispatch": None}
            if path == RESULT_PATH:
                self.results[payload["dispatch_id"]] = payload
                self._active.discard(payload["node_ref"])
                return 200, {"ok": True, "accepted": True}
            return 200, {"ok": True}

    def done(self, count):
        with self._lock:
            return len(self.results) >= count


class _Consoles:
    """MeshCentral's side: one runcommand console per PC, a second one is turned away."""

    def __init__(self, *, hold=(), together=0, line_blocked=0):
        self._lock = threading.Lock()
        self._busy = set()
        self._hold = set(hold)
        self._together = threading.Barrier(together) if together else None
        self._line_blocked = line_blocked
        self.release = threading.Event()
        self.events, self.refused = [], []

    def run(self, node_ref, command):
        with self._lock:
            if node_ref in self._busy:
                self.refused.append(command)
                return MeshCentralCommandOutcome(termination="no_reply", exit_code=None, output=BUSY)
            self._busy.add(node_ref)
            self.events.append(("start", command))
        try:
            if self._together is not None and not self._together.broken:
                with contextlib.suppress(threading.BrokenBarrierError):
                    self._together.wait(WAIT)
            if node_ref in self._hold:
                self.release.wait(WAIT)
            else:
                time.sleep(0.05)
        finally:
            with self._lock:
                self._busy.discard(node_ref)
                self.events.append(("end", command))
        return MeshCentralCommandOutcome(
            termination="exited", exit_code=0, output=b"done\n",
            line_blocked=self._line_blocked, line_cleared=self._line_blocked)

    def snapshot(self):
        with self._lock:
            return list(self.events)

    def port(self):
        consoles = self

        class _Port:
            def run_command(self, *, node_ref, command, timeout_seconds, phase_observer=None,
                            cancel_probe=None, dispatch_id=None, keep_dispatch_ids=(),
                            line_guard=None):
                return consoles.run(node_ref, command)

        return _Port()


class _NoReads:
    def read_bytes(self, *, node_ref, file_path, timeout_seconds=60, max_bytes=None):
        raise AssertionError("these tests run commands only")


def _worker(queue, consoles, **kwargs):
    worker = OracleMeshExecutor(
        chat_origin=CHAT, channel_secret=SECRET, read_port=_NoReads(),
        command_port=consoles.port(), idle_poll_max_seconds=1, **kwargs)
    # The pool sets _short_only after the worker is built; the queue reads it per poll.
    worker._transport = lambda path, payload: queue.transport(
        path, payload, short_only=getattr(worker, "_short_only", False))
    worker.start_lease_renewal = lambda dispatch: threading.Event()
    return worker


def _command(node, ident, **extra):
    item = {"dispatch_id": ident, "nonce": "n" * 32, "node_ref": node, "file_path": "command",
            "command_id": "cmd-" + ident, "run_id": "run-" + ident, "kind": "command",
            "command_text": "echo " + ident}
    item.update(extra)
    return item


def _pool_threads():
    return {t for t in threading.enumerate() if t.name.startswith("oracle-mesh-worker-")}


class _PoolCase(unittest.TestCase):
    """PC names are unique per test and the process-wide registries are cleaned."""

    def setUp(self):
        tag = self.id().rsplit(".", 1)[-1][-24:]
        self.pcs = ["pc-%s-%s" % (letter, tag) for letter in "abc"]
        self.addCleanup(self._forget)

    def _forget(self):
        with concurrency._gates_guard:
            for pc in self.pcs:
                concurrency._gates.pop(pc, None)
                concurrency._console_lines.pop(pc, None)
                concurrency._detached_turns.pop(pc, None)
        with concurrency._claims_guard:
            for pc in self.pcs:
                concurrency._pc_sequences.pop(pc, None)

    @contextlib.contextmanager
    def pool(self, workers, consoles=None, stop=None):
        stop = stop or threading.Event()
        others = {index: worker for index, worker in enumerate(workers) if index}
        thread = threading.Thread(target=run_concurrent, daemon=True, kwargs=dict(
            executor=workers[0], executor_kwargs={}, max_workers=len(workers), idle=0.05,
            stop_event=stop, worker_factory=lambda index: others[index]))
        journal = io.StringIO()
        with contextlib.redirect_stdout(journal), contextlib.redirect_stderr(journal):
            thread.start()
            try:
                yield thread
            finally:
                stop.set()
                if consoles is not None:
                    consoles.release.set()
                thread.join(WAIT)
        self.assertFalse(thread.is_alive(), "the pool did not stop")


class OneWorkerIsTheSerialLoopTests(unittest.TestCase):
    def test_unset_zero_and_one_run_the_serial_loop_and_start_no_pool(self):
        for environ in ({}, {CONCURRENCY_ENV: "0"}, {CONCURRENCY_ENV: "1"},
                        {CONCURRENCY_ENV: "-2"}, {CONCURRENCY_ENV: "word"}):
            with self.subTest(environ=environ):
                executor, rounds = object(), []
                with mock.patch.object(concurrency, "_serial_round",
                                       lambda e, idle: rounds.append((e, idle))), \
                        mock.patch.object(concurrency, "run_concurrent",
                                          side_effect=AssertionError("pool started")):
                    run_service_loop(executor, {}, idle=7, environ=environ)
                self.assertEqual(rounds, [(executor, 7)])

    def test_two_or_more_start_that_many_workers_within_the_existing_ceiling(self):
        for raw, count in (("2", 2), ("3", 3), ("on", 16), ("99", 16)):
            with self.subTest(raw=raw):
                started = []
                with mock.patch.object(concurrency, "_serial_round",
                                       side_effect=AssertionError("serial loop")), \
                        mock.patch.object(concurrency, "run_concurrent",
                                          lambda **kw: started.append(kw["max_workers"])):
                    run_service_loop(object(), {}, idle=1, environ={CONCURRENCY_ENV: raw})
                self.assertEqual(started, [count])

    def test_the_serial_executor_keeps_its_own_lock_line_and_counters(self):
        executor = OracleMeshExecutor(chat_origin=CHAT, channel_secret=SECRET,
                                      read_port=_NoReads())
        with mock.patch.object(concurrency, "_serial_round", lambda e, idle: None), \
                mock.patch.object(concurrency, "run_concurrent",
                                  side_effect=AssertionError("pool started")):
            run_service_loop(executor, {}, idle=1, environ={CONCURRENCY_ENV: "1"})
        for name in ("_concurrency_gate", "_console_lock", "_node_execution_lock",
                     "active_dispatch_ids", "line_observations"):
            self.assertNotIn(name, vars(executor), name)


class ShortSeatTests(unittest.TestCase):
    def test_two_workers_both_take_long_jobs_and_larger_pools_keep_their_seats(self):
        self.assertEqual([short_only_seats(n) for n in (1, 2, 3, 4, 8, 16)],
                         [0, 0, 1, 1, 2, 4])

    def test_the_pool_marks_short_seats_from_the_end(self):
        class _Idle:
            last_round, idle_poll_max_seconds = "idle", 1

            def poll_once(self):
                return None

            def run_once(self):
                return None

        for count, expected in ((2, [False, False]), (3, [False, False, True])):
            workers = [_Idle() for _ in range(count)]
            stop = threading.Event()
            stop.set()
            run_concurrent(executor=workers[0], executor_kwargs={}, max_workers=count,
                           idle=0.01, stop_event=stop, worker_factory=lambda i: workers[i])
            self.assertEqual([worker._short_only for worker in workers], expected)


class DifferentPcsTests(_PoolCase):
    def test_two_workers_run_two_pcs_long_commands_at_the_same_time(self):
        queue = _Queue([_command(self.pcs[0], "long-a"), _command(self.pcs[1], "long-b")])
        consoles = _Consoles(hold=self.pcs[:2])
        workers = [_worker(queue, consoles), _worker(queue, consoles)]
        with self.pool(workers, consoles):
            both = _until(lambda: len(consoles.snapshot()) >= 2)
            during = consoles.snapshot()
            consoles.release.set()
            done = _until(lambda: queue.done(2))
        self.assertTrue(both, during)
        self.assertEqual(sorted(during), [("start", "echo long-a"), ("start", "echo long-b")],
                         "one PC's long command waited for the other's")
        self.assertTrue(done, queue.results)
        self.assertEqual(consoles.refused, [])
        self.assertEqual({r["termination"] for r in queue.results.values()}, {"exited"})


class SamePcTests(_PoolCase):
    def _two_on_one_pc(self, *, one_per_pc):
        pc = self.pcs[0]
        queue = _Queue([_command(pc, "first"), _command(pc, "second")], one_per_pc=one_per_pc)
        consoles = _Consoles()
        workers = [_worker(queue, consoles), _worker(queue, consoles)]
        with self.pool(workers, consoles):
            done = _until(lambda: queue.done(2))
        self.assertTrue(done, queue.results)
        return queue, consoles

    def test_the_fake_console_turns_an_overlap_away(self):
        consoles = _Consoles(hold=[self.pcs[0]])
        holder = threading.Thread(target=consoles.run, args=(self.pcs[0], "held"))
        holder.start()
        self.assertTrue(_until(lambda: consoles.snapshot()))
        self.assertEqual(consoles.run(self.pcs[0], "second").output, BUSY)
        consoles.release.set()
        holder.join(WAIT)
        self.assertEqual(consoles.refused, ["second"])

    def test_with_the_server_slot_one_pc_runs_its_commands_in_claim_order(self):
        queue, consoles = self._two_on_one_pc(one_per_pc=True)
        self.assertEqual(queue.claimed, ["first", "second"])
        self.assertEqual(consoles.snapshot(), [
            ("start", "echo first"), ("end", "echo first"),
            ("start", "echo second"), ("end", "echo second")])
        self.assertEqual(consoles.refused, [])

    def test_two_claims_on_one_pc_at_once_never_overlap_on_its_console(self):
        queue, consoles = self._two_on_one_pc(one_per_pc=False)
        events = consoles.snapshot()
        self.assertEqual([kind for kind, _command in events], ["start", "end", "start", "end"])
        self.assertEqual(events[0][1], events[1][1])
        self.assertEqual(consoles.refused, [], "a second exchange reached a busy console")
        self.assertEqual({r["termination"] for r in queue.results.values()}, {"exited"})


class StandbyGateTests(_PoolCase):
    def test_a_refusing_claim_gate_lets_no_worker_claim(self):
        asked, lock = [], threading.Lock()

        def gate():
            with lock:
                asked.append(1)
            return False

        queue = _Queue([_command(self.pcs[0], "never")])
        consoles = _Consoles()
        workers = [_worker(queue, consoles, claim_gate=gate) for _ in range(3)]
        with self.pool(workers, consoles):
            self.assertTrue(_until(lambda: len(asked) >= 3))
        self.assertEqual(queue.polls, 0)
        self.assertEqual(consoles.snapshot(), [])

    def _state(self, directory, **fields):
        now = time.time()
        state = {"schema": "padiem_mesh_failover/v1", "active_target": ACTIVE_ORACLE,
                 "route_target": ACTIVE_ORACLE, "local_target": ACTIVE_ORACLE,
                 "local_can_execute": True, "epoch": 4, "epoch_changed_at": now - 30, "ts": now}
        state.update(fields)
        path = os.path.join(directory, "decision.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(state, handle)
        return path

    def test_a_claim_from_before_the_epoch_runs_on_no_worker(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as directory:
            env = {"PADIEM_MESH_FAILOVER_WIRING": "1", "MESH_FAILOVER_LOCAL_TARGET": ACTIVE_ORACLE,
                   "MESH_FAILOVER_STATE_PATH": self._state(directory)}
            queue = _Queue([
                _command(self.pcs[0], "old-a", created_at=_iso(now - 120)),
                _command(self.pcs[1], "old-b", created_at=_iso(now - 120)),
                _command(self.pcs[2], "new-c", created_at=_iso(now - 5)),
            ])
            consoles = _Consoles()
            workers = [_worker(queue, consoles), _worker(queue, consoles)]
            with mock.patch.dict(os.environ, env), self.pool(workers, consoles):
                done = _until(lambda: queue.done(3))
        self.assertTrue(done, queue.results)
        self.assertEqual(consoles.snapshot(), [("start", "echo new-c"), ("end", "echo new-c")])
        for ident in ("old-a", "old-b"):
            result = queue.results[ident]
            self.assertEqual((result["termination"], result["exit_code"]), ("no_reply", None))
            self.assertEqual(result["content_utf8"], UNCONFIRMED_MUTATION)
        self.assertEqual(queue.results["new-c"]["termination"], "exited")

    def test_every_worker_asks_one_gate_whose_epoch_never_goes_back(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self._state(directory, epoch=5)
            gate = configured_claim_gate({
                "PADIEM_MESH_FAILOVER_WIRING": "1", "MESH_FAILOVER_LOCAL_TARGET": ACTIVE_ORACLE,
                "MESH_FAILOVER_STATE_PATH": path})
            queue, consoles = _Queue([]), _Consoles()
            first, second = (_worker(queue, consoles, claim_gate=gate) for _ in range(2))
            stop = threading.Event()
            stop.set()
            run_concurrent(executor=first, executor_kwargs={}, max_workers=2, idle=0.01,
                           stop_event=stop, worker_factory=lambda index: second)
            self.assertIs(first._claim_gate, second._claim_gate)
            self.assertTrue(first._claim_gate())
            self._state(directory, epoch=4)
            self.assertFalse(second._claim_gate(), "a lower epoch was accepted by another worker")
            self._state(directory, epoch=5)
            self.assertTrue(second._claim_gate())


class StopTests(_PoolCase):
    def test_stop_ends_every_worker_and_the_running_command_is_finished_and_submitted(self):
        before = _pool_threads()
        queue = _Queue([_command(self.pcs[0], "running")])
        consoles = _Consoles(hold=[self.pcs[0]])
        workers = [_worker(queue, consoles) for _ in range(3)]
        stop = threading.Event()
        with self.pool(workers, consoles, stop=stop) as pool_thread:
            self.assertTrue(_until(lambda: consoles.snapshot()))
            stop.set()
            # The idle workers leave at once; the one inside the command stays.
            self.assertTrue(_until(lambda: len(_pool_threads() - before) == 1))
            self.assertNotIn("running", queue.results)
            consoles.release.set()
            pool_thread.join(WAIT)
        self.assertEqual(_pool_threads() - before, set())
        self.assertEqual(queue.results["running"]["termination"], "exited")


class SharedStateTests(_PoolCase):
    def _shared(self, count):
        queue, consoles = _Queue([]), _Consoles()
        workers = [_worker(queue, consoles) for _ in range(count)]
        stop = threading.Event()
        stop.set()
        run_concurrent(executor=workers[0], executor_kwargs={}, max_workers=count, idle=0.01,
                       stop_event=stop, worker_factory=lambda index: workers[index])
        return workers

    def _dispatch(self, node, ident, **extra):
        return OracleMeshDispatch(dispatch_id=ident, nonce="n" * 32, node_ref=node,
                                  file_path="command", command_id="c-" + ident,
                                  run_id="r-" + ident, kind="command",
                                  command_text="echo " + ident, **extra)

    def test_running_dispatches_and_the_node_lock_are_the_processs(self):
        first, second = self._shared(2)
        first._mark_active(self._dispatch(self.pcs[0], "on-first"))
        second._mark_active(self._dispatch(self.pcs[0], "bg-on-second", background=True))
        for worker in (first, second):
            self.assertEqual(set(worker.active_dispatch_ids()), {"on-first", "bg-on-second"})
        same = self._dispatch(self.pcs[0], "x")
        self.assertIs(first._node_execution_lock(same), second._node_execution_lock(same))
        self.assertIsNot(first._node_execution_lock(same),
                         second._node_execution_lock(self._dispatch(self.pcs[1], "y")))

    def test_line_counters_count_every_workers_commands(self):
        # Short (read-only) commands, so the short seat of a three-worker pool takes one too.
        queue = _Queue([_command(pc, "%s-%d" % (pc, n), read_only=True)
                        for n in (1, 2) for pc in self.pcs])
        consoles = _Consoles(together=3, line_blocked=1)
        workers = [_worker(queue, consoles) for _ in range(3)]
        with self.pool(workers, consoles):
            done = _until(lambda: queue.done(6))
        self.assertTrue(done, queue.results)
        self.assertTrue(all(worker._line_blocked for worker in workers),
                        "every worker ran a command")
        self.assertEqual(sum(worker._line_blocked for worker in workers), 6)
        for worker in workers:
            self.assertEqual(worker.line_observations(),
                             {"line_blocked_total": 6, "line_cleared_total": 6})
            self.assertEqual(worker._with_line_observations({"ok": True})["line_blocked_total"], 6)

    def test_a_production_worker_gets_its_folder_and_sends_its_held_result_again(self):
        built = []

        class _Built:
            last_round, idle_poll_max_seconds = "idle", 1

            def __init__(self, **kwargs):
                self.kwargs, self.restored, self.watched = kwargs, 0, 0
                self.folder_existed = os.path.isdir(kwargs.get("work_dir") or "")
                built.append(self)

            def load_pending(self):
                self.restored += 1
                return True

            def start_channel_watchdog(self):
                self.watched += 1

            def poll_once(self):
                return None

            def run_once(self):
                return None

        journal = io.StringIO()
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.object(executor_module, "make_oracle_mesh_executor", _Built), \
                contextlib.redirect_stderr(journal):
            stop = threading.Event()
            stop.set()
            run_concurrent(executor=_Built(work_dir=root), executor_kwargs={"work_dir": root},
                           max_workers=3, idle=0.01, stop_event=stop)
        extra = built[1:]
        self.assertEqual([w.kwargs["work_dir"] for w in extra],
                         [os.path.join(root, "worker-1"), os.path.join(root, "worker-2")])
        self.assertEqual([(w.folder_existed, w.restored, w.watched) for w in extra],
                         [(True, 1, 1), (True, 1, 1)])
        self.assertEqual(built[0].restored, 0, "worker 0 is restored by main, as before")
        self.assertEqual(journal.getvalue().count(
            "oracle-mesh-executor restored a held result; resending only"), 2)


if __name__ == "__main__":
    unittest.main()
