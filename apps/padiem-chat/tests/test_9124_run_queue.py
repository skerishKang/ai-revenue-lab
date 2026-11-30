"""#9124 - the waiting card of a run: what the server tells it, and that it never makes a number up.

Fake stores and the real card code. The queue's answer becomes a small block (state, how many are in
front, how long the run has waited, an estimate only when measured durations back it); a queue that
fails or cannot answer leaves the run's answer exactly as it was. No import from another test module
and every call has a time bound.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from starlette.requests import Request

import app.claw_routes as routes
from app.claw_routes import claw_pending_result
from app.pc_run_queue import estimate_seconds, queue_block, run_queue_block

AS_OF = "2026-11-30T03:00:00.000Z"
RUN = "chat_pcq_" + "a" * 32


def _id(number):
    return "dsp_" + format(number, "032x")


def _at(seconds_ago):
    from datetime import datetime, timedelta, timezone
    base = datetime(2026, 11, 30, 3, 0, 0, tzinfo=timezone.utc)
    return (base - timedelta(seconds=seconds_ago)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _entry(number, *, state="queued", waited=0, ran=None):
    return {"dispatch_id": _id(number), "kind": "shell", "state": state, "queued_at": _at(waited),
            "started_at": _at(ran) if ran is not None else None}


def _answer(line, mine, typical=None):
    return {"as_of": AS_OF, "line": line, "job": None, "typical_seconds": typical, "dispatch_id": _id(mine)}


def _run(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, 10))


# ------------------------------------------------------------------ the estimate

def test_the_estimate_adds_what_is_left_of_the_holder_and_the_typical_time_of_each_waiting_one():
    line = [_entry(1, state="running", waited=100, ran=40), _entry(2, waited=60), _entry(3, waited=30)]
    # holder: typical 120 s, running 40 s -> 80 s left; one waiting command: 120 s.
    assert estimate_seconds(_answer(line, 3, typical=120), _id(3)) == 80 + 120


def test_a_command_next_in_line_or_nothing_measured_has_no_estimate():
    line = [_entry(1, state="running", waited=100, ran=40), _entry(2, waited=60)]
    assert estimate_seconds(_answer(line, 2, typical=None), _id(2)) is None       # nothing measured
    assert estimate_seconds(_answer([_entry(7, waited=5)], 7, typical=60), _id(7)) is None  # nothing in front


def test_a_holder_that_already_ran_longer_than_usual_has_no_measured_end():
    line = [_entry(1, state="running", waited=900, ran=800), _entry(2, waited=60)]
    assert estimate_seconds(_answer(line, 2, typical=120), _id(2)) is None


@pytest.mark.parametrize("typical", [0, -5, "9", 1.5, True])
def test_a_typical_time_that_is_not_a_positive_whole_number_is_not_used(typical):
    line = [_entry(1, waited=100), _entry(2, waited=60)]
    assert estimate_seconds(_answer(line, 2, typical=typical), _id(2)) is None


# ------------------------------------------------------------------ the block

def test_a_waiting_run_gets_its_place_its_wait_and_the_estimate():
    line = [_entry(1, state="running", waited=100, ran=40), _entry(2, waited=60)]
    assert queue_block(_answer(line, 2, typical=120)) == {
        "state": "queued", "ahead": 1, "waited_seconds": 60, "estimate_seconds": 80}


def test_without_a_measured_estimate_the_field_is_empty_and_the_rest_still_shows():
    line = [_entry(1, state="running", waited=100, ran=40), _entry(2, waited=60)]
    block = queue_block(_answer(line, 2))
    assert block["estimate_seconds"] is None and block["ahead"] == 1 and block["waited_seconds"] == 60


@pytest.mark.parametrize("answer", [
    None, "x", {}, {"line": []}, {"dispatch_id": _id(1), "line": "no"},
    _answer([_entry(1, state="running", waited=9, ran=5)], 1),   # running, not waiting
    _answer([_entry(2, waited=9)], 1),                           # not in the line
])
def test_a_run_that_is_not_waiting_in_the_line_has_no_block(answer):
    assert queue_block(answer) is None


def test_nothing_but_counts_and_seconds_crosses():
    line = [dict(_entry(1, state="running", waited=9, ran=5), command_text="SECRET", file_path="C:/secret"),
            _entry(2, waited=3)]
    text = json.dumps(queue_block(_answer(line, 2, typical=60)))
    assert "SECRET" not in text and "secret" not in text and _id(1) not in text and _id(2) not in text


class _Line:
    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.calls = answer, error, []

    async def oracle_mesh_run_line(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.answer


def test_the_queue_is_asked_for_this_owner_and_this_run_only():
    history = _Line(_answer([_entry(2, waited=4)], 2))
    block = _run(run_queue_block(history, user_id="owner", run_id=RUN))
    assert history.calls == [{"user_id": "owner", "run_id": RUN}] and block["state"] == "queued"


@pytest.mark.parametrize("history", [_Line(error=RuntimeError("down")), SimpleNamespace(), None])
def test_a_queue_that_fails_or_does_not_know_the_call_leaves_no_block(history):
    assert _run(run_queue_block(history, user_id="owner", run_id=RUN)) is None


# ------------------------------------------------------------------ the route

def _pending_result(monkeypatch, history, status):
    class Runs:
        async def get_claw_run(self, user_id, run_id):
            return {"run_id": run_id, "conversation_id": "chat_abc", "status": status}

    for name in ("oracle_mesh_run_line",):
        if hasattr(history, name):
            setattr(Runs, name, getattr(history, name))
    store = Runs()
    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(routes, "current_user_id", lambda request: "owner")

    async def no_reconcile(*_args, **_kwargs):
        return None

    monkeypatch.setattr(routes, "_reconcile_local_runner_runs", no_reconcile)
    request = Request({"type": "http", "method": "GET", "path": "/api/claw/runs/" + RUN + "/pending-result",
                       "path_params": {"run_id": RUN}, "headers": []})
    request.scope["app"] = SimpleNamespace(state=SimpleNamespace(history_store=store))
    return _run(claw_pending_result(request))


def test_a_pending_run_waiting_in_the_line_carries_the_block(monkeypatch):
    line = [_entry(1, state="running", waited=100, ran=40), _entry(2, waited=60)]
    response = _pending_result(monkeypatch, _Line(_answer(line, 2, typical=120)), "pending")
    result = json.loads(response.body)["result"]
    assert response.status_code == 200 and result["status"] == "pending"
    assert result["queue"] == {"state": "queued", "ahead": 1, "waited_seconds": 60, "estimate_seconds": 80}


def test_a_run_the_queue_cannot_place_keeps_its_answer_exactly_as_it_was(monkeypatch):
    response = _pending_result(monkeypatch, _Line(error=RuntimeError("down")), "pending")
    assert "queue" not in json.loads(response.body)["result"]
    response = _pending_result(monkeypatch, _Line(_answer([_entry(2, waited=1)], 2)), "cancelled")
    assert "queue" not in json.loads(response.body)["result"]
