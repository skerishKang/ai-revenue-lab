"""#52 - a console that answered nothing hands the PC over before its cleanup runs.

A command whose console sent no byte for the silent bound kept the PC's console turn while
a terminal stop and an idle-console reap ran inside the turn - steps that almost never
confirmed anything - and the commands queued behind it on that PC waited those seconds too.

Pinned here, against the real command port and the real per-PC console line:

1. a zero-byte silence gives the turn back at once and its stop/reap run after it;
2. a silence after bytes or a pid line is cleaned up inside the turn, as before;
3. a read-only command whose console said nothing is sent once more under a new dispatch
   id; a command that can change the PC is not, and nothing is sent a third time;
4. the silent-timeout journal line names the bytes received and whether a pid was seen.
"""
from __future__ import annotations

import base64
import io
import re
import threading
import time
import unittest
from contextlib import redirect_stderr
from types import SimpleNamespace
from unittest import mock

from kagent.local_agent_mesh_concurrency import console_line
from kagent.local_agent_meshcentral_command_port import ENVELOPE_PREFIX, MeshCentralCliCommandPort
from kagent.local_agent_meshcentral_pid_handshake import PID_HANDSHAKE_PREFIX
from kagent.local_agent_oracle_background_shell import run_dispatch_command
from kagent.local_agent_oracle_mesh_executor import OracleMeshDispatch, OracleMeshExecutor

SILENT_ENV = {"PADIEM_MESH_SILENT_WAIT_SECONDS": "0.3"}
#: How long each fake terminal step (stop, reap) takes: long enough to see who waits.
CLEANUP_PAUSE = 0.8
ORIGINAL = "dsp_" + "5" * 32
_TAG = re.compile(r"dsp_[0-9a-f]{16,64}:[0-9a-f]{32}")
_PID_TOKEN = re.compile(re.escape(PID_HANDSHAKE_PREFIX) + r"([0-9a-f]+)=")


class _Stream:
    def __init__(self, child):
        self._child = child

    def fileno(self):
        raise OSError("not an OS pipe: a test double")

    def read(self, _size):
        child = self._child
        if child.script:
            return child.script.pop(0)
        if child.finish and child.exit_code is None:
            child.exit_code = 0
        time.sleep(0.01)
        return b""


class _Child:
    """One meshctrl client: says what its script says, then exits or stays silent."""

    def __init__(self, script=(), finish=False):
        self.script, self.finish = list(script), finish
        self.stdin, self.stderr = io.BytesIO(), io.BytesIO()
        self.stdout = _Stream(self)
        self.exit_code = None
        self.killed = False

    def poll(self):
        return self.exit_code

    def kill(self):
        self.killed = True
        self.exit_code = -9


def _wrapped(argv):
    return argv[argv.index("--run") + 1]


def _answering(argv, text=b"listing"):
    tag = _TAG.search(_wrapped(argv)).group(0)
    frame = (ENVELOPE_PREFIX + tag + ":").encode("ascii") + base64.b64encode(text)
    return _Child([frame + b"\r\n__PADIEM_EXIT__\r\n"], finish=True)


def _pid_line(argv):
    token = _PID_TOKEN.search(_wrapped(argv)).group(1)
    return (PID_HANDSHAKE_PREFIX + token + "=4242\r\n").encode("ascii")


def _port(popen):
    return MeshCentralCliCommandPort(
        command_runner=lambda *a, **k: None,
        meshctrl_js="meshctrl.js", login_user="padiemadmin",
        password_provider=lambda: "p" * 40, url="wss://127.0.0.1:4443",
        popen_factory=popen, pty_factory=lambda payload: None,
    )


class _Cleanup:
    """Fake terminal stop and idle reap that take CLEANUP_PAUSE each and record when."""

    def __init__(self, port, pause=CLEANUP_PAUSE):
        self.marks, self.pause, self.done = {}, pause, threading.Event()
        port._stop_on_pc = self.stop
        port._reap_idle_console = self.reap

    def _step(self, name):
        started = time.monotonic()
        time.sleep(self.pause)
        self.marks[name] = (started, time.monotonic())

    def stop(self, node_ref, dispatch_id, phase, recorded_pid=None):
        self._step("stop")
        return False

    def reap(self, *, node_ref, dispatch_id, keep_dispatch_ids, phase):
        self._step("reap")
        self.done.set()


def _executor(port):
    return SimpleNamespace(_command_port=port, _console_lock=console_line,
                           _active_lock=threading.Lock(), _active_helper_carriers=set())


def _dispatch(node, **extra):
    fields = dict(node_ref=node, dispatch_id=ORIGINAL, shell_detached=None, user_mode=False,
                  kind="command", read_only=False)
    fields.update(extra)
    return SimpleNamespace(**fields)


def _run(executor, dispatch, observer=None):
    return run_dispatch_command(
        executor, dispatch, renew_path="/renew", node_ref=dispatch.node_ref,
        command="Get-ChildItem", timeout_seconds=None,
        phase_observer=observer or (lambda name, **fields: None),
        dispatch_id=dispatch.dispatch_id, keep_dispatch_ids=(), cancel_probe=lambda: False,
    )


def _first_then_next(node, child_for):
    """Run one command on node and ask for the same PC's console turn while it holds it."""
    spawned = threading.Event()

    def popen(argv, **kwargs):
        spawned.set()
        return child_for(argv)

    port = _port(popen)
    cleanup = _Cleanup(port)
    executor = _executor(port)
    seen = {}

    def first():
        seen["outcome"] = _run(executor, _dispatch(node))
        seen["returned"] = time.monotonic()

    def next_command():
        with console_line(node):
            seen["next_started"] = time.monotonic()

    with mock.patch.dict("os.environ", SILENT_ENV):
        runner = threading.Thread(target=first)
        runner.start()
        assert spawned.wait(5)
        waiter = threading.Thread(target=next_command)
        waiter.start()
        runner.join(10)
        waiter.join(10)
        assert cleanup.done.wait(10)
    return seen, cleanup


class ZeroByteSilenceHandsTheTurnBack(unittest.TestCase):
    def test_the_next_command_starts_without_waiting_for_the_stop_and_reap(self):
        seen, cleanup = _first_then_next("node//52-zero", lambda argv: _Child())
        self.assertEqual(seen["outcome"].termination, "timed_out")
        # The queued command had the console while the terminal stop was still running...
        self.assertLess(seen["next_started"], cleanup.marks["stop"][1])
        # ...and the silent command answered before its cleanup finished.
        self.assertLess(seen["returned"], cleanup.marks["stop"][1])
        # The cleanup still ran, stop first, then the reap.
        self.assertLessEqual(cleanup.marks["stop"][1], cleanup.marks["reap"][0])


class ASilenceThatTalkedIsCleanedUpInsideItsTurn(unittest.TestCase):
    def test_bytes_before_the_silence_keep_the_cleanup_inside_the_turn(self):
        seen, cleanup = _first_then_next("node//52-bytes", lambda argv: _Child([b"noise\r\n"]))
        self.assertEqual(seen["outcome"].termination, "timed_out")
        self.assertGreaterEqual(seen["next_started"], cleanup.marks["reap"][1])
        self.assertGreaterEqual(seen["returned"], cleanup.marks["reap"][1])

    def test_a_pid_line_keeps_the_cleanup_inside_the_turn(self):
        seen, cleanup = _first_then_next("node//52-pid", lambda argv: _Child([_pid_line(argv)]))
        self.assertEqual(seen["outcome"].termination, "timed_out")
        self.assertGreaterEqual(seen["next_started"], cleanup.marks["reap"][1])


class AReadOnlySilenceIsSentOnceMore(unittest.TestCase):
    def _run(self, node, children, **dispatch_fields):
        spawns = []
        executor_box = {}

        def popen(argv, **kwargs):
            spawns.append((_TAG.search(_wrapped(argv)).group(0).split(":")[0],
                           set(executor_box["executor"]._active_helper_carriers)))
            return children[len(spawns) - 1](argv)

        port = _port(popen)
        _Cleanup(port, pause=0)
        executor = executor_box["executor"] = _executor(port)
        phases = []
        with mock.patch.dict("os.environ", SILENT_ENV):
            outcome = _run(executor, _dispatch(node, **dispatch_fields),
                           observer=lambda name, **fields: phases.append((name, fields)))
        return outcome, spawns, phases, executor

    def test_a_silent_list_is_sent_again_under_a_new_dispatch_id(self):
        outcome, spawns, phases, executor = self._run(
            "node//52-retry", [lambda argv: _Child(), _answering], read_only=True)
        self.assertEqual(outcome.termination, "no_exit_code")
        self.assertEqual(outcome.output, b"listing")
        self.assertEqual(len(spawns), 2)
        self.assertEqual(spawns[0][0], ORIGINAL)
        retry_id = spawns[1][0]
        self.assertRegex(retry_id, r"^dsp_[0-9a-f]{32}$")
        self.assertNotEqual(retry_id, ORIGINAL)
        # While it ran, other workers' sweeps knew it as one of this connector's dispatches.
        self.assertIn(retry_id, spawns[1][1])
        self.assertEqual(executor._active_helper_carriers, set())
        self.assertIn(("silent_retry", {"retry_dispatch_id": retry_id}), phases)

    def test_a_command_that_can_change_the_pc_is_never_sent_again(self):
        outcome, spawns, phases, _ = self._run(
            "node//52-write", [lambda argv: _Child(), _answering], read_only=False)
        self.assertEqual(outcome.termination, "timed_out")
        self.assertEqual(len(spawns), 1)
        self.assertNotIn("silent_retry", [name for name, _ in phases])

    def test_a_second_silence_is_the_answer_and_nothing_goes_a_third_time(self):
        outcome, spawns, _, _ = self._run(
            "node//52-twice", [lambda argv: _Child(), lambda argv: _Child(), _answering],
            read_only=True)
        self.assertEqual(outcome.termination, "timed_out")
        self.assertEqual(len(spawns), 2)

    def test_a_read_only_silence_after_bytes_is_not_sent_again(self):
        outcome, spawns, _, _ = self._run(
            "node//52-talked", [lambda argv: _Child([b"noise\r\n"]), _answering], read_only=True)
        self.assertEqual(outcome.termination, "timed_out")
        self.assertEqual(len(spawns), 1)


def _journal_executor(port):
    ex = object.__new__(OracleMeshExecutor)
    ex._command_port = port
    ex._desktop_port = None
    ex._poll_url = ex._submit_url = ex._busy_url = ex._cancel_url = ""
    ex._line_blocked = ex._line_cleared = 0
    ex._post = lambda *a, **k: (200, {"ok": True, "working": True})
    ex._cancel_probe = lambda d: (lambda: False)
    ex._line_guard = lambda d: (lambda: False)
    ex.active_dispatch_ids = lambda: ()
    return ex


class TheSilentTimeoutLineSaysWhatArrived(unittest.TestCase):
    def _silent_line(self, child_for):
        port = _port(lambda argv, **kwargs: child_for(argv))
        _Cleanup(port, pause=0)
        dispatch = OracleMeshDispatch(
            dispatch_id=ORIGINAL, nonce="n" * 16, node_ref="node//52-journal", file_path="command",
            command_id="cmd_52", run_id="chat_pcq_" + "a" * 32, kind="command",
            command_text="Get-ChildItem")
        journal = io.StringIO()
        with mock.patch.dict("os.environ", SILENT_ENV), redirect_stderr(journal):
            _journal_executor(port)._execute_command(dispatch)
        return next(line for line in journal.getvalue().splitlines() if " phase=silent_timeout " in line)

    def test_nothing_received_reads_zero_bytes_and_no_pid(self):
        line = self._silent_line(lambda argv: _Child())
        self.assertIn(" received_bytes=0 ", line + " ")
        self.assertIn(" pid=absent", line)
        self.assertIn(" cleanup=after_turn", line)

    def test_a_pid_line_reads_its_bytes_and_a_seen_pid(self):
        sent = {}

        def child_for(argv):
            sent["line"] = _pid_line(argv)
            return _Child([sent["line"]])

        line = self._silent_line(child_for)
        self.assertIn(" received_bytes=%d " % len(sent["line"]), line + " ")
        self.assertIn(" pid=seen", line)
        self.assertNotIn("cleanup=", line)


if __name__ == "__main__":
    unittest.main()
