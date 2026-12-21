"""#10034 four behavior fixes: calendar omissions, UI limits, probe state, diagnostics."""
from __future__ import annotations

import json
import logging
import sys
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from app import auth_ui_limits as aul
from app import b14_client as b14
from app import calendar_projection as cp
from app import local_p01_engine as lp
from app.config import Settings
from app.worker_config import (
    P01_COMPOSITION_DIAGNOSTICS,
    P01_DIAG_CALENDAR_READ_ACTIVATION_UNAVAILABLE,
    P01_DIAG_CALENDAR_READ_STATE_UNAVAILABLE,
    P01_DIAG_CLIENT_CONSTRUCTOR_ERROR,
    P01_DIAG_CLIENT_CONSTRUCTOR_UNEXPECTED,
    P01_DIAG_CONNECTOR_TOOL_UNAVAILABLE,
    P01_DIAG_P01_LANES_COMPOSITION_ERROR,
    P01_DIAG_P01_LANES_CONTRACT_ERROR,
    P01_DIAG_TRANSPORT_CONSTRUCTOR_ERROR,
)
from _support.swallowed_failure_evidence import BODY, broken, returns, returns_value

USER = "usr_behavior_four"
WORKSPACE = f"owner:{USER}"
START = date(2026, 9, 20)
END = date(2026, 9, 20)


def _calendar_store():
    return SimpleNamespace(
        list_work_logs=returns([]), list_appointments=returns([]))


def _calendar_run(**extra):
    row = {
        "run_id": "run_ok", "title": "Claw run", "status": "success",
        "result_summary": "Done", "created_at": "2026-09-20T10:00:00Z",
        "updated_at": "2026-09-20T10:00:00Z",
    }
    row.update(extra)
    return row


def _automation_run(**extra):
    values = dict(
        workspace_id=WORKSPACE, run_id="auto_ok", rule_id="rule_1",
        status="completed",
        scheduled_time=datetime(2026, 9, 20, 10, 0, tzinfo=timezone.utc),
        started_at=datetime(2026, 9, 20, 10, 0, tzinfo=timezone.utc),
        completed_at=datetime(2026, 9, 20, 10, 0, tzinfo=timezone.utc),
    )
    values.update(extra)
    return SimpleNamespace(**values)


async def _range(*, history_runs=(), automation_runs=()):
    return await cp.build_range_projection(
        WORKSPACE, START, END, "UTC",
        calendar_store=_calendar_store(),
        history_store=SimpleNamespace(
            list_recent_claw_runs=returns(list(history_runs))),
        automation_store=SimpleNamespace(
            list_runs=returns(list(automation_runs))),
        user_id=USER)


@pytest.mark.asyncio
async def test_calendar_projection_success_keeps_existing_shape():
    result = await _range(
        history_runs=[_calendar_run()], automation_runs=[_automation_run()])
    assert result["partial"] is False
    assert result["omitted_count"] == 0
    assert result["omitted_reasons"] == []
    assert result["total_count"] == 2
    assert {item["item_type"] for item in result["items"]} == {
        "claw_run", "automation_run"}
    assert result["contract_version"] == cp.CALENDAR_CONTRACT_VERSION
    assert result["view"] == "range"
    assert result["workspace_id"] == WORKSPACE


@pytest.mark.asyncio
async def test_calendar_projection_records_omitted_claw_rows(caplog):
    runs = [
        _calendar_run(),
        _calendar_run(run_id="bad_time", created_at="not-a-date"),
        {"run_id": "missing_time", "title": "No time"},
    ]
    with caplog.at_level(logging.WARNING, logger=cp._LOG.name):
        result = await _range(history_runs=runs)
    assert result["total_count"] == 1
    assert result["partial"] is True
    assert result["omitted_count"] == 2
    assert result["omitted_reasons"] == [
        {"source": "claw_run", "reason": "invalid_run", "count": 1},
        {"source": "claw_run", "reason": "missing_created_at", "count": 1},
    ]
    text = "\n".join(
        record.getMessage() for record in caplog.records
        if record.name == cp._LOG.name)
    assert "claw_run_projection" in text
    assert "missing_created_at" in text


class _BrokenSchedule:
    workspace_id = WORKSPACE
    run_id = "broken_auto"
    rule_id = "rule_broken"
    status = "completed"

    @property
    def scheduled_time(self):
        raise RuntimeError(BODY)


@pytest.mark.asyncio
async def test_calendar_projection_records_omitted_automation_rows(caplog):
    bad_time = _automation_run(run_id="invalid_auto", scheduled_time="bad")
    with caplog.at_level(logging.WARNING, logger=cp._LOG.name):
        result = await _range(automation_runs=[bad_time, _BrokenSchedule()])
    assert result["partial"] is True
    assert result["omitted_count"] == 2
    assert result["omitted_reasons"] == [
        {"source": "automation_run", "reason": "invalid_scheduled_time", "count": 1},
        {"source": "automation_run", "reason": "projection_failed", "count": 1},
    ]
    text = "\n".join(
        record.getMessage() for record in caplog.records
        if record.name == cp._LOG.name)
    assert "automation_run_projection" in text
    assert "invalid_scheduled_time" in text
    assert BODY not in text


@pytest.mark.asyncio
async def test_auth_ui_limits_success_keeps_member_and_admin_rows(monkeypatch):
    from padiem_ai_core.pc_tool_limits import limits_for_admin

    monkeypatch.setattr(aul, "verified_pc_tool_limits", returns(limits_for_admin(False)))
    assert await aul.verified_ui_limits(object(), USER) == {
        "automation_name_chars": 120,
        "automation_expression_chars": 120,
        "calendar_memo_chars": 2000,
        "sidebar_search_chars": 80,
        "chat_message_chars": 8000,
    }
    monkeypatch.setattr(aul, "verified_pc_tool_limits", returns(limits_for_admin(True)))
    assert await aul.verified_ui_limits(object(), USER) == {
        "automation_name_chars": 256,
        "automation_expression_chars": 128,
        "calendar_memo_chars": 4000,
        "sidebar_search_chars": None,
        "chat_message_chars": None,
    }


@pytest.mark.asyncio
async def test_auth_ui_limits_failure_is_unavailable_not_member_row(monkeypatch, caplog):
    monkeypatch.setattr(aul, "verified_pc_tool_limits", broken)
    with caplog.at_level(logging.WARNING, logger=aul._LOG.name):
        result = await aul.verified_ui_limits(object(), USER)
    assert result == {
        "automation_name_chars": None,
        "automation_expression_chars": None,
        "calendar_memo_chars": None,
        "sidebar_search_chars": None,
        "chat_message_chars": None,
        "state": "unavailable",
        "retryable": True,
    }
    records = [r for r in caplog.records if r.name == aul._LOG.name]
    assert len(records) == 1
    entry = json.loads(records[0].getMessage())
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        "auth_ui_limits", "verified_limits", "RuntimeError")
    assert BODY not in records[0].getMessage()


@pytest.mark.asyncio
async def test_auth_ui_limits_unknown_grade_is_unavailable(monkeypatch, caplog):
    monkeypatch.setattr(aul, "verified_pc_tool_limits", returns(SimpleNamespace()))
    with caplog.at_level(logging.WARNING, logger=aul._LOG.name):
        result = await aul.verified_ui_limits(object(), USER)
    assert result["state"] == "unavailable"
    assert result["retryable"] is True
    assert all(result[name] is None for name in (
        "automation_name_chars", "automation_expression_chars",
        "calendar_memo_chars", "sidebar_search_chars", "chat_message_chars"))
    text = "\n".join(r.getMessage() for r in caplog.records if r.name == aul._LOG.name)
    assert "unknown_limits" in text


@pytest.fixture
def clear_contract_cache():
    b14._native_model_parameter_transport.cache_clear()
    yield
    b14._native_model_parameter_transport.cache_clear()


def test_b14_probe_success_states_supported(clear_contract_cache):
    client = b14.B14Client(Settings(runtime_mode="mock"))
    assert client.supports_native_model_parameters is True
    assert client.native_model_parameter_contract_state == (
        b14.NATIVE_MODEL_PARAMETER_SUPPORTED)


def _fake_chat_request(payload=None, *, error=None):
    class _FakeRequest:
        def __init__(self, **kwargs):
            if error is not None:
                raise error

        def to_payload(self):
            return payload

    return _FakeRequest


def test_b14_probe_unsupported_is_distinct_from_exception(
        monkeypatch, caplog, clear_contract_cache):
    fake = SimpleNamespace(B14ChatRequest=_fake_chat_request({"messages": []}))
    monkeypatch.setitem(sys.modules, "padiem_ai_core.b14_execution", fake)
    with caplog.at_level(logging.WARNING, logger=b14._LOG.name):
        client = b14.B14Client(Settings(runtime_mode="mock"))
        assert client.supports_native_model_parameters is False
        assert client.native_model_parameter_contract_state == (
            b14.NATIVE_MODEL_PARAMETER_UNSUPPORTED)
    assert [r for r in caplog.records if r.name == b14._LOG.name] == []


def test_b14_probe_exception_keeps_safe_false_and_records_unknown(
        monkeypatch, caplog, clear_contract_cache):
    fake = SimpleNamespace(
        B14ChatRequest=_fake_chat_request(error=RuntimeError(BODY)))
    monkeypatch.setitem(sys.modules, "padiem_ai_core.b14_execution", fake)
    with caplog.at_level(logging.WARNING, logger=b14._LOG.name):
        client = b14.B14Client(Settings(runtime_mode="mock"))
        assert client.supports_native_model_parameters is False
        assert client.native_model_parameter_contract_state == (
            b14.NATIVE_MODEL_PARAMETER_UNKNOWN)
    records = [r for r in caplog.records if r.name == b14._LOG.name]
    assert len(records) == 1
    entry = json.loads(records[0].getMessage())
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        "b14_client", "parameter_probe", "RuntimeError")
    assert BODY not in records[0].getMessage()


P01_ENV = {
    lp.LOCAL_P01_ORIGIN_ENV: "http://127.0.0.1:18731",
    lp.LOCAL_P01_CALLER_ID_ENV: "b62-chat-host",
    lp.LOCAL_P01_CREDENTIAL_ENV: "c" * 40,
}


def _p01_config():
    return lp.LocalP01EngineConfig(
        origin="http://127.0.0.1:18731", caller_id="b62-chat-host",
        credential="c" * 40)


def _raising(exc_type):
    def raise_error(*args, **kwargs):
        raise exc_type(BODY)

    return raise_error


def _single_warning(caplog):
    records = [r for r in caplog.records if r.name == lp._LOG.name]
    assert len(records) == 1, [r.getMessage() for r in records]
    entry = json.loads(records[0].getMessage())
    assert BODY not in records[0].getMessage()
    return entry


def test_local_p01_builders_success_unchanged():
    client, diagnostic = lp.build_local_engine_client(P01_ENV)
    assert client is not None and diagnostic is None
    adapter, continuation, diagnostic = lp.build_local_p01_lanes(P01_ENV)
    assert adapter is not None and continuation is not None and diagnostic is None
    for builder in (
        lp.build_local_calendar_read_activation_client,
        lp.build_local_calendar_read_state_client,
        lp.build_local_connector_tool_client,
    ):
        built, diagnostic = builder(P01_ENV)
        assert built is not None and diagnostic is None
    assert lp.build_local_calendar_read_activation_client({}) == (None, None)


def test_local_p01_engine_client_causes_have_distinct_codes(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=lp._LOG.name):
        client, diagnostic = lp._engine_client(
            _p01_config(), client=SimpleNamespace(follow_redirects=True), app_id="chat")
    assert client is None and diagnostic == P01_DIAG_TRANSPORT_CONSTRUCTOR_ERROR
    assert _single_warning(caplog)["stage"] == "engine_transport_compose"

    caplog.clear()
    monkeypatch.setattr(lp, "LocalEngineHttpTransport", lambda *a, **k: object())
    monkeypatch.setattr(lp, "PadiemAiEngineClient", _raising(ValueError))
    with caplog.at_level(logging.WARNING, logger=lp._LOG.name):
        client, diagnostic = lp._engine_client(_p01_config(), client=None, app_id="chat")
    assert client is None and diagnostic == P01_DIAG_CLIENT_CONSTRUCTOR_ERROR
    assert _single_warning(caplog)["stage"] == "engine_client_constructor"

    caplog.clear()
    monkeypatch.setattr(lp, "PadiemAiEngineClient", _raising(RuntimeError))
    with caplog.at_level(logging.WARNING, logger=lp._LOG.name):
        client, diagnostic = lp._engine_client(_p01_config(), client=None, app_id="chat")
    assert client is None and diagnostic == P01_DIAG_CLIENT_CONSTRUCTOR_UNEXPECTED
    assert _single_warning(caplog)["stage"] == "engine_client_compose"


@pytest.mark.parametrize("compose_error, expected, stage", [
    (ValueError, P01_DIAG_P01_LANES_CONTRACT_ERROR, "p01_lanes_contract"),
    (RuntimeError, P01_DIAG_P01_LANES_COMPOSITION_ERROR, "p01_lanes_compose"),
])
def test_local_p01_lanes_compose_failures_have_distinct_codes(
        monkeypatch, caplog, compose_error, expected, stage):
    monkeypatch.setattr(lp, "local_p01_engine_config_from_env",
                        lambda env: (_p01_config(), None))
    monkeypatch.setattr(lp, "_engine_client", lambda *a, **k: (object(), None))
    monkeypatch.setattr(lp, "compose_p01_lanes", _raising(compose_error))
    with caplog.at_level(logging.WARNING, logger=lp._LOG.name):
        adapter, continuation, diagnostic = lp.build_local_p01_lanes(P01_ENV)
    assert adapter is None and continuation is None and diagnostic == expected
    assert _single_warning(caplog)["stage"] == stage


LANE_BUILDERS = [
    (lp.build_local_calendar_read_activation_client,
     P01_DIAG_CALENDAR_READ_ACTIVATION_UNAVAILABLE,
     "calendar_read_activation"),
    (lp.build_local_calendar_read_state_client,
     P01_DIAG_CALENDAR_READ_STATE_UNAVAILABLE,
     "calendar_read_state"),
    (lp.build_local_connector_tool_client,
     P01_DIAG_CONNECTOR_TOOL_UNAVAILABLE,
     "connector_tool"),
]


@pytest.mark.parametrize("builder, unavailable_code, prefix", LANE_BUILDERS)
@pytest.mark.parametrize("error_type, expected_code, suffix", [
    (lp.LocalEngineTransportError, P01_DIAG_TRANSPORT_CONSTRUCTOR_ERROR, "transport"),
    (ValueError, P01_DIAG_CLIENT_CONSTRUCTOR_ERROR, "constructor"),
    (RuntimeError, None, "compose"),
])
def test_local_p01_lane_builder_failures_are_per_cause(
        monkeypatch, caplog, builder, unavailable_code, prefix,
        error_type, expected_code, suffix):
    monkeypatch.setattr(lp, "local_p01_engine_config_from_env",
                        lambda env: (_p01_config(), None))
    monkeypatch.setattr(lp, "LocalEngineFetchBinding", _raising(error_type))
    with caplog.at_level(logging.WARNING, logger=lp._LOG.name):
        client, diagnostic = builder(P01_ENV)
    expected = expected_code or unavailable_code
    assert client is None and diagnostic == expected
    assert diagnostic in P01_COMPOSITION_DIAGNOSTICS
    assert _single_warning(caplog)["stage"] == f"{prefix}_{suffix}"
