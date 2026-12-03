"""#9281: the daily real-usage pc_read flow follows a queued job id (#9163).

pc_read answers "queued" with its job id and continues that job through the same
tool. The daily probe used to read one reply and require "completed", so a read
the PC had not yet claimed failed the flow as pc_read_status_queued_None.

These tests pin the continuation and the unchanged pass rule:

* only a completed read with a non-empty first-20-character head passes;
* a continuation sends {"job_id": ...} only, never a second path dispatch;
* a job that never settles inside the budget still fails with its status;
* a first reply that is already completed takes no continuation at all.

Run: python -m pytest .github/tests/test_9281_pc_read_continues_queued_job.py -q
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "scripts"
OPS = HERE.parent.parent / "scripts" / "ops"
JOB = "dsp_" + "e" * 32
CONTENT = "가나다라마바사아자차카타파하 본문"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _measure():
    return _load("pc_read_measure", OPS / "pc_read_measure.py")


def _daily():
    for entry in (str(OPS), str(SCRIPTS)):
        if entry not in sys.path:
            sys.path.insert(0, entry)
    return _load("daily_real_usage_check", SCRIPTS / "daily_real_usage_check.py")


def _reply(**fields) -> dict:
    base = {"error": None, "http_status": 200, "call_status": "completed",
            "call_code": None, "job_id": None, "content_head20": None}
    base.update(fields)
    return base


def test_send_probe_still_sends_only_the_path(monkeypatch):
    measure = _measure()
    sent = []
    monkeypatch.setattr(measure, "_tools_call", lambda token, arguments, **kwargs: sent.append((token, arguments)) or _reply())
    measure.send_probe("tok", "C:/x.txt")
    assert sent == [("tok", {"path": "C:/x.txt"})]


def test_continue_probe_sends_only_the_job_id_and_stops_when_settled(monkeypatch):
    measure = _measure()
    sent = []
    replies = iter([_reply(call_status="running", job_id=JOB), _reply(call_status="completed", job_id=JOB, content_head20=CONTENT)])
    monkeypatch.setattr(measure, "_tools_call", lambda token, arguments, **kwargs: sent.append(dict(arguments)) or next(replies))
    out = measure.continue_probe("tok", JOB, budget_seconds=60, interval_seconds=1,
                                 clock=lambda: 0.0, sleep=lambda seconds: None)
    assert out["call_status"] == "completed"
    assert sent == [{"job_id": JOB}, {"job_id": JOB}]


def test_continue_probe_gives_up_at_the_budget_and_returns_the_last_status(monkeypatch):
    measure = _measure()
    state = {"now": 0.0}
    sent = []
    monkeypatch.setattr(measure, "_tools_call",
                        lambda token, arguments, **kwargs: sent.append(dict(arguments)) or _reply(call_status="queued", job_id=JOB))
    out = measure.continue_probe("tok", JOB, budget_seconds=10, interval_seconds=4,
                                 clock=lambda: state["now"],
                                 sleep=lambda seconds: state.__setitem__("now", state["now"] + seconds))
    assert out["call_status"] == "queued"
    assert len(sent) == 4
    assert all(arguments == {"job_id": JOB} for arguments in sent)


def test_continue_probe_stops_on_a_transport_error(monkeypatch):
    measure = _measure()
    sent = []
    monkeypatch.setattr(measure, "_tools_call",
                        lambda token, arguments, **kwargs: sent.append(dict(arguments)) or _reply(error="URLError", call_status=None))
    out = measure.continue_probe("tok", JOB, budget_seconds=60, interval_seconds=1,
                                 clock=lambda: 0.0, sleep=lambda seconds: None)
    assert out["error"] == "URLError"
    assert len(sent) == 1


def test_completed_first_reply_takes_no_continuation(monkeypatch):
    daily = _daily()
    monkeypatch.setenv(daily.PC_TOKEN_ENV, "tok")
    monkeypatch.setattr(daily, "send_probe", lambda token, path: _reply(content_head20=CONTENT))

    def no_continuation(*args, **kwargs):
        raise AssertionError("a completed first reply must not continue")

    monkeypatch.setattr(daily, "continue_probe", no_continuation)
    flow = daily.Flow("pc_read")
    daily.flow_pc_read(flow)
    assert flow.verdict == "PASS"
    assert flow.head


def test_queued_first_reply_is_continued_by_job_id_and_passes(monkeypatch):
    daily = _daily()
    monkeypatch.setenv(daily.PC_TOKEN_ENV, "tok")
    monkeypatch.setattr(daily, "send_probe",
                        lambda token, path: _reply(call_status="queued", job_id=JOB))
    continued = []

    def fake_continue(token, job_id, **kwargs):
        continued.append((token, job_id, kwargs))
        return _reply(call_status="completed", job_id=JOB, content_head20=CONTENT)

    monkeypatch.setattr(daily, "continue_probe", fake_continue)
    flow = daily.Flow("pc_read")
    daily.flow_pc_read(flow)
    assert flow.verdict == "PASS"
    assert [(token, job_id) for token, job_id, _ in continued] == [("tok", JOB)]
    kwargs = continued[0][2]
    assert kwargs["budget_seconds"] == daily.PC_READ_CONTINUE_BUDGET_SECONDS
    assert kwargs["interval_seconds"] == daily.PC_READ_CONTINUE_INTERVAL_SECONDS


def test_job_that_never_settles_still_fails_with_its_status(monkeypatch):
    daily = _daily()
    monkeypatch.setenv(daily.PC_TOKEN_ENV, "tok")
    monkeypatch.setattr(daily, "send_probe", lambda token, path: _reply(call_status="queued", job_id=JOB))
    monkeypatch.setattr(daily, "continue_probe", lambda token, job_id, **kwargs: _reply(call_status="running", job_id=JOB))
    flow = daily.Flow("pc_read")
    daily.flow_pc_read(flow)
    assert flow.verdict == "FAIL"
    assert flow.code == "pc_read_status_running_None"


def test_completed_read_without_content_still_fails(monkeypatch):
    daily = _daily()
    monkeypatch.setenv(daily.PC_TOKEN_ENV, "tok")
    monkeypatch.setattr(daily, "send_probe", lambda token, path: _reply(call_status="queued", job_id=JOB))
    monkeypatch.setattr(daily, "continue_probe", lambda token, job_id, **kwargs: _reply(call_status="completed", job_id=JOB, content_head20=None))
    flow = daily.Flow("pc_read")
    daily.flow_pc_read(flow)
    assert flow.verdict == "FAIL"
    assert flow.code == "pc_read_empty_content"


def test_continuation_transport_error_fails_the_flow(monkeypatch):
    daily = _daily()
    monkeypatch.setenv(daily.PC_TOKEN_ENV, "tok")
    monkeypatch.setattr(daily, "send_probe", lambda token, path: _reply(call_status="queued", job_id=JOB))
    monkeypatch.setattr(daily, "continue_probe", lambda token, job_id, **kwargs: _reply(error="URLError", call_status=None))
    flow = daily.Flow("pc_read")
    daily.flow_pc_read(flow)
    assert flow.verdict == "FAIL"
    assert flow.code == "pc_read_transport_URLError"
