"""#9124 - a job waiting for its PC's turn is never dropped by time; its owner decides.

The per-PC gate used to skip a ticket after 300 s. It no longer does: a claimed job waits as long
as the commands ahead of it run, the owner can keep waiting, or stop it and take it out of the
line while it is still waiting (an unclaimed job is removed by the stop itself, on the server). No
real PC, MeshCentral server, queue or long wait is used: fakes, tiny check intervals and events.
No test imports another test.
"""
from __future__ import annotations

import contextlib
import io
import threading
import time
import types
import unittest

import kagent.local_agent_mesh_concurrency as concurrency
from kagent.local_agent_gate_left import GateLeft
from kagent.local_agent_mesh_concurrency import _PcGate, install_thread_hooks
from kagent.local_agent_oracle_mesh_executor import (
    CANCEL_PATH,
    POLL_PATH,
    RESULT_PATH,
    OracleMeshExecutionOutcome,
    OracleMeshExecutor,
)

SECRET = "deployment-channel-secret-value-9124"
CHAT = "http://127.0.0.1:8798"
EDGE = "com2-edge-proof-secret-" + "e" * 32


def _wait_until(predicate, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class GateWaitsTests(unittest.TestCase):
    def test_a_ticket_is_not_skipped_however_long_the_one_ahead_takes(self):
        gate = _PcGate(check_seconds=0.005)
        entered = threading.Event()

        def waiter():
            with gate.handle(1):
                entered.set()

        thread = threading.Thread(target=waiter, daemon=True)
        thread.start()
        # Dozens of check intervals pass with ticket 0 still running.
        self.assertFalse(entered.wait(0.4), "the waiting ticket was skipped by time")
        gate._advance(0)
        self.assertTrue(entered.wait(5))
        thread.join(5)

    def test_the_owner_stopping_a_waiting_job_takes_it_out_of_the_line(self):
        gate = _PcGate(check_seconds=0.005)
        stop = threading.Event()
        left = []
        entered_after = threading.Event()

        def stopped_waiter():
            try:
                with gate.handle(1, stopped=stop.is_set):
                    left.append(False)
            except GateLeft:
                left.append(True)

        def behind():
            with gate.handle(2):
                entered_after.set()

        for target in (stopped_waiter, behind):
            threading.Thread(target=target, daemon=True).start()
        self.assertFalse(entered_after.wait(0.2))
        stop.set()
        self.assertTrue(_wait_until(lambda: left == [True]), "the stopped job stayed in the line")
        self.assertFalse(entered_after.is_set(), "the job behind ran before the one ahead finished")
        gate._advance(0)
        self.assertTrue(entered_after.wait(5), "the job behind waited for a ticket that left")

    def test_a_job_whose_turn_comes_while_it_is_asked_runs(self):
        gate = _PcGate(check_seconds=0.005)

        def asked():
            gate._advance(0)  # the command ahead finishes during the question
            return True

        with gate.handle(1, stopped=asked):
            pass  # no GateLeft: it has its turn, and the stop ends it as it runs

    def test_the_owner_is_asked_without_holding_the_line(self):
        gate = _PcGate(check_seconds=0.005)
        asked, release = threading.Event(), threading.Event()

        def slow_question():
            asked.set()
            release.wait(5)
            return False

        thread = threading.Thread(
            target=lambda: gate.handle(1, stopped=slow_question).acquire(), daemon=True)
        thread.start()
        self.assertTrue(asked.wait(5))
        done = threading.Event()
        threading.Thread(target=lambda: (gate._advance(0), done.set()), daemon=True).start()
        self.assertTrue(done.wait(5), "finishing a command was blocked by another job's question")
        release.set()
        thread.join(5)

    def test_a_ticket_that_never_reached_the_gate_gives_the_turn_back(self):
        node = "node-9124-unused"
        self.addCleanup(lambda: concurrency._gates.pop(node, None))
        concurrency._gates[node] = _PcGate(check_seconds=0.005)

        class _Poll:
            def __init__(self, claims):
                self.claims = claims

            def poll_once(self):
                return self.claims.pop(0)

        first = types.SimpleNamespace(node_ref=node, dispatch_id="dsp-first", background=False)
        second = types.SimpleNamespace(node_ref=node, dispatch_id="dsp-second", background=False)
        executor = _Poll([first, second])
        install_thread_hooks(executor)
        executor.poll_once()
        executor.poll_once()
        executor._concurrency_unused(first)  # the claim ended before the gate took ticket 0
        entered = threading.Event()

        def run_second():
            with executor._concurrency_gate(second):
                entered.set()

        threading.Thread(target=run_second, daemon=True).start()
        self.assertTrue(entered.wait(5), "the second claim waits behind a turn nobody will take")
        concurrency._pc_sequences.pop(node, None)


class _Never:
    def read_bytes(self, *, node_ref, file_path, timeout_seconds=60, max_bytes=1_048_576):
        raise AssertionError("execute is replaced in these tests")


def _executor():
    return OracleMeshExecutor(chat_origin=CHAT, channel_secret=SECRET, edge_secret=EDGE, read_port=_Never())


def _dispatch(ident, node):
    return {"dispatch_id": ident, "nonce": "n" * 32, "node_ref": node, "file_path": "C:/synthetic/a.txt",
            "command_id": "cmd-" + ident, "run_id": "run-" + ident, "kind": "command", "command_text": "hostname"}


class _Line(unittest.TestCase):
    def setUp(self):
        self.node = "node-9124-" + self.id().rsplit(".", 1)[-1]
        concurrency._gates[self.node] = _PcGate(check_seconds=0.005)
        self.addCleanup(self._forget)
        self.results = []
        self.stopped = set()

    def _forget(self):
        concurrency._gates.pop(self.node, None)
        concurrency._pc_sequences.pop(self.node, None)

    def worker(self, ident, execute):
        executor = _executor()
        install_thread_hooks(executor)
        executor.execute = execute
        sent = []

        def transport(path, payload):
            if path == POLL_PATH:
                return 200, {"ok": True, "dispatch": _dispatch(ident, self.node) if not sent else None}
            if path == CANCEL_PATH:
                return 200, {"ok": True, "cancelled": payload.get("dispatch_id") in self.stopped}
            if path == RESULT_PATH:
                self.results.append((payload.get("dispatch_id", ident), payload))
            sent.append(path)
            return 200, {"ok": True, "accepted": True}

        executor._transport = transport
        return executor


class RealExecutorTests(_Line):
    def test_a_job_stopped_while_it_waits_for_its_turn_is_answered_cancelled_and_never_runs(self):
        hold, ran = threading.Event(), []

        def long_command(dispatch):
            ran.append(dispatch.dispatch_id)
            hold.wait(30)
            return OracleMeshExecutionOutcome(termination="exited", exit_code=0, body=b"ok")

        def must_not_run(dispatch):
            ran.append(dispatch.dispatch_id)
            return OracleMeshExecutionOutcome(termination="exited", exit_code=0, body=b"late")

        first = self.worker("dsp-first", long_command)
        second = self.worker("dsp-second", must_not_run)
        reports = {}
        with contextlib.redirect_stderr(io.StringIO()):
            t1 = threading.Thread(target=lambda: reports.update(first=first.run_once()), daemon=True)
            t1.start()
            self.assertTrue(_wait_until(lambda: ran == ["dsp-first"]))
            t2 = threading.Thread(target=lambda: reports.update(second=second.run_once()), daemon=True)
            t2.start()
            time.sleep(0.3)
            self.assertTrue(t2.is_alive(), "the second command is waiting for its turn")
            self.stopped.add("dsp-second")  # the owner presses stop on the waiting job
            self.assertTrue(_wait_until(lambda: not t2.is_alive()), "a stopped waiting job stayed in the line")
            self.assertTrue(t1.is_alive(), "the running command was disturbed")
            hold.set()
            t1.join(5)
        self.assertEqual(ran, ["dsp-first"], "the stopped job ran")
        answers = {ident: payload for ident, payload in self.results}
        self.assertEqual(answers["dsp-second"]["termination"], "cancelled")
        self.assertIsNone(answers["dsp-second"].get("exit_code"))
        self.assertEqual(answers["dsp-first"]["termination"], "exited")

    def test_a_job_nobody_stops_keeps_waiting_and_then_runs(self):
        hold, ran = threading.Event(), []

        def command(dispatch):
            ran.append(dispatch.dispatch_id)
            if dispatch.dispatch_id == "dsp-first":
                hold.wait(30)
            return OracleMeshExecutionOutcome(termination="exited", exit_code=0, body=b"ok")

        first, second = self.worker("dsp-first", command), self.worker("dsp-second", command)
        with contextlib.redirect_stderr(io.StringIO()):
            t1 = threading.Thread(target=first.run_once, daemon=True)
            t1.start()
            self.assertTrue(_wait_until(lambda: ran == ["dsp-first"]))
            t2 = threading.Thread(target=second.run_once, daemon=True)
            t2.start()
            time.sleep(0.5)
            self.assertEqual(ran, ["dsp-first"])
            self.assertTrue(t2.is_alive())
            hold.set()
            t1.join(5)
            t2.join(5)
        self.assertEqual(ran, ["dsp-first", "dsp-second"])

    def test_a_round_that_fails_before_the_gate_does_not_wedge_the_next_job(self):
        ran = []

        def command(dispatch):
            ran.append(dispatch.dispatch_id)
            return OracleMeshExecutionOutcome(termination="exited", exit_code=0, body=b"ok")

        broken, next_job = self.worker("dsp-broken", command), self.worker("dsp-next", command)

        def explode(_dispatch):
            raise RuntimeError("the round died before its turn")

        broken.start_lease_renewal = explode
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):
                broken.run_once()
            thread = threading.Thread(target=next_job.run_once, daemon=True)
            thread.start()
            thread.join(10)
        self.assertFalse(thread.is_alive(), "the next job waits behind a job that never ran")
        self.assertEqual(ran, ["dsp-next"])


if __name__ == "__main__":
    unittest.main()
