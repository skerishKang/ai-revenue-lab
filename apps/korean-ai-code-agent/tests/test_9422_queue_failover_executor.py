"""#9422: executor must never run an old or fenced claim."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import time
from pathlib import Path
from unittest.mock import patch

from kagent.local_agent_oracle_mesh_executor import (
    OracleMeshDispatch, OracleMeshExecutor, OracleMeshExecutionOutcome,
)
from kagent.local_agent_queue_failover import is_prior_claim, outcome_text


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

def test_read_only_marked_shell_still_warns_before_retry():
    class Shell:
        kind = "command"
        read_only = True

    assert "실제로 바뀌었는지" in outcome_text(Shell())

