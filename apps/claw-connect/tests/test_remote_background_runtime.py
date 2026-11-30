"""Actual Mesh executor scheduling, with only the PC/network ports substituted."""
import hashlib
import json
import threading
import time
from types import SimpleNamespace

import pytest

from claw_connect.background_jobs import RemoteBackgroundJobs
import padiem_ai_core.pc_background as pc_background
from kagent.local_agent_oracle_mesh_executor import (
    CANCEL_PATH, LEASE_RENEW_PATH, POLL_PATH, RESULT_PATH,
    OracleMeshChannelRefused, OracleMeshExecutor,
)


def dispatch(number=1, *, node="node-a", owner="sub_alice", kind="command"):
    return {
        "dispatch_id": "dispatch-%s" % number, "nonce": "nonce-%s" % number,
        "node_ref": node, "file_path": "readme.txt", "command_id": "command-%s" % number,
        "run_id": "run-a", "kind": kind, "command_text": "approved-file-operation",
        "background": True, "owner_ref": owner,
    }


class Channel:
    def __init__(self, rows):
        self.rows = list(rows)
        self.results = []
        self.renewed = threading.Event()
        self.cancel = False
        self.fail_result_once = False

    def __call__(self, path, payload):
        if path == POLL_PATH:
            return 200, {"ok": True, "dispatch": self.rows.pop(0) if self.rows else None}
        if path == LEASE_RENEW_PATH:
            self.renewed.set()
            return 200, {"ok": True}
        if path == CANCEL_PATH:
            return 200, {"ok": True, "cancelled": self.cancel}
        if path == RESULT_PATH:
            self.results.append(dict(payload))
            if self.fail_result_once:
                self.fail_result_once = False
                return 503, {"ok": False}
            return 200, {"ok": True}
        return 200, {"ok": True, "working": False}


class CommandPort:
    def __init__(self):
        self.called = threading.Event()
        self.release = threading.Event()
        self.calls = []

    def run_command(self, **kwargs):
        self.calls.append(kwargs)
        self.called.set()
        while not self.release.wait(.005):
            if kwargs["cancel_probe"]():
                return SimpleNamespace(termination="cancelled", exit_code=None, output=b"stopped")
        return SimpleNamespace(termination="exited", exit_code=0, output=b"complete result")


class ReadPort:
    def __init__(self):
        self.calls = []

    def read_bytes(self, **kwargs):
        self.calls.append(kwargs)
        return b"approved read"


def executor(tmp_path, channel, command=None, read=None):
    return OracleMeshExecutor(
        chat_origin="https://chat.example", channel_secret="synthetic-test-channel-credential",
        transport=channel, read_port=read or ReadPort(), command_port=command or CommandPort(),
        pending_dir=str(tmp_path),
    )


def ready(manager, timeout=3):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        results = manager.pending_results()
        if results:
            return results
        time.sleep(.005)
    raise AssertionError("background execution did not finish")


def test_real_executor_returns_while_command_runs_keeps_lease_and_retries_same_output(tmp_path, monkeypatch):
    monkeypatch.setattr("kagent.local_agent_oracle_mesh_executor.RENEW_INTERVAL_SECONDS", .01)
    channel, command = Channel([dispatch()]), CommandPort()
    runtime = executor(tmp_path, channel, command)
    started = runtime.run_once()
    assert started == {"ok": True, "background": True, "job_id": "dispatch-1", "state": "running"}
    assert command.called.wait(1)
    assert channel.renewed.wait(1), "background command must retain its queue lease"
    assert runtime.active_dispatch_ids() == ("dispatch-1",)
    # Another poll round can complete while the selected PC command is still waiting.
    assert runtime.run_once() is None
    assert len(command.calls) == 1
    assert command.calls[0]["timeout_seconds"] is None
    command.release.set()
    ready(runtime._background_manager())
    assert not runtime.active_dispatch_ids()
    channel.fail_result_once = True
    failed = runtime.run_once()
    assert failed["resend_pending"] is True
    assert runtime.run_once()["ok"] is True
    assert len(command.calls) == 1
    assert channel.results[0] == channel.results[1]
    assert channel.results[0]["content_utf8"] == "complete result"
    assert runtime._background_manager().pending_results() == []


def test_same_pc_serializes_while_other_pc_progresses_and_owner_stop_is_preserved(tmp_path):
    channel, command = Channel([dispatch(1), dispatch(2), dispatch(3, node="node-b")]), CommandPort()
    runtime = executor(tmp_path, channel, command)
    runtime.run_once()
    assert command.called.wait(1)
    runtime.run_once()
    runtime.run_once()
    end = time.monotonic() + 1
    while len(command.calls) < 2 and time.monotonic() < end:
        time.sleep(.005)
    assert {call["dispatch_id"] for call in command.calls} == {"dispatch-1", "dispatch-3"}
    assert set(runtime.active_dispatch_ids()) == {"dispatch-1", "dispatch-3"}
    channel.cancel = True
    end = time.monotonic() + 2
    while len(runtime._background_manager().pending_results()) < 3 and time.monotonic() < end:
        time.sleep(.005)
    outcomes = runtime._background_manager().pending_results()
    assert len(outcomes) == 3
    assert all(record["termination"] == "cancelled" for record, _ in outcomes)
    assert not runtime.active_dispatch_ids()


def test_background_read_uses_existing_read_port_without_command_fallback(tmp_path):
    channel, command, read = Channel([dispatch(kind="read")]), CommandPort(), ReadPort()
    runtime = executor(tmp_path, channel, command, read)
    assert runtime.run_once()["job_id"] == "dispatch-1"
    ready(runtime._background_manager())
    assert runtime.run_once()["ok"] is True
    assert channel.results[0]["content_utf8"] == "approved read"
    assert read.calls == [{"node_ref": "node-a", "file_path": "readme.txt"}]
    assert command.calls == []


@pytest.mark.parametrize("change", [
    {"background": "true"}, {"owner_ref": None}, {"background": True, "kind": "desktop"},
])
def test_untrusted_background_shape_is_refused_before_execution(tmp_path, change):
    row = {**dispatch(), **change}
    channel, command = Channel([row]), CommandPort()
    runtime = executor(tmp_path, channel, command)
    with pytest.raises(OracleMeshChannelRefused):
        runtime.run_once()
    assert not command.calls


def test_remote_receipts_are_owner_scoped_and_restart_never_replays(tmp_path):
    calls = []
    def run(payload, *, cancel_probe):
        calls.append(payload["dispatch_id"])
        return {"termination": "exited", "exit_code": 0, "body": "기록".encode("utf-8")}
    manager = RemoteBackgroundJobs(tmp_path, runner=run)
    owner = '["sub_alice","node-a","run-a"]'
    other = '["sub_bob","node-a","run-a"]'
    manager.start(dispatch(), owner=owner)
    ready(manager)
    assert manager.output("dispatch-1", 0, 100, owner=owner) == "기록"
    assert manager.list(owner)[0]["job_id"] == "dispatch-1"
    assert manager.list(other) == []
    for read in [
        lambda: manager.status("dispatch-1", owner=other),
        lambda: manager.output("dispatch-1", 0, 100, owner=other),
        lambda: manager.kill("dispatch-1", owner=other),
    ]:
        with pytest.raises(KeyError):
            read()
    restored = RemoteBackgroundJobs(tmp_path, runner=run)
    assert restored.pending_results()[0][1] == "기록".encode("utf-8")
    assert restored.start({**dispatch(), "nonce": "reclaimed-nonce"}, owner=owner)["state"] == "done"
    assert calls == ["dispatch-1"]
    assert restored.pending_results()[0][0]["dispatch"]["nonce"] == "nonce-1"


def test_interrupted_remote_receipt_is_failed_and_never_reexecuted(tmp_path):
    entered, release = threading.Event(), threading.Event()
    calls = []
    def run(payload, *, cancel_probe):
        calls.append(payload["dispatch_id"])
        entered.set()
        release.wait(2)
        return {"termination": "exited", "exit_code": 0, "body": b"done"}
    manager = RemoteBackgroundJobs(tmp_path, runner=run)
    manager.start(dispatch(), owner="owner")
    assert entered.wait(1)
    # Simulate restart from a durable running receipt; no process is spawned again.
    restored = RemoteBackgroundJobs(tmp_path, runner=run)
    assert restored.status("dispatch-1", owner="owner")["state"] == "failed"
    assert restored.start(dispatch(), owner="owner")["state"] == "failed"
    assert calls == ["dispatch-1"]
    release.set()


def test_local_job_kill_requests_existing_remote_cancellation_probe(tmp_path):
    entered = threading.Event()
    def run(payload, *, cancel_probe):
        entered.set()
        end = time.monotonic() + 2
        while not cancel_probe() and time.monotonic() < end:
            time.sleep(.005)
        return {"termination": "cancelled", "exit_code": None, "body": b""}
    manager = RemoteBackgroundJobs(tmp_path, runner=run)
    manager.start(dispatch(), owner="owner")
    assert entered.wait(1)
    assert manager.kill("dispatch-1", owner="owner") is True
    assert ready(manager)[0][0]["state"] == "killed"
    assert manager.kill("dispatch-1", owner="owner") is False


def test_receipt_retention_uses_seven_day_boundary_and_keeps_running(tmp_path):
    now = 2_000_000_000.0
    retention = 7 * 24 * 60 * 60
    manager = RemoteBackgroundJobs(
        tmp_path, runner=lambda *_args, **_kwargs: {}, retention_seconds=retention,
        clock=lambda: now,
    )
    assert manager.retention_seconds == retention

    def receipt(job_id, *, state, finished_at, owner):
        row = {
            "job_id": job_id, "owner": owner, "dispatch": {"dispatch_id": job_id},
            "state": state, "started_at": now - retention - 100,
            "finished_at": finished_at, "termination": "exited", "exit_code": 0,
            "delivered": True, "output_size": 4, "cancel_requested": False,
        }
        manager._atomic(manager._path(job_id, owner, ".log"), b"data")
        manager._save(row)
        return manager._path(job_id, owner, ".json")

    expired = receipt("expired", state="done", finished_at=now - retention - 1,
                      owner='["alice","node","run"]')
    boundary = receipt("boundary", state="failed", finished_at=now - retention,
                       owner='["alice","node","run"]')
    fresh = receipt("fresh", state="done", finished_at=now - retention + 1,
                    owner='["alice","node","run"]')
    running = receipt("running", state="running", finished_at=now - retention - 10,
                      owner='["alice","node","run"]')

    assert manager.cleanup_expired(now=now) == 4
    assert not expired.exists()
    assert not boundary.exists()
    assert fresh.exists() and manager._path("fresh", '["alice","node","run"]', ".log").exists()
    assert running.exists() and manager._path("running", '["alice","node","run"]', ".log").exists()


def test_account_deletion_removes_running_jobs_for_one_owner_only(tmp_path):
    release = threading.Event()
    started = {
        "dispatch-1": threading.Event(),
        "dispatch-2": threading.Event(),
    }

    def run(payload, *, cancel_probe):
        started[payload["dispatch_id"]].set()
        release.wait(2)
        return {"termination": "exited", "exit_code": 0, "body": b"private output"}

    manager = RemoteBackgroundJobs(tmp_path, runner=run)
    alice = '["alice","node-a","run-a"]'
    bob = '["bob","node-b","run-b"]'
    manager.start(dispatch(1), owner=alice)
    manager.start(dispatch(2, owner="sub_bob"), owner=bob)
    assert started["dispatch-1"].wait(1)
    assert started["dispatch-2"].wait(1)

    assert pc_background.delete_account_background_jobs(tmp_path, "alice") == 1
    assert manager._path("dispatch-1", alice, ".json").exists() is False
    assert manager._path("dispatch-1", alice, ".log").exists() is False
    assert manager._path("dispatch-2", bob, ".json").exists()
    assert manager._path("dispatch-2", bob, ".log").exists()

    release.set()
    end = time.monotonic() + 2
    while manager.active and time.monotonic() < end:
        time.sleep(.005)
    assert manager._path("dispatch-1", alice, ".json").exists() is False
    assert manager._path("dispatch-2", bob, ".json").exists()


def test_cleanup_cli_reports_count_and_returns_nonzero_on_error(tmp_path, monkeypatch, capsys):
    assert pc_background.cleanup_expired_main(["--directory", str(tmp_path)]) == 0
    assert capsys.readouterr().out.strip() == "claw_background_cleanup_files_removed=0"

    def fail(*_args, **_kwargs):
        raise OSError("filesystem details are not part of the cleanup report")

    monkeypatch.setattr(pc_background, "cleanup_expired_background_jobs", fail)
    assert pc_background.cleanup_expired_main(["--directory", str(tmp_path)]) == 1
    assert capsys.readouterr().out == ""


def test_deleted_account_tombstone_blocks_future_background_jobs(tmp_path):
    manager = RemoteBackgroundJobs(
        tmp_path, runner=lambda *_args, **_kwargs: {
            "termination": "exited", "exit_code": 0, "body": b""
        },
    )
    assert pc_background.delete_account_background_jobs(tmp_path, "alice") == 0
    with pytest.raises(ValueError, match="deleted"):
        manager.start(dispatch(), owner='["alice","node-a","run-a"]')


def test_background_receipts_follow_the_shared_output_retention_setting(tmp_path, monkeypatch):
    monkeypatch.setenv("PADIEM_OUTPUT_STORE_RETENTION_SECONDS", "3600")
    manager = RemoteBackgroundJobs(tmp_path / "jobs", runner=lambda *_args, **_kwargs: {})
    assert manager.retention_seconds == 3600
    assert pc_background.configured_retention_seconds() == manager.retention_seconds


@pytest.mark.parametrize("staged", [False, True])
def test_completed_output_survives_interrupted_receipt_and_aged_cleanup(tmp_path, staged):
    body = b"real command output"
    now = 2_000_000_000.0
    owner = '["alice","node-a","run-a"]'

    def no_execution(*_args, **_kwargs):
        pytest.fail("persisted PC work must not execute again")

    manager = RemoteBackgroundJobs(tmp_path, runner=no_execution, clock=lambda: now)
    row = {
        "job_id": "dispatch-1", "owner": owner, "dispatch": dispatch(),
        "state": "running", "started_at": now - 20, "finished_at": None,
        "termination": None, "exit_code": None, "delivered": False,
        "output_size": 0, "cancel_requested": False,
        "completion": {
            "state": "done", "termination": "exited", "exit_code": 0,
            "output_size": len(body), "output_sha256": hashlib.sha256(body).hexdigest(),
            "finished_at": now - 10,
        },
    }
    manager._save(row)
    log = manager._path("dispatch-1", owner, ".log")
    (log.with_suffix(".log.tmp") if staged else log).write_bytes(body)
    restored = RemoteBackgroundJobs(tmp_path, runner=no_execution, clock=lambda: now)
    expiry = now + restored.retention_seconds
    assert restored.cleanup_expired(now=expiry) == 0
    [(receipt, exact_output)] = restored.pending_results()
    assert receipt["state"] == "done" and receipt["termination"] == "exited" and receipt["exit_code"] == 0
    assert receipt["dispatch"]["nonce"] == "nonce-1" and exact_output == body
    restored.acknowledge("dispatch-1", owner=owner)
    assert restored.cleanup_expired(now=expiry) == 2


def test_background_resends_spooled_result_after_executor_restart(tmp_path):
    channel, command = Channel([dispatch()]), CommandPort()
    command.release.set()
    before = executor(tmp_path, channel, command)
    assert before.run_once()["job_id"] == "dispatch-1"
    ready(before._background_manager())
    channel.fail_result_once = True
    assert before.run_once()["resend_pending"] is True
    restarted = executor(tmp_path, channel, command)
    assert restarted.load_pending() is True
    assert restarted.run_once()["ok"] is True
    assert channel.results[0] == channel.results[1]
    assert channel.results[1]["content_utf8"] == "complete result"
    assert len(command.calls) == 1
    assert restarted._background_manager().pending_results() == []


def test_corrupt_output_is_retained_without_a_false_delivery(tmp_path):
    def run(*_args, **_kwargs):
        return {"termination": "exited", "exit_code": 0, "body": b"original"}

    manager = RemoteBackgroundJobs(tmp_path, runner=run)
    owner = '["alice","node-a","run-a"]'
    manager.start(dispatch(), owner=owner)
    ready(manager)
    log = manager._path("dispatch-1", owner, ".log")
    log.write_bytes(b"modified")
    assert manager.pending_results() == []
    assert manager.cleanup_expired(now=time.time() + manager.retention_seconds + 1) == 0
    assert log.read_bytes() == b"modified"
    log.write_bytes(b"original")
    [(receipt, original)] = manager.pending_results()
    assert receipt["delivered"] is False and original == b"original"
