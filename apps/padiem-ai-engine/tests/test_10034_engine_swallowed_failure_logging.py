"""#10034 — five Engine sites that hide a failure keep their answer and leave its kind and place.

Each site answers what it answered before: no fingerprint, no bypass flag, no run status.
What is new is one log line per failure with the exception's kind and the place it was
raised, never its message. A ``TypeError`` from a call whose arguments no longer match is
one of the logged kinds. A read that works logs nothing.
"""
from __future__ import annotations

import json
import logging

import pytest

from app import claw_desktop_step_driver as driver
from app import execution_admission_service as admission
from app import orchestration_idempotency_service as orch
from app.swallowed_failure_log import failure_at, log_swallowed_failure

SECRET = "acct-secret-9 S-1-5-21-9999999999-8888888888888-7777777777-1001"
USER = "usr_" + "a" * 32


def _records(caplog, logger_name):
    return [record for record in caplog.records if record.name == logger_name]


def _only_entry(caplog, logger_name, *, event, stage, exception):
    """The one line this failure left: the four fixed fields and nothing of the message."""
    records = _records(caplog, logger_name)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    for leaked in (SECRET, "acct-secret", "S-1-5-21", USER):
        assert leaked not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (event, stage, exception)
    return entry


def _payload():
    return {
        "app_id": "b62",
        "agent": {
            "id": "agent:padiem:orchestrator_1",
            "title": "Orchestrator",
            "description": "Orchestrates execution",
            "system_instruction": "Execute tasks safely",
            "task_type": "general",
            "optimize_for": "balanced",
            "max_tokens": 2048,
            "required_capabilities": ["chat"],
            "model_policy": {"model": "test/route"},
        },
        "messages": [{"role": "user", "content": "Run admitted work"}],
        "session_id": "session:admission_1",
        "additional_system_context": "Trusted product context",
        "trace_id": "tr_admission_run",
        "execution_context": {"trace_id": "tr_admission_run", "timeout_seconds": 15.0},
        "subject_id": "subject:owner",
        "max_retries": 2,
        "require_evidence": False,
        "require_verification": False,
    }


# --- the shared line -------------------------------------------------------------------


def _raised(exc):
    try:
        raise exc
    except Exception as caught:  # noqa: BLE001 - the test needs the traceback
        return caught


def test_expected_kinds_stay_silent_and_any_other_kind_is_logged(caplog):
    logger = logging.getLogger("test_10034_engine.line")
    expected = (KeyError, ValueError)
    with caplog.at_level(logging.WARNING, logger=logger.name):
        log_swallowed_failure(
            logger, event="e", stage="s", exc=_raised(KeyError(SECRET)), expected=expected)
        log_swallowed_failure(
            logger, event="e", stage="s", exc=_raised(ValueError(SECRET)), expected=expected)
        assert _records(caplog, logger.name) == []
        log_swallowed_failure(
            logger, event="e", stage="s", exc=_raised(TypeError(SECRET)), expected=expected)
    entry = _only_entry(caplog, logger.name, event="e", stage="s", exception="TypeError")
    assert entry["at"].startswith("test_10034_engine_swallowed_failure_logging.py:")
    assert entry["at"].endswith(":_raised")


def test_an_exception_that_was_never_raised_has_no_place():
    assert failure_at(RuntimeError(SECRET)) == "unknown"


# --- 1. idempotency: the logical-execution fingerprint ----------------------------------


def test_fingerprint_build_failure_still_returns_none_and_is_logged(monkeypatch, caplog):
    def broken(*_args, **_kwargs):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(orch, "build_execution_request", broken)
    with caplog.at_level(logging.WARNING, logger=orch.__name__):
        assert orch._initial_execution_fingerprint(_payload()) is None
    entry = _only_entry(caplog, orch.__name__, event="orchestration_idempotency_service",
                        stage="logical_fingerprint", exception="RuntimeError")
    assert entry["at"].endswith(":broken")


def test_fingerprint_argument_mismatch_is_logged_as_a_type_error(monkeypatch, caplog):
    monkeypatch.setattr(orch, "build_execution_request", lambda: None)
    with caplog.at_level(logging.WARNING, logger=orch.__name__):
        assert orch._initial_execution_fingerprint(_payload()) is None
    entry = _only_entry(caplog, orch.__name__, event="orchestration_idempotency_service",
                        stage="logical_fingerprint", exception="TypeError")
    assert entry["at"].startswith("orchestration_idempotency_service.py:")
    assert entry["at"].endswith(":_initial_execution_fingerprint")


# --- 2. idempotency: the PC argument validation -----------------------------------------


def test_pc_argument_validation_failure_still_returns_none_and_is_logged(monkeypatch, caplog):
    def broken(_):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(orch, "_validated_pc_tool_arguments", broken)
    with caplog.at_level(logging.WARNING, logger=orch.__name__):
        assert orch._initial_execution_fingerprint(_payload()) is None
    entry = _only_entry(caplog, orch.__name__, event="orchestration_idempotency_service",
                        stage="pc_argument_validation", exception="RuntimeError")
    assert entry["at"].endswith(":broken")


def test_pc_argument_validation_argument_mismatch_is_logged_as_a_type_error(monkeypatch, caplog):
    monkeypatch.setattr(orch, "_validated_pc_tool_arguments", lambda: None)
    with caplog.at_level(logging.WARNING, logger=orch.__name__):
        assert orch._initial_execution_fingerprint(_payload()) is None
    entry = _only_entry(caplog, orch.__name__, event="orchestration_idempotency_service",
                        stage="pc_argument_validation", exception="TypeError")
    assert entry["at"].startswith("orchestration_idempotency_service.py:")
    assert entry["at"].endswith(":_initial_execution_fingerprint")


# --- 3. idempotency: the PC tools parse -------------------------------------------------


def test_pc_tools_parse_failure_still_returns_none_and_is_logged(monkeypatch, caplog):
    import app.pc_tools_turn as pc_tools_turn

    def broken(_):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(pc_tools_turn, "parse_pc_tools", broken)
    with caplog.at_level(logging.WARNING, logger=orch.__name__):
        assert orch._initial_execution_fingerprint(_payload()) is None
    entry = _only_entry(caplog, orch.__name__, event="orchestration_idempotency_service",
                        stage="pc_tools_parse", exception="RuntimeError")
    assert entry["at"].endswith(":broken")


def test_pc_tools_parse_argument_mismatch_is_logged_as_a_type_error(monkeypatch, caplog):
    import app.pc_tools_turn as pc_tools_turn

    monkeypatch.setattr(pc_tools_turn, "parse_pc_tools", lambda: None)
    with caplog.at_level(logging.WARNING, logger=orch.__name__):
        assert orch._initial_execution_fingerprint(_payload()) is None
    entry = _only_entry(caplog, orch.__name__, event="orchestration_idempotency_service",
                        stage="pc_tools_parse", exception="TypeError")
    assert entry["at"].startswith("orchestration_idempotency_service.py:")
    assert entry["at"].endswith(":_initial_execution_fingerprint")


def test_readable_request_fingerprint_stays_silent(caplog):
    with caplog.at_level(logging.WARNING, logger=orch.__name__):
        assert isinstance(orch._initial_execution_fingerprint(_payload()), str)
    assert _records(caplog, orch.__name__) == []


# --- 4. admission: the loose-run bypass check -------------------------------------------


def test_loose_run_check_failure_returns_true_and_is_logged(monkeypatch, caplog):
    def broken(*_args, **_kwargs):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(admission, "build_execution_request", broken)
    with caplog.at_level(logging.WARNING, logger=admission.__name__):
        assert admission._loose_run_would_execute(_payload()) is True
    entry = _only_entry(caplog, admission.__name__, event="execution_admission_service",
                        stage="loose_run_check", exception="RuntimeError")
    assert entry["at"].endswith(":broken")


def test_loose_run_check_argument_mismatch_returns_true_and_is_logged(monkeypatch, caplog):
    monkeypatch.setattr(admission, "_parse_agent_plan", lambda: None)
    with caplog.at_level(logging.WARNING, logger=admission.__name__):
        assert admission._loose_run_would_execute(_payload()) is True
    entry = _only_entry(caplog, admission.__name__, event="execution_admission_service",
                        stage="loose_run_check", exception="TypeError")
    assert entry["at"].startswith("execution_admission_service.py:")
    assert entry["at"].endswith(":_loose_run_would_execute")


def test_loose_run_check_that_works_stays_silent(caplog):
    with caplog.at_level(logging.WARNING, logger=admission.__name__):
        assert admission._loose_run_would_execute(_payload()) is True
    assert _records(caplog, admission.__name__) == []


# --- 4b. admission: orchestrate_payload fails closed on a check error -------------------


class _NeverRuntime:
    def __init__(self) -> None:
        self.calls = 0

    async def run(self, _request):
        self.calls += 1
        raise AssertionError("Core must not run for this request")


def _admission_service():
    runtime = _NeverRuntime()
    service = admission.AdmissionBoundOrchestrationEngineService(
        runtime_factory=lambda _app_id: runtime,
        b14_service_bound=True,
        admission_adapter=None,
    )
    return service, runtime


async def test_loose_run_check_error_refuses_with_403_and_logs_one_line(monkeypatch, caplog):
    def broken(_payload):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(admission, "_validated_pc_tool_arguments", broken)
    payload = _payload()
    payload["require_evidence"] = "yes"  # strict binding fails before the loose check
    service, runtime = _admission_service()
    with caplog.at_level(logging.WARNING, logger=admission.__name__):
        response = await service.orchestrate_payload(payload)
    assert response.status_code == 403
    assert response.body["error"]["code"] == "entitlement_request_mismatch"
    assert runtime.calls == 0
    entry = _only_entry(caplog, admission.__name__, event="execution_admission_service",
                        stage="loose_run_check", exception="RuntimeError")
    assert entry["at"].endswith(":broken")


async def test_loose_run_check_true_refuses_with_403_and_stays_silent(caplog):
    payload = _payload()
    payload["require_evidence"] = "yes"  # strict binding fails, loose parse would run
    service, runtime = _admission_service()
    with caplog.at_level(logging.WARNING, logger=admission.__name__):
        response = await service.orchestrate_payload(payload)
    assert response.status_code == 403
    assert response.body["error"]["code"] == "entitlement_request_mismatch"
    assert runtime.calls == 0
    assert _records(caplog, admission.__name__) == []


async def test_loose_run_check_false_continues_to_next_step(caplog):
    payload = _payload()
    payload["app_id"] = ""  # neither strict nor loose sees an executable run
    service, runtime = _admission_service()
    with caplog.at_level(logging.WARNING, logger=admission.__name__):
        response = await service.orchestrate_payload(payload)
    assert response.status_code == 400
    assert response.body["error"]["code"] != "entitlement_request_mismatch"
    assert runtime.calls == 0
    assert _records(caplog, admission.__name__) == []


# --- 5. desktop driver: the signed run-status read --------------------------------------


class _Response:
    def __init__(self, status, text):
        self.status = status
        self._text = text

    async def text(self):
        return self._text


class _Service:
    def __init__(self, answer):
        self.answer = answer

    async def fetch(self, _request):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class _Request:
    js_object = object()


def _request_factory(*_args, **_kwargs):
    return _Request()


def _status_kwargs(answer):
    return {
        "service": _Service(answer),
        "request_factory": _request_factory,
        "secret": "x" * 32,
        "subject_id": "subject:owner",
        "run_id": "run_1",
    }


async def test_run_status_read_failure_still_returns_none_and_is_logged(caplog):
    with caplog.at_level(logging.WARNING, logger=driver.__name__):
        assert await driver._signed_run_status(
            **_status_kwargs(RuntimeError(SECRET))) is None
    entry = _only_entry(caplog, driver.__name__, event="claw_desktop_step_driver",
                        stage="run_status", exception="RuntimeError")
    assert entry["at"].endswith(":fetch")


async def test_run_status_argument_mismatch_is_logged_as_a_type_error(caplog):
    class BadService:
        async def fetch(self):  # the call passes a request it no longer takes
            return None

    kwargs = _status_kwargs(_Response(200, "{}"))
    kwargs["service"] = BadService()
    with caplog.at_level(logging.WARNING, logger=driver.__name__):
        assert await driver._signed_run_status(**kwargs) is None
    entry = _only_entry(caplog, driver.__name__, event="claw_desktop_step_driver",
                        stage="run_status", exception="TypeError")
    assert entry["at"].startswith("claw_desktop_step_driver.py:")
    assert entry["at"].endswith(":_signed_run_status")


async def test_run_status_readable_stays_silent(caplog):
    run = {"run_id": "run_1", "state": "running"}
    answer = _Response(200, json.dumps({"run": run}))
    with caplog.at_level(logging.WARNING, logger=driver.__name__):
        assert await driver._signed_run_status(**_status_kwargs(answer)) == run
    assert _records(caplog, driver.__name__) == []
