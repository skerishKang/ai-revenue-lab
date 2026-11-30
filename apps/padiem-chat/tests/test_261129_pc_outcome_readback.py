"""#22/#29 — stop says how to confirm, and a finished job stays re-readable."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app import mcp_gateway_shell as shell


class _History:
    def __init__(self, count: int) -> None:
        self.count = count

    async def cancel_oracle_mesh_dispatches_for_run(self, *, user_id, run_id):
        return self.count


def _request(count: int):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        history_store=_History(count),
    )))


def _patched(monkeypatch, *, state: str):
    async def authorize(request, *, identity, job_id, require_receipt=True, allow_read=False):
        return {"run_id": "run_1", "device_id": "dev_1"}

    async def row(request, *, uid, dispatch_id):
        return {"dispatch_id": dispatch_id, "run_id": "run_1", "state": state}

    monkeypatch.setattr(shell, "_authorize_job", authorize)
    monkeypatch.setattr(shell, "_dispatch_row", row)


def test_a_requested_stop_says_how_to_confirm_it(monkeypatch):
    _patched(monkeypatch, state="pending")
    result = asyncio.run(shell.execute_pc_shell_stop(
        _request(1), identity={"user_id": "u", "device_id": "dev_1"}, job_id="j1",
    ))
    assert result["step"] == "requested"
    assert result["stop_confirmed"] is False
    assert "pc_shell_read(job_id)" in result["next"]
    assert "termination=cancelled" in result["next"]


def test_an_unconfirmed_stop_still_says_how_to_check(monkeypatch):
    _patched(monkeypatch, state="pending")
    result = asyncio.run(shell.execute_pc_shell_stop(
        _request(0), identity={"user_id": "u", "device_id": "dev_1"}, job_id="j1",
    ))
    assert result["step"] == "not_confirmed"
    assert result["stop_confirmed"] is False
    assert "pc_shell_read(job_id)" in result["next"]


def test_a_finished_job_says_it_is_already_done(monkeypatch):
    _patched(monkeypatch, state="done")
    result = asyncio.run(shell.execute_pc_shell_stop(
        _request(1), identity={"user_id": "u", "device_id": "dev_1"}, job_id="j1",
    ))
    assert result["status"] == "completed"
    assert result["step"] == "already_finished"


def test_lost_output_keeps_the_exit_code_and_points_at_a_reread():
    result = shell._terminal_without_output(
        {"status": "completed", "job_id": "j1", "exit_code": 3,
         "termination": "exited", "output": "", "output_ref": None},
        "pc_output_unavailable",
    )
    assert result["exit_code"] == 3
    assert result["termination"] == "exited"
    assert result["job_id"] == "j1"
    assert result["code"] == "pc_output_unavailable"
    assert "같은 job_id" in result["next"]
