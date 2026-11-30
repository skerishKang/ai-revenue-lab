"""#9124 - user helper commands bypass the SYSTEM console lock, not SYSTEM commands."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from types import SimpleNamespace
import threading
import time

from kagent.local_agent_oracle_background_shell import run_background_with_console


@dataclass
class Dispatch:
    dispatch_id: str
    user_mode: bool
    node_ref: str = "same-pc"
    command_text: str = "echo demo"
    kind: str = "command"
    shell_detached: bool = False


class Executor:
    def __init__(self):
        self.lock = threading.Lock()
        self.guard = threading.Lock()
        self.spans = {}

    def start_lease_renewal(self, _dispatch):
        return None

    def _node_execution_lock(self, _dispatch):
        return self.lock

    def _cancel_probe(self, _dispatch):
        return lambda: False

    def _mark_active(self, _dispatch):
        return None

    def _clear_active(self, _dispatch):
        return None

    def _execute_command(self, dispatch, **_kwargs):
        start = time.monotonic()
        time.sleep(0.06)
        end = time.monotonic()
        with self.guard:
            self.spans[dispatch.dispatch_id] = (start, end)
        return SimpleNamespace(termination="exited", exit_code=0, body=b"ok", helper_receipt=None)


def _run(executor, user_mode, command_text="echo demo"):
    ids = ("dsp_" + "1" * 32, "dsp_" + "2" * 32)
    dispatches = [Dispatch(id, user_mode=user_mode, command_text=command_text) for id in ids]
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run_background_with_console, executor, item,
                               cancel_probe=lambda: False) for item in dispatches]
        results = [future.result(timeout=5) for future in futures]
    assert all(result["exit_code"] == 0 for result in results)
    first, second = (executor.spans[id] for id in ids)
    return max(first[0], second[0]) < min(first[1], second[1])


def test_two_user_helper_jobs_on_same_pc_overlap():
    assert _run(Executor(), user_mode=True)


def test_two_system_jobs_on_same_pc_remain_serial():
    assert not _run(Executor(), user_mode=False)


def test_user_session_still_shares_pc_console():
    assert not _run(Executor(), user_mode=True, command_text='{"shell":"session"}')
