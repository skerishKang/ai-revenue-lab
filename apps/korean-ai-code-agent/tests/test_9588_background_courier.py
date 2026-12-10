"""#9588 — a finished background job's result is sent when the job ends, not at the worker's next round.

Real ``OracleMeshExecutor``, real background receipts and the real detached-shell transport run
here. Only the two network edges are fakes: the queue/result route (the executor's transport) and the
PC console (the command port). The console answers a detached job's launch and status exchanges the
way the PC does and holds a plain command until the test lets it go, so "the worker is busy" is a fact
of the test, not a timing guess.

Time is a fake clock wherever a time matters (the executor's own clock for the courier). A wait
that ends on an event is only ever bounded, never measured, and no test waits out a delay.
"""
from __future__ import annotations

import base64
import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import kagent.local_agent_meshcentral_detached as detached
from kagent.local_agent_background_courier import (
    COURIER_ENV, COURIER_SWEEP_SECONDS, LANE_FOLDER, BackgroundCourier, courier_enabled)
from kagent.local_agent_meshcentral_command_port import MeshCentralCommandOutcome
from kagent.local_agent_oracle_mesh_executor import (
    CANCEL_PATH, LEASE_RENEW_PATH, POLL_PATH, RESULT_PATH, OracleMeshDispatch,
    OracleMeshExecutionOutcome, OracleMeshExecutor, make_oracle_mesh_executor)
from padiem_ai_core.pc_background import RemoteBackgroundJobs

SECRET = "deployment-channel-secret-value-9588-courier"
CHAT = "https://chat.example.invalid"
WAIT = 10.0  # an upper bound for a wait that ends on its own event
NONCE = "n" * 32
JOB_A = "dsp_" + "a1" * 16
JOB_B = "dsp_" + "b2" * 16
JOB_FG = "dsp_" + "c3" * 16
OWNER = "sub_alice"


def _until(predicate, timeout=WAIT):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


class _Clock:
    """The fake clock: it moves only when a test moves it."""

    def __init__(self):
        self.now = 5000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class _Channel:
    """The queue and the result route. Result posts are answered from ``refusals`` first."""

    def __init__(self, rows=()):
        self._cond = threading.Condition()
        self._rows = list(rows)
        self.results = []
        self.refusals = []

    def __call__(self, path, payload):
        with self._cond:
            if path == POLL_PATH:
                return 200, {"ok": True, "dispatch": self._rows.pop(0) if self._rows else None}
            if path == RESULT_PATH:
                self.results.append(dict(payload))
                self._cond.notify_all()
                if self.refusals:
                    return self.refusals.pop(0), {"ok": False}
                return 200, {"ok": True}
            if path == LEASE_RENEW_PATH:
                return 200, {"ok": True, "console_released": True}
            if path == CANCEL_PATH:
                return 200, {"ok": True, "cancelled": False}
            return 200, {"ok": True}

    def posted(self, job):
        with self._cond:
            return [item for item in self.results if item["dispatch_id"] == job]

    def wait_for(self, job, timeout=WAIT):
        with self._cond:
            return self._cond.wait_for(lambda: any(i["dispatch_id"] == job for i in self.results), timeout)


class _Console:
    """The PC console: detached jobs launch and report; any other command waits to be released."""

    _host_tag = None

    def __init__(self):
        self._lock = threading.Lock()
        self._finished = {}
        self.launches = 0
        self.foreground_started = threading.Event()
        self.release_foreground = threading.Event()

    def run_command(self, *, node_ref, command, deliver_as_file=False, **_options):
        found = re.search(r"Padiem-Shell-(dsp_[0-9a-f]+)", command)
        if found is None:
            self.foreground_started.set()
            self.release_foreground.wait(WAIT)
            return MeshCentralCommandOutcome("exited", 0, b"foreground done")
        if deliver_as_file:
            with self._lock:
                self.launches += 1
            return MeshCentralCommandOutcome("exited", 0, b"PADIEM_DETACHED:started\r\n")
        with self._lock:
            transcript = self._finished.get(found.group(1))
        if transcript is None:
            return MeshCentralCommandOutcome("exited", 0, b"PADIEM_DETACHED:running\r\n")
        return MeshCentralCommandOutcome("exited", 0, b"PADIEM_DETACHED:finished\n" + transcript)

    def finish(self, job, body):
        """The PC's job ends: its status now carries the tagged output and the exit code."""
        tag = detached.detached_envelope_tag(job, NONCE)
        frame = ("PADIEM_B64=" + tag + ":").encode() + base64.b64encode(body) + b"\n__PADIEM_EXIT__0\n"
        with self._lock:
            self._finished[job] = frame

    def finish_all(self, jobs):
        for job in jobs:
            self.finish(job, b"")
        self.release_foreground.set()


class _Reads:
    def read_bytes(self, *, node_ref, file_path, timeout_seconds, max_bytes=None):
        raise AssertionError("no read in this test")


def _detached(job, node="node-a", run="run-1"):
    """A claimed background job that runs through the detached shell."""
    return OracleMeshDispatch(
        dispatch_id=job, nonce=NONCE, node_ref=node, file_path="n/a", command_id="cmd-" + job[-4:],
        run_id=run, kind="command", command_text="Start-Sleep 3600", background=True,
        shell_detached=True, owner_ref=OWNER)


def _foreground_row(node="node-b"):
    return {"dispatch_id": JOB_FG, "nonce": NONCE, "node_ref": node, "file_path": "n/a",
            "command_id": "cmd-fg", "run_id": "run-fg", "kind": "command",
            "command_text": "Start-Sleep 3600"}


class _Rig(unittest.TestCase):
    """One executor over the fakes, in its own work folder."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        patch = mock.patch.object(detached, "POLL_INTERVAL_SECONDS", 0.005)
        patch.start()
        self.addCleanup(patch.stop)
        self.jobs = []
        self.channel = _Channel()
        self.console = _Console()
        self.addCleanup(lambda: self.console.finish_all(self.jobs))

    def executor(self, *, courier, clock=None, rows=None, root=None):
        if rows is not None:
            self.channel._rows = list(rows)
        executor = OracleMeshExecutor(
            chat_origin=CHAT, channel_secret=SECRET, transport=self.channel, read_port=_Reads(),
            command_port=self.console, pending_dir=str(root or self.root), background_courier=courier,
            **({"share_clock": clock} if clock is not None else {}))
        self.addCleanup(lambda: executor._courier and executor._courier.stop())
        return executor

    def start_job(self, executor, job, **options):
        self.jobs.append(job)
        return executor._run_claimed(_detached(job, **options))

    def finished_receipts(self, executor, count=1):
        manager = executor._background_manager()
        return _until(lambda: len(manager.pending_results()) >= count)


class FinishedDetachedJobTests(_Rig):
    def busy_worker(self, executor):
        worker = threading.Thread(target=executor.run_once, daemon=True)
        worker.start()
        self.assertTrue(self.console.foreground_started.wait(WAIT), "the worker never began its long command")
        self.addCleanup(worker.join, WAIT)
        return worker

    def test_result_is_sent_while_the_worker_runs_another_long_command(self):
        clock = _Clock()
        executor = self.executor(courier=True, clock=clock, rows=[_foreground_row()])
        self.start_job(executor, JOB_A)
        worker = self.busy_worker(executor)
        finished_at = clock.now
        self.console.finish(JOB_A, b"detached output\n")
        self.assertTrue(self.channel.wait_for(JOB_A), "a finished job's result was not sent")
        self.assertTrue(worker.is_alive(), "the worker was meant to still be inside its command")
        self.assertEqual(clock.now, finished_at, "it was sent without any clock tick, wait or sweep")
        (sent,) = self.channel.posted(JOB_A)
        self.assertEqual((sent["termination"], sent["exit_code"], sent["content_utf8"]),
                         ("exited", 0, "detached output\n"))
        self.console.release_foreground.set()
        worker.join(WAIT)
        self.assertEqual(len(self.channel.posted(JOB_FG)), 1)
        self.assertEqual(len(self.channel.posted(JOB_A)), 1)
        # The receipt is acknowledged right after the send, on the courier's thread: wait for it.
        manager = executor._background_manager()
        self.assertTrue(_until(lambda: manager.pending_results() == []), "the receipt was never acknowledged")

    def test_with_the_courier_off_the_result_waits_for_the_workers_next_round(self):
        executor = self.executor(courier=False, rows=[_foreground_row()])
        self.start_job(executor, JOB_A)
        worker = self.busy_worker(executor)
        self.console.finish(JOB_A, b"detached output\n")
        self.assertTrue(self.finished_receipts(executor), "the job never finished")
        self.assertTrue(worker.is_alive())
        self.assertEqual(self.channel.posted(JOB_A), [], "nothing sends it while the worker is busy")
        self.console.release_foreground.set()
        worker.join(WAIT)
        self.assertEqual(self.channel.posted(JOB_A), [])
        self.assertEqual(executor.run_once()["ok"], True)
        self.assertEqual(len(self.channel.posted(JOB_A)), 1)

    def test_one_result_goes_out_once_however_often_it_is_woken_or_the_worker_rounds(self):
        executor = self.executor(courier=True)
        self.start_job(executor, JOB_A)
        self.console.finish(JOB_A, b"once\n")
        self.assertTrue(self.channel.wait_for(JOB_A))
        courier = executor._courier
        for _ in range(20):
            courier.wake()
        for _ in range(3):
            self.assertIsNone(executor.run_once())
            courier.step()
        self.assertEqual(len(self.channel.posted(JOB_A)), 1)

    def test_two_jobs_finishing_out_of_order_each_send_their_own_bytes_once(self):
        executor = self.executor(courier=True)
        self.start_job(executor, JOB_A)
        self.start_job(executor, JOB_B, node="node-b", run="run-2")
        self.console.finish(JOB_B, b"second job\n")
        self.assertTrue(self.channel.wait_for(JOB_B))
        self.assertEqual(self.channel.posted(JOB_A), [])
        self.console.finish(JOB_A, b"first job\n")
        self.assertTrue(self.channel.wait_for(JOB_A))
        executor._courier.step()
        self.assertEqual([p["dispatch_id"] for p in self.channel.results], [JOB_B, JOB_A])
        self.assertEqual([p["content_utf8"] for p in self.channel.results], ["second job\n", "first job\n"])


class HeldResultTests(_Rig):
    """The courier driven pass by pass on the fake clock: no thread, no wait."""

    def rig(self, *, count=1, root=None):
        clock = _Clock()
        jobs_clock = _Clock()
        executor = self.executor(courier=False, clock=clock, root=root)
        executor._background_jobs = RemoteBackgroundJobs(
            os.path.join(str(root or self.root), "background-jobs"),
            runner=executor._run_background_dispatch, clock=jobs_clock)
        for index, job in enumerate((JOB_A, JOB_B)[:count]):
            self.start_job(executor, job, node="node-%d" % index, run="run-%d" % index)
            jobs_clock.advance(1)
            self.console.finish(job, b"output of %d\n" % index)
        self.assertTrue(self.finished_receipts(executor, count))
        courier = BackgroundCourier(executor, clock=clock)
        courier.start(executor._background_manager(), thread=False)
        self.addCleanup(courier.stop)
        return executor, courier, clock

    def lane_file(self, root=None):
        return Path(root or self.root) / LANE_FOLDER / "pending-result.json"

    def test_refused_send_stays_held_and_is_resent_on_the_5_to_60_second_schedule(self):
        executor, courier, clock = self.rig()
        manager = executor._background_manager()
        self.channel.refusals = [503] * 6
        for index, wait in enumerate((5, 10, 20, 40, 60, 60)):  # the executor's own backoff
            self.assertEqual(courier.step(), wait)
            self.assertEqual(len(self.channel.posted(JOB_A)), index + 1)
            self.assertTrue(self.lane_file().exists(), "the held result is kept in the lane's folder")
            self.assertEqual(len(manager.pending_results()), 1, "the receipt stays unacknowledged")
            clock.advance(wait - 1)
            self.assertEqual(courier.step(), 1, "not due yet: nothing is sent early")
            self.assertEqual(len(self.channel.posted(JOB_A)), index + 1)
            clock.advance(1)
        self.assertEqual(courier.step(), COURIER_SWEEP_SECONDS)  # the seventh send was accepted
        posts = self.channel.posted(JOB_A)
        self.assertEqual(len(posts), 7)
        self.assertEqual({p["content_sha256"] for p in posts}, {posts[0]["content_sha256"]})
        self.assertFalse(self.lane_file().exists())
        self.assertEqual(manager.pending_results(), [])
        self.assertIsNone(executor._pending, "the worker's own held-result slot was never used")
        self.assertEqual(courier.step(), COURIER_SWEEP_SECONDS)
        self.assertEqual(len(self.channel.posted(JOB_A)), 7)

    def test_a_held_result_survives_a_restart_and_is_sent_once_more_not_run_again(self):
        executor, courier, clock = self.rig()
        self.channel.refusals = [503]
        self.assertEqual(courier.step(), 5)
        self.assertTrue(self.lane_file().exists())
        # The held file alone must be enough: the receipt's output copy is gone after the restart.
        for copy_of_output in (self.root / "background-jobs").glob("*.log"):
            copy_of_output.unlink()
        again = self.executor(courier=False, clock=clock)
        restarted = BackgroundCourier(again, clock=clock)
        restarted.start(again._background_manager(), thread=False)
        self.addCleanup(restarted.stop)
        self.assertEqual(restarted.step(), COURIER_SWEEP_SECONDS)
        posts = self.channel.posted(JOB_A)
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[0]["content_sha256"], posts[1]["content_sha256"])
        self.assertEqual(self.console.launches, 1, "a restart sends the result again and never runs the job again")
        self.assertEqual(again._background_manager().pending_results(), [])
        self.assertFalse(self.lane_file().exists())
        self.assertEqual(restarted.step(), COURIER_SWEEP_SECONDS)
        self.assertEqual(len(self.channel.posted(JOB_A)), 2)

    def test_a_result_the_server_refuses_for_good_is_kept_aside_and_never_sent_again(self):
        executor, courier, clock = self.rig(count=2)
        self.channel.refusals = [403]  # a refusal that no resend can change
        self.assertEqual(courier.step(), COURIER_SWEEP_SECONDS)
        self.assertEqual([p["dispatch_id"] for p in self.channel.results], [JOB_A, JOB_B])
        self.assertTrue(list((self.root / LANE_FOLDER).glob("quarantine-*.json")), "the bytes are kept aside")
        self.assertIsNone(courier._lane._pending)
        self.assertEqual(executor._background_manager().pending_results(), [])
        self.assertEqual(courier.step(), COURIER_SWEEP_SECONDS)
        self.assertEqual(len(self.channel.results), 2)

    def test_a_held_result_goes_first_and_later_ones_wait_behind_it(self):
        executor, courier, clock = self.rig(count=2)
        self.channel.refusals = [503]
        self.assertEqual(courier.step(), 5)
        self.assertEqual([p["dispatch_id"] for p in self.channel.results], [JOB_A])
        clock.advance(5)
        self.assertEqual(courier.step(), COURIER_SWEEP_SECONDS)
        self.assertEqual([p["dispatch_id"] for p in self.channel.results], [JOB_A, JOB_A, JOB_B])
        self.assertEqual(courier.step(), COURIER_SWEEP_SECONDS)
        self.assertEqual(len(self.channel.results), 3)

    def test_a_lost_wake_up_is_found_within_the_sweep_interval(self):
        executor, courier, clock = self.rig(count=0)
        manager = executor._background_manager()
        self.start_job(executor, JOB_A)
        started = clock.now
        waits = []

        def pause(delay):
            waits.append(delay)
            if len(waits) == 1:  # the job ends while the courier sleeps; no wake-up reaches it
                self.console.finish(JOB_A, b"late\n")
                self.assertTrue(_until(lambda: manager.pending_results()))
                self.assertEqual(self.channel.posted(JOB_A), [])
            else:
                courier._stop.set()
            clock.advance(delay)

        courier._pause = pause
        courier._run()
        self.assertEqual(waits[0], COURIER_SWEEP_SECONDS)
        self.assertEqual(len(self.channel.posted(JOB_A)), 1)
        self.assertLessEqual(clock.now - started, COURIER_SWEEP_SECONDS + COURIER_SWEEP_SECONDS)

    def test_a_result_the_worker_itself_holds_is_not_sent_by_the_courier_too(self):
        # An earlier executor held the result and was stopped; this one restores it.
        old = self.executor(courier=False)
        self.start_job(old, JOB_A)
        self.console.finish(JOB_A, b"held by the worker\n")
        self.assertTrue(self.finished_receipts(old))
        self.channel.refusals = [503]
        self.assertFalse(old.run_once()["ok"])
        self.assertEqual(len(self.channel.posted(JOB_A)), 1)
        new = self.executor(courier=True)
        self.assertTrue(new.load_pending())
        self.assertTrue(new.run_once()["ok"])
        new._courier.step()
        self.assertEqual(len(self.channel.posted(JOB_A)), 2, "one resend by the worker, none by the courier")
        self.assertEqual(new._background_manager().pending_results(), [])

    def test_the_workers_foreground_result_is_not_displaced_by_a_background_one(self):
        executor, courier, clock = self.rig()
        foreground = OracleMeshDispatch(
            dispatch_id=JOB_FG, nonce=NONCE, node_ref="node-b", file_path="n/a", command_id="cmd-fg",
            run_id="run-fg", kind="command", command_text="Get-Date")
        self.channel.refusals = [503]
        report = executor.submit(foreground, OracleMeshExecutionOutcome("exited", 0, b"foreground bytes"))
        self.assertTrue(report["retryable"])
        self.assertEqual(courier.step(), COURIER_SWEEP_SECONDS)
        self.assertEqual(len(self.channel.posted(JOB_A)), 1)
        self.assertEqual(executor._pending[0].dispatch_id, JOB_FG)
        self.assertEqual(json.loads((self.root / "pending-result.json").read_text())["dispatch_id"], JOB_FG)
        self.assertTrue(executor.resend_pending_result()["ok"])
        first, second = self.channel.posted(JOB_FG)
        self.assertEqual(first["content_sha256"], second["content_sha256"])

    def test_a_receipt_that_cannot_be_read_is_skipped_and_does_not_block_the_rest(self):
        executor, courier, clock = self.rig(count=0)
        manager = executor._background_manager()
        bad = {"dispatch_id": JOB_B, "nonce": NONCE, "node_ref": "node-b", "file_path": "n/a",
               "command_id": "cmd-bad", "run_id": "run-bad", "kind": "command", "background": True,
               "owner_ref": OWNER, "unknown_field": 1}
        manager.start(bad, owner=json.dumps([OWNER, "node-b", "run-bad"]))
        self.assertTrue(self.finished_receipts(executor))
        self.start_job(executor, JOB_A)
        self.console.finish(JOB_A, b"good\n")
        self.assertTrue(self.finished_receipts(executor, 2))
        self.assertEqual(courier.step(), COURIER_SWEEP_SECONDS)
        self.assertEqual([p["dispatch_id"] for p in self.channel.results], [JOB_A])
        self.assertEqual(courier.step(), COURIER_SWEEP_SECONDS)
        self.assertEqual(len(self.channel.results), 1)


class SwitchAndHookTests(unittest.TestCase):
    def test_courier_is_on_unless_an_off_word_is_named(self):
        for value in ("off", "OFF", "0", "false", "No", " off "):
            self.assertFalse(courier_enabled({COURIER_ENV: value}), value)
        for value in ("", "on", "1", "true", "anything"):
            self.assertTrue(courier_enabled({COURIER_ENV: value}), value)
        self.assertTrue(courier_enabled({}))

    def test_the_factory_hands_the_switch_to_the_executor(self):
        with tempfile.TemporaryDirectory() as folder:
            common = dict(chat_origin=CHAT, channel_secret=SECRET, meshctrl_js="meshctrl.js",
                          login_user="operator", password_provider=lambda: "x", work_dir=folder)
            self.assertFalse(make_oracle_mesh_executor(**common)._background_courier)
            self.assertTrue(make_oracle_mesh_executor(**common, background_courier=True)._background_courier)
            with self.assertRaises(Exception):
                OracleMeshExecutor(chat_origin=CHAT, channel_secret=SECRET, read_port=_Reads(),
                                   background_courier="yes")

    def test_remote_jobs_call_back_after_the_result_is_on_disk_and_a_failing_callback_changes_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            seen = []
            manager_box = []

            def finished():
                seen.append(len(manager_box[0].pending_results()))
                raise RuntimeError("a broken callback")

            manager = RemoteBackgroundJobs(
                folder, runner=lambda payload, *, cancel_probe: {"termination": "exited", "exit_code": 0,
                                                                  "body": b"done"},
                on_finished=finished)
            manager_box.append(manager)
            manager.start({"dispatch_id": JOB_A, "nonce": NONCE}, owner='["sub_alice","node-a","run-1"]')
            self.assertTrue(_until(lambda: seen))
            self.assertEqual(seen, [1], "the receipt was readable inside the callback, and it ran once")
            self.assertEqual(manager.pending_results()[0][1], b"done")
            with self.assertRaises(TypeError):
                RemoteBackgroundJobs(folder, runner=lambda *a, **k: {}, on_finished="not callable")


if __name__ == "__main__":
    unittest.main()
