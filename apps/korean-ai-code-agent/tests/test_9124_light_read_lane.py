"""#9124 item 4 - every console exchange of a PC takes its turn; independent reads do not wait.

MeshCentral drops a ``runcommand`` that arrives while the console is busy (#52). Every
exchange on that console - a command, a read-only list/search page or range read, a
file read's path check - waits for its turn on the PC, in asking order. What never
uses the console does not wait: the file read's download (the independent file channel)
and a read that has no path check to run. No real PC, MeshCentral server or queue is
used: fakes, real line objects and bounded thread joins.
"""
from __future__ import annotations

import base64
import json
import threading
import time
import types
import unittest
from contextlib import nullcontext
from unittest.mock import patch

import kagent.local_agent_mesh_concurrency as concurrency
from kagent.local_agent_mesh_concurrency import console_line, install_thread_hooks
from kagent.local_agent_meshcentral_command_port import MeshCentralCommandOutcome
from kagent import local_agent_meshcentral_detached as detached
from kagent.local_agent_oracle_background_shell import _Stacked, run_dispatch_command

WAIT = 5.0  # every blocking wait in this file ends by this bound


class _NodeCase(unittest.TestCase):
    def setUp(self):
        self.node = "node-9124-4-%s" % self.id().rsplit(".", 1)[-1]
        self.addCleanup(self._forget)

    def _forget(self):
        with concurrency._gates_guard:
            for registry in (concurrency._console_lines, concurrency._detached_turns, concurrency._gates):
                for key in [k for k in registry if k.startswith(self.node)]:
                    registry.pop(key)
        with concurrency._claims_guard:
            concurrency._pc_sequences.pop(self.node, None)


class ConsoleLineTests(_NodeCase):
    def test_a_detached_launch_waiting_on_this_pc_goes_before_the_next_status(self):
        probe_entered, release_probe, launch_queued = (threading.Event() for _ in range(3))
        events, results = [], {}
        same_worker_lock = threading.Lock()
        now = 1_000
        last_running_at = None
        timed_out = MeshCentralCommandOutcome("timed_out", None, b"")
        running = MeshCentralCommandOutcome("no_exit_code", None, b"PADIEM_DETACHED:running\n")
        # The first running reply is within five minutes, then a full window passes without a reply.
        observer_replies = iter([timed_out] * 20 + [running] + [timed_out] * 22)

        def sleep(seconds):
            nonlocal now
            now += seconds

        def run_command(*, timeout_seconds, deliver_as_file=False, **options):
            nonlocal now, last_running_at
            name = threading.current_thread().name
            events.append((name, "launch" if deliver_as_file else "probe"))
            if deliver_as_file:
                self.assertIsNone(timeout_seconds)
                return MeshCentralCommandOutcome("no_exit_code", None, b"PADIEM_DETACHED:started\n")
            self.assertEqual(timeout_seconds, 12)
            self.assertIs(options["reap_idle_on_timeout"], False)
            if name == "waiting-launch":
                return MeshCentralCommandOutcome("no_exit_code", None, b"PADIEM_DETACHED:missing\n")
            if not probe_entered.is_set():
                probe_entered.set()
                self.assertTrue(release_probe.wait(WAIT))
            reply = next(observer_replies)
            if reply is timed_out:
                now += timeout_seconds
            else:
                last_running_at = now
            return reply

        executor = types.SimpleNamespace(
            _command_port=types.SimpleNamespace(run_command=run_command),
            _node_execution_lock=lambda _: same_worker_lock,
            _post=lambda *_: (200, {"console_released": True}),
            active_dispatch_ids=lambda: (),
        )

        def ask(key, node, dispatch_digit):
            dispatch = types.SimpleNamespace(
                node_ref=node, dispatch_id="dsp_" + dispatch_digit * 32,
                nonce="e" * 32, shell_detached=True,
            )
            results[key] = run_dispatch_command(
                executor, dispatch, renew_path="/test", command="Write-Output fixture",
                cancel_probe=lambda: False, phase_observer=lambda _: None,
            ).termination

        condition = concurrency.detached_console_turn(self.node)._line._cond
        original_wait = condition.wait

        def wait(*args, **kwargs):
            if threading.current_thread().name == "waiting-launch":
                launch_queued.set()
            return original_wait(*args, **kwargs)

        observer = threading.Thread(target=ask, name="observe", args=("observe", self.node, "a"), daemon=True)
        launcher = threading.Thread(target=ask, name="waiting-launch", args=("launch", self.node, "b"), daemon=True)
        clock = types.SimpleNamespace(monotonic=lambda: now, sleep=sleep)
        with patch.object(condition, "wait", wait), patch.object(detached, "time", clock):
            observer.start()
            try:
                self.assertTrue(probe_entered.wait(WAIT))
                launcher.start()
                self.assertTrue(launch_queued.wait(WAIT))
            finally:
                release_probe.set()
                observer.join(WAIT)
                if launcher.ident is not None:
                    launcher.join(WAIT)
        self.assertFalse(observer.is_alive())
        self.assertFalse(launcher.is_alive())
        self.assertEqual(results, {"observe": "no_reply", "launch": "no_reply"})
        self.assertEqual(events[:3], [("observe", "launch"), ("observe", "probe"), ("waiting-launch", "launch")])
        self.assertIsNotNone(last_running_at)
        self.assertGreaterEqual(now - last_running_at, 5 * 60)
        self.assertLess(now - last_running_at, 5 * 60 + 12)

    def test_exchanges_on_one_pc_never_overlap_and_go_in_asking_order(self):
        order, active, peak, lock = [], [0], [0], threading.Lock()

        def exchange(name):
            with console_line(self.node):
                with lock:
                    order.append(name)
                    active[0] += 1
                    peak[0] = max(peak[0], active[0])
                time.sleep(0.03)
                with lock:
                    active[0] -= 1

        threads = []
        for name in ("command", "page-1", "page-2", "check", "page-3"):
            thread = threading.Thread(target=exchange, args=(name,), daemon=True)
            thread.start()
            threads.append(thread)
            time.sleep(0.02)  # ask one after the other
        for thread in threads:
            thread.join(WAIT)
        self.assertEqual(order, ["command", "page-1", "page-2", "check", "page-3"])
        self.assertEqual(peak[0], 1, "two exchanges ran on one console at once")

    def test_a_run_of_pages_cannot_keep_an_earlier_command_waiting(self):
        started = threading.Event()
        release = threading.Event()
        served = []

        def holder():
            with console_line(self.node):
                started.set()
                release.wait(WAIT)

        def asker(name):
            with console_line(self.node):
                served.append(name)

        threading.Thread(target=holder, daemon=True).start()
        self.assertTrue(started.wait(WAIT))
        threads = []
        for name in ["command"] + ["page-%d" % n for n in range(5)]:
            thread = threading.Thread(target=asker, args=(name,), daemon=True)
            thread.start()
            threads.append(thread)
            time.sleep(0.02)
        release.set()
        for thread in threads:
            thread.join(WAIT)
        self.assertEqual(served[0], "command")

    def test_a_long_exchange_is_waited_for_not_skipped(self):
        started, release, entered = threading.Event(), threading.Event(), threading.Event()

        def holder():
            with console_line(self.node):
                started.set()
                release.wait(WAIT)

        def waiter():
            with console_line(self.node):
                entered.set()

        threading.Thread(target=holder, daemon=True).start()
        self.assertTrue(started.wait(WAIT))
        threading.Thread(target=waiter, daemon=True).start()
        self.assertFalse(entered.wait(0.5), "an exchange overlapped a running one")
        release.set()
        self.assertTrue(entered.wait(WAIT))

    def test_another_pc_is_not_held_back_by_this_one(self):
        started, release, entered = threading.Event(), threading.Event(), threading.Event()

        def holder():
            with console_line(self.node):
                started.set()
                release.wait(WAIT)

        def other():
            with console_line(self.node + "-other"):
                entered.set()

        threading.Thread(target=holder, daemon=True).start()
        self.assertTrue(started.wait(WAIT))
        threading.Thread(target=other, daemon=True).start()
        self.assertTrue(entered.wait(WAIT), "another PC waited for this PC's console")
        release.set()

    def test_the_handle_is_reusable_and_stacked_locks_leave_in_reverse(self):
        events = []

        class _Mark:
            def __init__(self, name):
                self.name = name

            def __enter__(self):
                events.append("in:" + self.name)

            def __exit__(self, *_):
                events.append("out:" + self.name)

        both = _Stacked(_Mark("worker"), _Mark("console"))
        for _ in range(2):
            with both:
                events.append("exchange")
        self.assertEqual(events, ["in:worker", "in:console", "exchange", "out:console", "out:worker"] * 2)
        line = console_line(self.node)
        for _ in range(2):  # the same handle serves exchange after exchange
            with line:
                pass


class _Port:
    """A command port whose exchanges record how many ran at once and in which order."""

    def __init__(self):
        self.lock = threading.Lock()
        self.active = 0
        self.peak = 0
        self.order = []

    def run_command(self, *, tag="x", **_):
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.order.append(tag)
        time.sleep(0.03)
        with self.lock:
            self.active -= 1
        return types.SimpleNamespace(termination="exited", exit_code=0, output=b"")


class CommandExchangesTakeTheLineTests(_NodeCase):
    def _executor(self, port, *, concurrent=True):
        executor = types.SimpleNamespace(_command_port=port)
        if concurrent:
            executor._console_lock = console_line
        return executor

    def test_commands_and_read_only_pages_share_one_console_in_turn(self):
        port = _Port()
        executor = self._executor(port)
        dispatches = {
            "command": types.SimpleNamespace(node_ref=self.node, shell_detached=None, read_only=False),
            "page": types.SimpleNamespace(node_ref=self.node, shell_detached=None, read_only=True),
            "range": types.SimpleNamespace(node_ref=self.node, shell_detached=False, read_only=True),
        }
        threads = []
        for name, dispatch in dispatches.items():
            thread = threading.Thread(
                target=run_dispatch_command, args=(executor, dispatch),
                kwargs={"renew_path": "/renew", "tag": name}, daemon=True)
            thread.start()
            threads.append(thread)
            time.sleep(0.02)
        for thread in threads:
            thread.join(WAIT)
        self.assertEqual(port.order, ["command", "page", "range"])
        self.assertEqual(port.peak, 1, "console exchanges overlapped and MeshCentral would drop one")

    def test_the_serial_loop_is_unchanged_and_never_waits(self):
        port = _Port()
        executor = self._executor(port, concurrent=False)
        dispatch = types.SimpleNamespace(node_ref=self.node, shell_detached=None)
        run_dispatch_command(executor, dispatch, renew_path="/renew", tag="only")
        self.assertEqual(port.order, ["only"])

    def test_the_fifo_gate_still_lets_read_only_claims_bypass_it(self):
        executor = types.SimpleNamespace(poll_once=lambda: None)
        install_thread_hooks(executor)
        search = types.SimpleNamespace(node_ref=self.node, dispatch_id="d", kind="command", read_only=True)
        self.assertIsInstance(executor._concurrency_gate(search), type(nullcontext()))
        self.assertIs(executor._console_lock, console_line)


class ReadPathCheckAndDownloadTests(_NodeCase):
    """The path check is a console exchange; the download after it is not."""

    def _executor(self, read_port, command_port):
        from kagent.local_agent_oracle_mesh_executor import OracleMeshExecutor

        executor = OracleMeshExecutor.__new__(OracleMeshExecutor)
        executor._command_port = command_port
        executor._read_port = read_port
        executor._timeout = 30
        executor._console_lock = console_line
        return executor

    @staticmethod
    def _clear_port(hold=None, entered=None):
        from kagent.local_agent_meshcentral_command_port import MeshCentralCommandOutcome

        class _CommandPort:
            def run_command(self, **_):
                if entered is not None:
                    entered.set()
                if hold is not None:
                    hold.wait(WAIT)
                payload = base64.b64encode(json.dumps({"hit": False}).encode()).decode()
                return MeshCentralCommandOutcome(
                    termination="exited", exit_code=0,
                    output=("PADIEM_PC_REPARSE=" + payload).encode("utf-8"))

        return _CommandPort()

    def _dispatch(self, **fields):
        from kagent.local_agent_oracle_mesh_executor import OracleMeshDispatch

        values = dict(
            dispatch_id="dsp-read-9124", nonce="n" * 32, kind="read", node_ref=self.node,
            file_path="C:/granted/note.txt", command_id="cmd-read", run_id="run-read",
            granted_root="C:/granted", max_bytes=20_000_000)
        values.update(fields)
        return OracleMeshDispatch(**values)

    def _blocked_while_the_line_is_held(self, call):
        """``call()`` must not run while another exchange holds this PC's console line."""
        holding, release, done = threading.Event(), threading.Event(), threading.Event()

        def running_command():
            with console_line(self.node):
                holding.set()
                release.wait(WAIT)

        threading.Thread(target=running_command, daemon=True).start()
        self.assertTrue(holding.wait(WAIT))
        threading.Thread(target=lambda: (call(), done.set()), daemon=True).start()
        self.assertFalse(done.wait(0.5), "a console exchange ran beside the running command")
        release.set()
        self.assertTrue(done.wait(WAIT))

    def test_each_of_the_two_path_check_calls_takes_the_line(self):
        executor = self._executor(None, self._clear_port())
        self._blocked_while_the_line_is_held(lambda: executor._pc_reparse_check(
            granted_root="C:/granted", file_path="C:/granted/a.txt", node_ref=self.node))
        self._blocked_while_the_line_is_held(
            lambda: executor._read_in_one_roundtrip(self._dispatch(), 1000, time.monotonic()))

    def test_the_download_runs_while_the_next_exchange_already_has_the_console(self):
        downloading, finish = threading.Event(), threading.Event()
        outcome = {}

        class _ReadPort:
            def read_bytes(self, *, node_ref, file_path, timeout_seconds, max_bytes=1):
                downloading.set()
                finish.wait(WAIT)
                return b"inside"

        executor = self._executor(_ReadPort(), self._clear_port())
        reader = threading.Thread(
            target=lambda: outcome.update(value=executor._execute_read(self._dispatch())), daemon=True)
        reader.start()
        self.assertTrue(downloading.wait(WAIT), "the download never started")
        entered = threading.Event()

        def next_exchange():
            with console_line(self.node):
                entered.set()

        threading.Thread(target=next_exchange, daemon=True).start()
        self.assertTrue(entered.wait(WAIT), "the download kept holding the console")
        finish.set()
        reader.join(WAIT)
        self.assertEqual(outcome["value"].body, b"inside")

    def test_a_path_check_waits_for_the_running_command_but_a_read_without_one_does_not(self):
        class _ReadPort:
            def read_bytes(self, *, node_ref, file_path, timeout_seconds, max_bytes=1):
                return b"inside"

        executor = self._executor(_ReadPort(), self._clear_port())
        holding, release = threading.Event(), threading.Event()

        def running_command():
            with console_line(self.node):
                holding.set()
                release.wait(WAIT)

        threading.Thread(target=running_command, daemon=True).start()
        self.assertTrue(holding.wait(WAIT))
        results = {}
        # No granted root: no path check, so the independent download finishes at once.
        free = threading.Thread(target=lambda: results.update(
            free=executor._execute_read(self._dispatch(granted_root=None))), daemon=True)
        free.start()
        free.join(WAIT)
        self.assertEqual(results["free"].body, b"inside", "an independent read waited for the console")
        checked = threading.Thread(target=lambda: results.update(
            checked=executor._execute_read(self._dispatch())), daemon=True)
        checked.start()
        checked.join(0.5)
        self.assertTrue(checked.is_alive(), "the path check ran beside the running command")
        self.assertNotIn("checked", results)
        release.set()
        checked.join(WAIT)
        self.assertEqual(results["checked"].body, b"inside")


if __name__ == "__main__":
    unittest.main()
