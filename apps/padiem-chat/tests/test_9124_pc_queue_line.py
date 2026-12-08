"""#9124 - a waiting PC job says how many jobs are in front and how long it has waited.

Fake stores and the real status code. The queue's answer is turned into queue_position,
queued_seconds and ahead; the line has no length limit and nothing but the kind of work and
the instants of the jobs in front crosses. Every call has a time bound and no test imports
another test.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app import mcp_browser_job
from app import mcp_gateway_shell as shell
from app.oracle_mesh_http import _response
from app.pc_queue_line import attach_line_fields, line_fields, pc_line_fields, wait_answer

USER = "usr_" + "c" * 32
DEVICE = "dev_" + "e" * 24
RUN = "run-line"
AS_OF = "2026-11-30T03:00:00.000Z"
SECRET = "SECRET-COMMAND-TEXT"


def _id(number):
    return f"dsp_{number:032x}"


def _at(seconds_ago):
    from datetime import datetime, timedelta, timezone
    base = datetime(2026, 11, 30, 3, 0, 0, tzinfo=timezone.utc)
    return (base - timedelta(seconds=seconds_ago)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _entry(number, *, state="queued", kind="shell", waited=0, ran=None, **extra):
    return {"dispatch_id": _id(number), "kind": kind, "state": state, "queued_at": _at(waited),
            "started_at": _at(ran) if ran is not None else None, **extra}


def _answer(line, job=None):
    return {"as_of": AS_OF, "line": line, "job": job}


def _run(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, 10))


# ------------------------------------------------------------------ the fields

def test_a_queued_job_reports_how_many_are_in_front_and_how_long_it_waited():
    line = [_entry(1, state="running", waited=100, ran=90), _entry(2, waited=60, kind="file_write"),
            _entry(3, waited=30)]
    fields = line_fields(_answer(line), _id(3), status="queued")
    assert fields["queue_position"] == 2 and fields["queued_seconds"] == 30
    assert [(item["kind"], item["state"]) for item in fields["ahead"]] == [("shell", "running"), ("file_write", "queued")]
    assert set(fields["ahead"][0]) == {"kind", "state", "queued_at", "started_at"}
    assert fields["ahead"][0]["started_at"] == _at(90)


def test_the_next_turn_is_position_zero():
    fields = line_fields(_answer([_entry(7, waited=12)]), _id(7), status="queued")
    assert (fields["queue_position"], fields["queued_seconds"], fields["ahead"]) == (0, 12, [])


def test_the_console_holder_has_nothing_in_front_and_reports_how_long_it_waited_before_it_started():
    line = [_entry(4, state="running", waited=40, ran=30)]
    fields = line_fields(_answer(line), _id(4), status="running")
    assert (fields["queue_position"], fields["queued_seconds"], fields["ahead"]) == (0, 10, [])


def test_a_running_job_outside_the_line_has_nothing_in_front_of_it():
    job = _entry(5, state="running", waited=50, ran=20)
    fields = line_fields(_answer([_entry(6, waited=5)], job), _id(5), status="running")
    assert (fields["queue_position"], fields["queued_seconds"], fields["ahead"]) == (0, 30, [])


def test_a_finished_job_keeps_only_its_wait():
    job = _entry(8, state="finished", waited=70, ran=60)
    fields = line_fields(_answer([], job), _id(8), status="completed")
    assert (fields["queue_position"], fields["queued_seconds"], fields["ahead"]) == (None, 10, None)


@pytest.mark.parametrize("answer", [None, "x", {}, {"line": "no"}, _answer([_entry(1)]), _answer([], None)])
def test_what_the_queue_cannot_say_stays_none(answer):
    assert line_fields(answer, _id(99), status="queued") == {
        "queue_position": None, "queued_seconds": None, "ahead": None}


def test_nothing_but_kind_and_instants_crosses():
    line = [_entry(1, state="running", waited=9, ran=8, command_text=SECRET, file_path="C:/secret/p.txt",
                   dispatch_id_owner="usr_other"), _entry(2, waited=3)]
    fields = line_fields(_answer(line), _id(2), status="queued")
    text = json.dumps(fields)
    assert SECRET not in text and "secret/p.txt" not in text and "usr_other" not in text
    assert _id(1) not in text


def test_the_sentences_name_the_wait_without_calling_a_waiting_job_running():
    queued = wait_answer("queued", {"queue_position": 2, "queued_seconds": 80})
    assert "앞에 2건" in queued and "80초" in queued and "실행 중" not in queued
    assert "다음 차례" in wait_answer("queued", {"queue_position": 0, "queued_seconds": None})
    assert wait_answer("queued", {"queue_position": None, "queued_seconds": None}).startswith("PC가 다른 작업을 마치면")
    assert wait_answer("running", {"queued_seconds": 0}) == "PC에서 실행 중입니다."
    assert "30초" in wait_answer("running", {"queued_seconds": 30})


# ------------------------------------------------------------------ the queue call

class _Line:
    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.calls = answer, error, []

    async def oracle_mesh_device_line(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.answer


def test_the_queue_is_asked_for_this_owner_and_this_pc_only():
    history = _Line(_answer([_entry(2, waited=4)]))
    fields = _run(pc_line_fields(history, user_id=USER, device_id=DEVICE, dispatch_id=_id(2), status="queued"))
    assert history.calls == [{"user_id": USER, "device_id": DEVICE, "dispatch_id": _id(2)}]
    assert fields["queue_position"] == 0


@pytest.mark.parametrize("history", [_Line(error=RuntimeError("down")), SimpleNamespace(), None])
def test_a_queue_that_fails_or_does_not_know_the_call_leaves_the_fields_empty(history):
    fields = _run(pc_line_fields(history, user_id=USER, device_id=DEVICE, dispatch_id=_id(2), status="queued"))
    assert fields == {"queue_position": None, "queued_seconds": None, "ahead": None}


# ------------------------------------------------------------------ the status code

def _request(history):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(history_store=history)))


@pytest.fixture
def status_env(monkeypatch):
    rows = {}

    async def authorize(_request, **_kwargs):
        return {"run_id": RUN, "device_id": DEVICE}

    async def dispatch_row(_request, *, uid, dispatch_id):
        return rows.get(dispatch_id)

    async def no_browser(*_args, **_kwargs):
        return None

    monkeypatch.setattr(shell, "_authorize_job", authorize)
    monkeypatch.setattr(shell, "_dispatch_row", dispatch_row)
    monkeypatch.setattr(mcp_browser_job, "read_browser_job", no_browser)
    return rows


def _snapshot(history, job_id):
    return _run(shell._job_snapshot(
        _request(history), identity={"user_id": USER, "device_id": DEVICE, "token_id": "mcp_" + "1" * 32},
        subject_id="subject", job_id=job_id, offset=0, length=64))


def test_pc_shell_read_tells_a_waiting_job_from_a_running_one(status_env):
    status_env[_id(3)] = {"run_id": RUN, "state": "pending", "claimed": False}
    status_env[_id(1)] = {"run_id": RUN, "state": "pending", "claimed": True}
    line = [_entry(1, state="running", waited=100, ran=90), _entry(3, waited=30)]
    history = _Line(_answer(line))
    waiting = _snapshot(history, _id(3))
    assert waiting["status"] == "queued" and waiting["queue_position"] == 1
    assert waiting["queued_seconds"] == 30 and [item["kind"] for item in waiting["ahead"]] == ["shell"]
    assert "앞에 1건" in waiting["answer"] and "실행 중" not in waiting["answer"]
    # #9588: 30 seconds unclaimed is past the delayed bound.
    assert waiting["code"] == "pc_job_waiting_delayed"
    assert waiting["retryable"] is True and waiting["wait_seconds"] == 30
    assert "아직 시작되지 않았습니다" in waiting["answer"]
    assert waiting["_job_receipt"] == _id(3) and waiting["job_id"] == _id(3)
    running = _snapshot(history, _id(1))
    assert running["status"] == "running" and running["queue_position"] == 0
    assert running["queued_seconds"] == 10 and running["answer"].startswith("PC에서 실행 중입니다.")


def test_a_short_wait_is_not_reported_as_delayed(status_env):
    status_env[_id(6)] = {"run_id": RUN, "state": "pending", "claimed": False}
    line = [_entry(6, waited=5)]
    result = _snapshot(_Line(_answer(line)), _id(6))
    assert result["status"] == "queued" and "code" not in result
    assert "5초째 기다리는 중입니다" in result["answer"]


def test_a_long_wait_is_delayed_even_when_the_line_cannot_say(status_env):
    status_env[_id(9)] = {"run_id": RUN, "state": "pending", "claimed": False,
                          "created_at": _at(3600)}
    result = _snapshot(_Line(error=RuntimeError("down")), _id(9))
    assert result["status"] == "queued"
    assert result["code"] == "pc_job_waiting_delayed"
    assert result["retryable"] is True and result["wait_seconds"] > 15
    assert "아직 시작되지 않았습니다" in result["answer"]


def test_a_failing_queue_never_fails_the_status(status_env):
    status_env[_id(3)] = {"run_id": RUN, "state": "pending", "claimed": False}
    result = _snapshot(_Line(error=RuntimeError("down")), _id(3))
    assert result["status"] == "queued" and result["job_id"] == _id(3)
    assert (result["queue_position"], result["queued_seconds"], result["ahead"]) == (None, None, None)


def test_a_finished_job_status_has_no_line_fields(status_env, monkeypatch):
    status_env[_id(3)] = {"run_id": RUN, "state": "failed", "claimed": True, "termination": "exited", "exit_code": 1}

    async def no_original(*_args, **_kwargs):
        return None

    monkeypatch.setattr(shell, "_read_original", no_original)

    class History(_Line):
        async def get_claw_run(self, *_args):
            return None

    history = History(_answer([]))
    result = _snapshot(history, _id(3))
    assert result["status"] == "failed" and "queue_position" not in result
    assert history.calls == []


# ------------------------------------------------------------------ the recent list

def _row(number, **overrides):
    row = {"dispatch_id": _id(number), "device_id": DEVICE, "state": "pending", "termination": None,
           "exit_code": None, "has_output": False, "result_bytes": None, "claimed": False,
           "expired": False, "created_at": _at(10), "expires_at": "2026-11-30T04:00:00.000Z"}
    row.update(overrides)
    return row


def test_pc_jobs_recent_adds_the_line_fields_to_waiting_jobs_with_one_queue_read():
    line = [_entry(1, state="running", waited=100, ran=90), _entry(2, waited=60)]
    queue = _Line(_answer(line))

    class Store(_Line):
        async def list_recent_pc_command_dispatches(self, **_kwargs):
            return [_row(2), _row(1, claimed=True), _row(3, state="done", exit_code=0, has_output=True, result_bytes=4)]

    class Owns:
        async def owns_job_receipt(self, *, identity, job_id):
            return True

    store = Store(_answer(line))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        history_store=store, mcp_gateway_store=Owns())))
    result = _run(shell.execute_pc_jobs_recent(
        request,
        identity={"user_id": USER, "device_id": DEVICE, "token_id": "mcp_" + "1" * 32}, arguments={"limit": 10}))
    jobs = {job["job_id"]: job for job in result["jobs"]}
    assert jobs[_id(2)]["status"] == "queued" and jobs[_id(2)]["queue_position"] == 1
    assert jobs[_id(2)]["queued_seconds"] == 60 and len(jobs[_id(2)]["ahead"]) == 1
    assert jobs[_id(1)]["status"] == "running" and jobs[_id(1)]["queue_position"] == 0
    assert "queue_position" not in jobs[_id(3)] and jobs[_id(3)]["status"] == "completed"
    assert len(store.calls) == 1 and store.calls[0] == {"user_id": USER, "device_id": DEVICE, "dispatch_id": None}
    assert queue.calls == []


def test_a_list_with_nothing_waiting_does_not_ask_the_queue():
    jobs = [{"job_id": _id(1), "status": "completed"}]
    queue = _Line(_answer([]))
    _run(attach_line_fields(queue, user_id=USER, device_id=DEVICE, jobs=jobs))
    assert queue.calls == [] and "queue_position" not in jobs[0]


# ------------------------------------------------------------------ the pc_shell handback

def test_pc_shell_handback_after_the_inline_read_names_the_wait(monkeypatch):
    async def dispatch(_request, **kwargs):
        return _response({"dispatch": {"dispatch_id": _id(5), "run_id": RUN, "device_id": DEVICE}})

    pending = {"status": "queued", "job_id": _id(5), "queue_position": 2, "queued_seconds": 7,
               "ahead": [{"kind": "shell", "state": "running", "queued_at": None, "started_at": None}],
               "answer": "PC가 다른 작업을 마치면 실행합니다. 앞에 2건. 7초째 기다리는 중입니다."}

    async def snapshot(_request, **kwargs):
        return dict(pending)

    monkeypatch.setattr(shell, "_dispatch_command", dispatch)
    monkeypatch.setattr(shell, "_job_snapshot", snapshot)

    def call():
        return _run(shell.execute_pc_shell(
            _request(None), uid=USER, subject_id="subject", workspace_id="workspace", device_id=DEVICE,
            token_id="mcp_" + "1" * 32, run_id=RUN, session=SimpleNamespace(), conversation_id="conv_fixture",
            arguments={"command": "sleep", "cwd": None, "shell": "powershell"}))

    waiting = call()
    assert waiting["status"] == "queued" and waiting["queue_position"] == 2 and waiting["job_id"] == _id(5)
    assert waiting["_job_receipt"] == _id(5) and waiting["output"] == ""
    assert waiting["answer"].startswith("PC가 다른 작업을 마치면") and "pc_shell_read" in waiting["answer"]
    pending.update(status="running", queue_position=0, answer="PC에서 실행 중입니다.")
    assert call()["status"] == "running"
