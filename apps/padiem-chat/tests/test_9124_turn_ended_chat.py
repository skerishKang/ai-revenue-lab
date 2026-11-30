"""#9124 - the Chat side of "a PC that wakes up late does not run what the conversation stored".

Fake stores and the real Chat code. A Chat PC turn marks the dispatch it stages so the queue can
tell when that turn is over; a row the queue skipped for that reason reads back as the one
sentence the user is owed, in every place a job is read. No import from another test module and
every call has a time bound.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import mcp_browser_job
from app import mcp_gateway_shell as shell
from app import oracle_mesh_read_return_routes as routes
from app.pc_dispatch_ttl import chat_pc_dispatch_ttl, turn_bound_argument
from app.pc_dispatch_wait import (
    SKIPPED_TURN_ENDED, SKIPPED_TURN_ENDED_ANSWER, dispatch_expired, pc_wait_block, turn_ended,
)
from _support.pc_read_dispatch import (
    _History, _SignedRequest, _state, _base_payload, _dispatch, SUBJECT, RUN, DEVICE, READ_CALL,
)

SENTENCE = "PC가 늦게 켜져서 이 작업은 하지 않았어요"
NOW = datetime(2026, 11, 30, 3, 0, tzinfo=timezone.utc)


def _run(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, 10))


def _skipped(**extra):
    """What the queue answers for a row it settled because the turn ended first."""
    return {"state": "failed", "termination": SKIPPED_TURN_ENDED, "claimed": False,
            "expires_at": (NOW + timedelta(minutes=9)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"), **extra}


# ------------------------------------------------------------------ marking the row

class _Flagged:
    _mesh_turn_bound = True


class _Plain:
    pass


def test_a_chat_turn_marks_its_row_only_for_a_store_that_keeps_the_turn_end():
    @chat_pc_dispatch_ttl
    async def inside(store):
        return turn_bound_argument(store)

    assert _run(inside(_Flagged())) == {"turn_bound": True}
    assert _run(inside(_Plain())) == {}
    assert turn_bound_argument(_Flagged()) == {}  # no Chat turn behind this call


def test_the_signed_chat_route_stages_a_turn_bound_row(monkeypatch):
    history = _History()
    history._mesh_turn_bound = True
    state = _state(monkeypatch, history)
    status, body = _dispatch(state, _base_payload())
    assert status == 200 and body["ok"] is True
    assert next(iter(history.rows.values())).get("turn_bound") is True


def test_a_store_that_cannot_keep_the_turn_end_gets_the_old_call(monkeypatch):
    history = _History()
    state = _state(monkeypatch, history)
    status, _body = _dispatch(state, _base_payload())
    assert status == 200
    assert "turn_bound" not in next(iter(history.rows.values()))


# ------------------------------------------------------------------ reading the row

def test_a_skipped_row_is_expired_even_though_its_delivery_window_is_still_open():
    row = _skipped()
    assert turn_ended(row) is True and dispatch_expired(row, now=NOW) is True
    wait = pc_wait_block(row, now=NOW)
    assert wait["state"] == "expired" and wait["code"] == SKIPPED_TURN_ENDED
    assert (wait["position"], wait["queue_size"], wait["eta_seconds"]) == (None, None, None)


@pytest.mark.parametrize("row", [
    {"state": "failed", "termination": "exited"},
    {"state": "failed", "termination": "cancelled"},
    {"state": "pending", "termination": SKIPPED_TURN_ENDED},
    {"state": "done", "termination": SKIPPED_TURN_ENDED},
])
def test_only_a_failed_row_with_that_termination_counts_as_skipped(row):
    assert turn_ended(row) is False
    assert "code" not in pc_wait_block({**row, "claimed": True}, now=NOW)


def test_the_answer_is_the_one_sentence_the_user_was_promised():
    assert SKIPPED_TURN_ENDED_ANSWER == SENTENCE


FILES_SCOPE = {"version": 1, "requested": "files", "admitted": "files",
               "source": "declared", "ops": ["list", "read"], "app_id": "padiem-chat"}


def _job_status(state, history, mutate):
    request = _SignedRequest(state, {"subject_id": SUBJECT, "run_id": RUN, "device_id": DEVICE,
                                     "mode": "job_start", "operation": {"op": "read", "path": "notes.txt"},
                                     "tool_call_ref": READ_CALL}, scope=FILES_SCOPE)
    started = json.loads(_run(routes.oracle_mesh_engine_chat_files_call(request)).body)
    job_id = started["result"]["job_id"]
    history.rows[job_id].update(mutate)
    request = _SignedRequest(state, {"subject_id": SUBJECT, "run_id": RUN, "device_id": DEVICE,
                                     "mode": "job_status", "job_id": job_id}, scope=FILES_SCOPE)
    response = _run(routes.oracle_mesh_engine_chat_files_call(request))
    return response.status_code, json.loads(response.body)["result"]


def test_the_engine_job_status_says_the_sentence_and_not_the_expiry_text(monkeypatch):
    history = _History()
    status, result = _job_status(_state(monkeypatch, history), history, _skipped())
    assert status == 200
    assert result["state"] == "failed" and result["code"] == SKIPPED_TURN_ENDED
    assert result["answer"] == SENTENCE and "만료" not in result["answer"]
    assert result["wait"]["state"] == "expired" and result["wait"]["code"] == SKIPPED_TURN_ENDED


def test_an_ordinary_expiry_keeps_its_own_code_and_text(monkeypatch):
    history = _History()
    stale = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    status, result = _job_status(_state(monkeypatch, history), history,
                                 {"state": "pending", "claimed": False, "expires_at": stale})
    assert status == 200
    assert result["code"] == "pc_dispatch_expired" and "만료" in result["answer"]
    assert "code" not in result["wait"]


# ------------------------------------------------------------------ the tool reads

USER = "usr_" + "c" * 32
JOB = "dsp_" + format(7, "032x")


@pytest.fixture
def status_env(monkeypatch):
    rows = {}

    async def authorize(_request, **_kwargs):
        return {"run_id": "run-late", "device_id": "dev_" + "e" * 24}

    async def dispatch_row(_request, *, uid, dispatch_id):
        return rows.get(dispatch_id)

    async def no_browser(*_args, **_kwargs):
        return None

    monkeypatch.setattr(shell, "_authorize_job", authorize)
    monkeypatch.setattr(shell, "_dispatch_row", dispatch_row)
    monkeypatch.setattr(mcp_browser_job, "read_browser_job", no_browser)
    return rows


def test_pc_shell_read_says_skipped_with_the_sentence_and_the_code(status_env):
    status_env[JOB] = {"run_id": "run-late", **_skipped()}
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(history_store=None)))
    result = _run(shell._job_snapshot(
        request, identity={"user_id": USER, "device_id": "dev_" + "e" * 24, "token_id": "mcp_" + "1" * 32},
        subject_id="subject", job_id=JOB, offset=0, length=64))
    assert result["status"] == "skipped" and result["code"] == SKIPPED_TURN_ENDED
    assert result["answer"] == SENTENCE
    assert "queue_position" not in result


def test_the_status_words_keep_cancelled_and_failed_apart_from_skipped():
    assert shell._status(_skipped()) == "skipped"
    assert shell._status({"state": "failed", "termination": "cancelled"}) == "cancelled"
    assert shell._status({"state": "failed", "termination": "exited", "exit_code": 1}) == "failed"
    assert shell._recent_status({**_skipped(), "expired": False}) == "skipped"
