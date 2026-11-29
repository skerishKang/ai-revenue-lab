"""Reserved quick-worker pool and PC FIFO bypass (no test-to-test imports)."""
from __future__ import annotations

from contextlib import nullcontext
import threading
from types import SimpleNamespace
import unittest

from kagent.local_agent_mesh_concurrency import (
    CONCURRENCY_ENV, DEFAULT_MAX_WORKERS, MAX_WORKERS_CEILING,
    concurrency_config, install_thread_hooks, run_concurrent,
)


class _IdleWorker:
    def __init__(self):
        self.last_round = "idle"
        self.idle_poll_max_seconds = 2

    def poll_once(self):
        return None

    def run_once(self):
        return None

    def line_observations(self):
        return {"line_blocked_total": 0, "line_cleared_total": 0}


class WorkerReservationTests(unittest.TestCase):
    def test_on_defaults_to_sixteen_and_explicit_count_stays_configurable(self):
        self.assertEqual(DEFAULT_MAX_WORKERS, 16)
        self.assertEqual(MAX_WORKERS_CEILING, 16)
        for raw, expected in (("on", 16), ("true", 16), ("16", 16),
                              ("8", 8), ("1", 1), ("999", 16)):
            self.assertEqual(concurrency_config({CONCURRENCY_ENV: raw}),
                             (True, expected))
        for raw in ("0", "-1", "word", "1.5"):
            self.assertEqual(concurrency_config({CONCURRENCY_ENV: raw}),
                             (False, DEFAULT_MAX_WORKERS))

    def test_four_of_sixteen_workers_are_exclusively_for_short_jobs(self):
        workers = [_IdleWorker() for _ in range(16)]
        stopped = threading.Event()
        stopped.set()
        run_concurrent(
            executor=workers[0], executor_kwargs={}, max_workers=16, idle=0.01,
            stop_event=stopped, worker_factory=lambda i: workers[i],
        )
        self.assertEqual([worker._short_only for worker in workers],
                         [False] * 12 + [True] * 4)

    def test_read_only_claim_never_issues_a_fifo_ticket_to_block_later_command(self):
        class _Polling:
            def __init__(self):
                self.jobs = [
                    SimpleNamespace(node_ref="node-parallel-261129", dispatch_id="read", kind="read"),
                    SimpleNamespace(node_ref="node-parallel-261129", dispatch_id="search",
                                    kind="command", read_only=True),
                    SimpleNamespace(node_ref="node-parallel-261129", dispatch_id="write",
                                    kind="command", read_only=False),
                ]

            def poll_once(self):
                return self.jobs.pop(0)

        executor = _Polling()
        install_thread_hooks(executor)
        read = executor.poll_once()
        search = executor.poll_once()
        command = executor.poll_once()
        self.assertIsInstance(executor._concurrency_gate(read), type(nullcontext()))
        self.assertIsInstance(executor._concurrency_gate(search), type(nullcontext()))
        # A read-only dispatch did not reserve ticket 0, so the command is ready.
        with executor._concurrency_gate(command):
            self.assertEqual(command.dispatch_id, "write")


if __name__ == "__main__":
    unittest.main()
