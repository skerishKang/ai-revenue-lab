"""#9124 - a job waiting in a PC's line can be taken out of it with the existing stop tool.

Fake stores and the real stop code. A job nobody claimed yet is removed from the line by the stop
itself and the answer says it never ran; a job already claimed and waiting for its turn keeps the
existing "stop requested" answer, because only the PC can end it. A waiting job's answer offers
both choices: keep waiting, or cancel. Every call has a time bound and no test imports another test.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app import mcp_gateway_shell as shell
from app.pc_queue_line import wait_answer

USER = "usr_" + "c" * 32
DEVICE = "dev_" + "e" * 24
RUN = "run-wait-cancel"
JOB = "dsp_" + format(5, "032x")


def _run(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, 10))


class _Store:
    """The two things the stop tool asks the store: cancel a run's dispatches, read a row."""

    def __init__(self, row, *, removes):
        self.row, self.removes, self.cancelled = row, removes, 0

    async def cancel_oracle_mesh_dispatches_for_run(self, *, user_id, run_id):
        assert (user_id, run_id) == (USER, RUN)
        self.cancelled += 1
        if self.removes:
            self.row.update(state="failed", termination="cancelled")
        else:
            self.row.update(termination="cancelled")  # a claimed row stays pending until the PC ends it
        return 1


@pytest.fixture
def stop_env(monkeypatch):
    holder = {}

    async def authorize(_request, **_kwargs):
        return {"run_id": RUN, "device_id": DEVICE}

    async def dispatch_row(_request, *, uid, dispatch_id):
        return dict(holder["row"])

    monkeypatch.setattr(shell, "_authorize_job", authorize)
    monkeypatch.setattr(shell, "_dispatch_row", dispatch_row)

    def make(row, *, removes):
        holder["row"] = {"run_id": RUN, "state": "pending", **row}
        store = _Store(holder["row"], removes=removes)
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(history_store=store)))
        return request, store

    return make


def _stop(request):
    return _run(shell.execute_pc_shell_stop(
        request, identity={"user_id": USER, "device_id": DEVICE, "token_id": "mcp_" + "1" * 32}, job_id=JOB))


def test_stopping_a_job_that_waits_in_the_line_removes_it_and_says_it_never_ran(stop_env):
    request, store = stop_env({"claimed": False}, removes=True)
    result = _stop(request)
    assert store.cancelled == 1
    assert result["status"] == "stopping" and result["stop_confirmed"] is True
    assert result["step"] == "removed_from_line" and result["job_id"] == JOB
    assert "실행되지 않았습니다" in result["answer"] and "계속 실행" not in result["answer"]


def test_stopping_a_job_the_pc_already_holds_keeps_the_stop_requested_answer(stop_env):
    request, store = stop_env({"claimed": True}, removes=False)
    result = _stop(request)
    assert result["status"] == "stopping" and result["stop_confirmed"] is False
    assert result["step"] == "requested"


def test_a_waiting_job_the_store_did_not_remove_is_not_reported_as_removed(stop_env):
    request, _store = stop_env({"claimed": False}, removes=False)
    assert _stop(request)["status"] == "stopping"


def test_a_finished_job_is_not_stopped_again(stop_env):
    request, store = stop_env({"claimed": True, "state": "done"}, removes=True)
    result = _stop(request)
    assert result["step"] == "already_finished" and store.cancelled == 0


def test_a_waiting_job_offers_both_choices_and_a_running_one_does_not():
    queued = wait_answer("queued", {"queue_position": 2, "queued_seconds": 80})
    assert "계속 기다리거나" in queued and "pc_shell_stop" in queued
    assert "계속 기다리거나" not in wait_answer("running", {"queued_seconds": 30})
