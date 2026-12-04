"""#9422: prior-epoch claims finish unconfirmed without an automatic rerun."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.pc_queue_failover_uncertain import result_for_prior_claim
from kagent.local_agent_oracle_mesh_executor import (
    OracleMeshDispatch, OracleMeshExecutor, OracleMeshExecutionOutcome,
)
from kagent.local_agent_queue_failover import is_prior_claim


def state_file(tmp_path, *, epoch=34, switched=1000, stamp=1001,
               target="oracle", connected=True):
    file = tmp_path / "supervisor.json"
    file.write_text(json.dumps({
        "schema": "padiem_mesh_failover/v1",
        "active_target": target, "route_target": target,
        "local_target": "oracle", "local_can_execute": connected,
        "epoch": epoch, "epoch_changed_at": switched, "ts": stamp,
    }), encoding="utf-8")
    env = {
        "PADIEM_MESH_FAILOVER_WIRING": "1",
        "MESH_FAILOVER_LOCAL_TARGET": "oracle",
        "MESH_FAILOVER_STATE_PATH": str(file),
    }
    return file, env


def dispatch(*, created=999, claimed=True, kind="command", read_only=False):
    return {
        "state": "pending", "nonce_sha256": "claimed" if claimed else None,
        "created_at": datetime.fromtimestamp(
            created, tz=timezone.utc).isoformat(),
        "kind": kind, "read_only": read_only,
    }


def test_default_off_does_not_intercept(tmp_path):
    _, env = state_file(tmp_path)
    job = dispatch()
    assert result_for_prior_claim(job, {"job_operation": {"op": "shell"}},
                                  environ={}, clock=lambda: 1002) is None
    env["PADIEM_MESH_FAILOVER_WIRING"] = "0"
    assert result_for_prior_claim(job, {}, environ=env, clock=lambda: 1002) is None


def test_only_pre_epoch_claimed_jobs_are_unconfirmed(tmp_path):
    _, env = state_file(tmp_path)
    job = dispatch()
    result = result_for_prior_claim(
        job, {"job_operation": {"op": "shell"}}, environ=env,
        clock=lambda: 1002,
    )
    assert result["code"] == "pc_failover_result_unconfirmed"
    assert result["status"] == "failed"
    assert result["automatic_retry"] is False
    assert "결과를 확인하지 못했습니다" in result["answer"]
    assert "실제로 바뀌었는지" in result["answer"]
    assert result_for_prior_claim(dispatch(created=1001), {}, environ=env,
                                  clock=lambda: 1002) is None
    assert result_for_prior_claim(dispatch(claimed=False), {}, environ=env,
                                  clock=lambda: 1002) is None
    read = result_for_prior_claim(dispatch(kind="read"), {}, environ=env,
                                  clock=lambda: 1002)
    assert "실제로 바뀌었는지" not in read["answer"]


def test_invalid_stale_and_wrong_target_never_confirm_new_execution(tmp_path):
    file, env = state_file(tmp_path)
    assert result_for_prior_claim(dispatch(), {}, environ=env,
                                  clock=lambda: 9999) is None
    file.write_text("{corrupt", encoding="utf-8")
    assert result_for_prior_claim(dispatch(), {}, environ=env,
                                  clock=lambda: 1002) is None
    state_file(tmp_path, target="com2")
    assert result_for_prior_claim(dispatch(), {}, environ=env,
                                  clock=lambda: 1002) is None
    state_file(tmp_path, connected=False)
    assert result_for_prior_claim(dispatch(), {}, environ=env,
                                  clock=lambda: 1002) is None


def test_executor_never_runs_pre_epoch_pc_command(tmp_path):
    now = time.time()
    _, env = state_file(tmp_path, switched=now - 2, stamp=now - 1)
    task = OracleMeshDispatch(
        dispatch_id="test", nonce="n", node_ref="node", file_path="path",
        command_id="cmd", run_id="run", kind="command",
        command_text="mutating command",
        created_at=datetime.fromtimestamp(
            now - 20, timezone.utc).isoformat(),
    )
    seen = []
    executor = OracleMeshExecutor.__new__(OracleMeshExecutor)
    executor._claim_gate = lambda: True
    executor.submit = lambda d, outcome: (
        seen.append((d, outcome)) or {"ok": True})
    executor._with_line_observations = lambda result: result
    executor._trace_command = lambda *args: (
        (_ for _ in ()).throw(AssertionError("old job must not execute")))
    with patch.dict("os.environ", env, clear=False):
        # Pass the controlled wall clock directly: this is the gate the
        # executor uses before it can contact a PC or start a lease.
        assert is_prior_claim(task, env, clock=lambda: now)
        output = executor._run_claimed(task)
    assert output == {"ok": True}
    assert len(seen) == 1
    assert isinstance(seen[0][1], OracleMeshExecutionOutcome)
    assert seen[0][1].termination == "no_reply"
    assert seen[0][1].exit_code is None
    assert "실제로 바뀌었는지" in seen[0][1].body.decode("utf-8")



def test_executor_rechecks_claim_gate_before_pc_execution(tmp_path):
    """The initial gate may close while the authenticated poll is in flight."""
    task = OracleMeshDispatch(
        dispatch_id="test", nonce="n", node_ref="node", file_path="path",
        command_id="cmd", run_id="run", kind="command",
        command_text="a command that must not execute",
    )
    seen = []
    executor = OracleMeshExecutor.__new__(OracleMeshExecutor)
    executor._claim_gate = lambda: False
    executor.submit = lambda d, outcome: (
        seen.append(outcome) or {"ok": True})
    executor._with_line_observations = lambda result: result
    executor._trace_command = lambda *args: (
        (_ for _ in ()).throw(AssertionError("inactive host executed a command")))
    assert executor._run_claimed(task) == {"ok": True}
    assert len(seen) == 1
    assert seen[0].termination == "no_reply"
    assert seen[0].exit_code is None

def test_owner_checked_chat_status_is_persistently_failed(tmp_path, monkeypatch):
    from app import mcp_gateway_shell as shell

    now = time.time()
    _, env = state_file(tmp_path, switched=now - 2, stamp=now - 1)
    seen = []

    class Store:
        async def fail_unconfirmed_pending_dispatch(self, *, dispatch_id):
            seen.append(("settle", dispatch_id))
            return True

        async def seal_connector_run(self, *, user_id, run_id, summary, status):
            seen.append(("seal", run_id, status))

    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(history_store=Store())))
    private = {"run_id": "run", "kind": "command",
               "job_operation": {"op": "shell"}}
    row = {**dispatch(created=now - 20), "dispatch_id": "job", "run_id": "run", "user_id": "u"}
    monkeypatch.setattr(shell, "_authorize_job", AsyncMock(return_value=private))
    monkeypatch.setattr(shell, "_dispatch_row", AsyncMock(return_value=row))
    with patch.dict("os.environ", env, clear=False):
        result = asyncio.run(shell._job_snapshot(
            request,
            identity={"user_id": "u", "device_id": "dev", "token_id": "token"},
            subject_id="subject", job_id="job", offset=0, length=1024,
        ))
    assert result["status"] == "failed"
    assert result["termination"] == "unconfirmed"
    assert result["persisted"] is True
    assert result["automatic_retry"] is False
    assert ("settle", "job") in seen
    assert ("seal", "run", "failed") in seen


def test_failed_settlement_does_not_claim_durable_end(tmp_path, monkeypatch):
    from app import mcp_gateway_shell as shell

    now = time.time()
    _, env = state_file(tmp_path, switched=now - 2, stamp=now - 1)

    class Store:
        async def fail_unconfirmed_pending_dispatch(self, *, dispatch_id):
            return False

    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(history_store=Store())))
    private = {"run_id": "run", "kind": "read"}
    row = {**dispatch(created=now - 20, kind="read"), "run_id": "run", "user_id": "u"}
    monkeypatch.setattr(shell, "_authorize_job", AsyncMock(return_value=private))
    monkeypatch.setattr(shell, "_dispatch_row", AsyncMock(return_value=row))
    with patch.dict("os.environ", env, clear=False), patch(
        "app.pc_queue_failover_uncertain.time.time", return_value=1002,
    ):
        result = asyncio.run(shell._job_snapshot(
            request,
            identity={"user_id": "u", "device_id": "dev", "token_id": "token"},
            subject_id="subject", job_id="job", offset=0, length=1024,
        ))
    assert result["status"] == "unavailable"
    assert result["persisted"] is False
    assert result["code"] == "pc_failover_result_unconfirmed"
