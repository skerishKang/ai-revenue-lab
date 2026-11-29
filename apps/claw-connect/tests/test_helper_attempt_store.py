"""Crash and replay tests against a real Windows child and private receipts."""
from concurrent.futures import Future
from dataclasses import replace
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

APP_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_ROOT.parents[1]
for source in (APP_ROOT, REPO_ROOT / "apps" / "korean-ai-code-agent" / "src",
               REPO_ROOT / "packages" / "padiem-ai-core"):
    if source.is_dir() and str(source) not in sys.path:
        sys.path.insert(0, str(source))

from claw_connect import background_jobs  # noqa: E402
from claw_connect.background_jobs import BackgroundJobs  # noqa: E402
from kagent.local_agent import LocalAgentDeviceProfile, LocalAgentPlatform, LocalCommandRequest, LocalRoot  # noqa: E402
from kagent.windows_local_executor import (  # noqa: E402
    DeterministicFakeWindowsExecutionAuthorizationPort,
    WindowsExecutableProfile,
    WindowsSubprocessLocalAgentRuntime,
)
import padiem_ai_core.output_store as output_store  # noqa: E402


pytestmark = pytest.mark.skipif(os.name != "nt", reason="requires a real Windows Job Object")
DISPATCH = "dsp_" + "a" * 32
NONCE = "b" * 32
OWNER = "fixture-owner"
CRASHED = 86
EFFECT = "effect.txt"
EFFECT_CODE = (
    "import os\n"
    "with open('effect.txt', 'ab', buffering=0) as marker:\n"
    "    marker.write(b'executed\\n')\n"
    "    os.fsync(marker.fileno())\n"
    "print('finished', flush=True)\n"
)


def _manager(root):
    device = LocalAgentDeviceProfile(
        device_id="fixture-device", workspace_ref="fixture-workspace",
        platform=LocalAgentPlatform.WINDOWS,
        roots=(LocalRoot(root_ref="test-root", windows_path=str(root)),),
    )
    profile = WindowsExecutableProfile(profile_ref="python", executable_path=sys.executable)
    authorization = DeterministicFakeWindowsExecutionAuthorizationPort(capability_refs=("process.execute",))
    runtime = WindowsSubprocessLocalAgentRuntime(
        device=device, executable_profiles=(profile,), authorization_port=authorization,
    )
    return BackgroundJobs(root / "jobs", runtime=runtime)


def _request():
    return LocalCommandRequest(
        request_id="fixture-request", run_id="fixture-run", device_id="fixture-device", root_ref="test-root",
        argv=(sys.executable, "-c", EFFECT_CODE), cwd_relative=".",
        requested_at=datetime(2026, 1, 1, tzinfo=timezone.utc), timeout_seconds=10,
    )


def _start(manager, *, nonce=NONCE, owner=OWNER, request=None):
    return manager.start(request or _request(), job_owner=owner, dispatch_id=DISPATCH, nonce=nonce)


def _wait_for(check, failure):
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.02)
    raise AssertionError(failure)


def _effect(root):
    marker = root / EFFECT
    return marker.read_bytes() if marker.exists() else b""


def _crash_worker(root, stage):
    manager = _manager(root)
    if stage == "before-admit":
        replace_record = output_store.os.replace

        def interrupt_publish(source, destination):
            if Path(destination).name == DISPATCH + ".attempt.json":
                # Crash with the temporary receipt written and the lock held.
                os._exit(CRASHED)
            return replace_record(source, destination)

        output_store.os.replace = interrupt_publish
    elif stage == "after-admit":
        admit = manager._attempts.admit

        def interrupt_admission(*args, **kwargs):
            admit(*args, **kwargs)
            os._exit(CRASHED)

        manager._attempts.admit = interrupt_admission
    elif stage == "after-fence":
        fence = manager._attempts.fence_start

        def interrupt_fence(*args, **kwargs):
            assert fence(*args, **kwargs)
            os._exit(CRASHED)

        manager._attempts.fence_start = interrupt_fence
    else:
        launch = background_jobs.launch_job_bound_process

        def interrupt_launch(*args, **kwargs):
            bound = launch(*args, **kwargs)
            if stage == "after-start-record":
                manager._attempts.record_started(DISPATCH)
            _wait_for(lambda: _effect(root) == b"executed\n", "the child never wrote its marker")
            # Keep the Job Object handle in this frame until hard process exit.
            assert not bound.job.closed
            os._exit(CRASHED)

        background_jobs.launch_job_bound_process = interrupt_launch
    _start(manager)
    raise AssertionError("the crash point was not reached")


@pytest.mark.parametrize(("stage", "before_retry", "after_retry", "marker_present"), [
    ("before-admit", None, "done", False),
    ("after-admit", "accepted", "done", False),
    ("after-fence", "uncertain", "uncertain", False),
    ("before-launch-reply", "uncertain", "uncertain", True),
    ("after-start-record", "uncertain", "uncertain", True),
])
def test_hard_exit_during_admission_or_launch(tmp_path, stage, before_retry, after_retry, marker_present):
    crashed = subprocess.run(
        [sys.executable, __file__, str(tmp_path), stage], capture_output=True, text=True, timeout=15,
    )
    assert crashed.returncode == CRASHED, crashed.stderr
    manager = _manager(tmp_path)
    original = manager.list(OWNER)
    assert [row["state"] for row in original] == ([] if before_retry is None else [before_retry])
    assert _effect(tmp_path) == (b"executed\n" if marker_present else b"")
    if after_retry == "uncertain":
        assert manager.status(DISPATCH)["exit_code"] is None

    first = _start(manager)
    second = _start(manager)
    assert first["job_id"] == second["job_id"] == DISPATCH
    if original:
        assert first["accepted_at"] == second["accepted_at"] == original[0]["accepted_at"]
    _wait_for(lambda: manager.status(DISPATCH)["state"] == after_retry, "retry did not settle")
    reopened = _manager(tmp_path)
    assert _start(reopened)["state"] == after_retry
    assert [row["job_id"] for row in reopened.list(OWNER)] == [DISPATCH]
    assert [p.name for p in (tmp_path / "jobs").glob("*.attempt.json")] == [DISPATCH + ".attempt.json"]
    assert _effect(tmp_path) == (b"executed\n" if marker_present or after_retry == "done" else b"")
    if after_retry == "done":
        assert reopened.status(DISPATCH)["exit_code"] == 0
        assert reopened.output(DISPATCH, 0, 30).strip() == "finished"


def test_two_managers_share_one_start_fence(tmp_path):
    first, second = _manager(tmp_path), _manager(tmp_path)
    ready = threading.Barrier(2, timeout=5)

    def start(manager, result):
        try:
            ready.wait()
            result.set_result(_start(manager))
        except Exception as exc:
            result.set_exception(exc)

    futures = [Future(), Future()]
    for manager, future in zip((first, second), futures, strict=True):
        threading.Thread(target=start, args=(manager, future), daemon=True).start()
    receipts = [future.result(timeout=10) for future in futures]
    assert {receipt["job_id"] for receipt in receipts} == {DISPATCH}
    assert len({receipt["accepted_at"] for receipt in receipts}) == 1
    _wait_for(lambda: first.status(DISPATCH)["state"] == "done", "single child did not finish")
    assert len(second.list(OWNER)) == 1
    assert _effect(tmp_path) == b"executed\n"


def test_replay_cannot_change_owner_claim_or_command(tmp_path):
    manager = _manager(tmp_path)
    _start(manager)
    _wait_for(lambda: manager.status(DISPATCH)["state"] == "done", "first child did not finish")
    reopened = _manager(tmp_path)
    for changed in (
        {"nonce": "c" * 32},
        {"owner": "different-owner"},
        {"request": replace(_request(), argv=(sys.executable, "-c", "raise SystemExit(12)"))},
    ):
        with pytest.raises(ValueError, match="helper attempt identity mismatch"):
            _start(reopened, **changed)
    assert reopened.list("different-owner") == []
    assert _start(reopened)["state"] == "done"
    assert _effect(tmp_path) == b"executed\n"


if __name__ == "__main__":
    _crash_worker(Path(sys.argv[1]), sys.argv[2])
