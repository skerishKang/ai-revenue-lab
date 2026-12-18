"""#10034 묶음 A: swallowed failures leave one bounded log line.

Covers the first eight 'middle' sites from the issue table; the second chat_routes
site shares its file with the first and is covered here too. Each site keeps its
return value and behaviour, and logs only event, stage, exception and place.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
import json
import logging
from types import SimpleNamespace

from app import chat_routes
from app import connector_retention
from app import external_token_revoke
from app import mcp_gateway_shell as shell
from app import ops_audit_store
from app import oracle_mesh_result_routes as result_routes
from app import pc_work_context
from app import shared_session_revoke

SECRET = "acct-secret-9 S-1-5-21-9999999999-8888888888-7777777777-1001"
USER = "usr_" + "a" * 32


def _records(caplog, logger_name):
    return [record for record in caplog.records if record.name == logger_name]


def _only_entry(caplog, logger_name, *, event, stage, exception):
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


class _Statement:
    def __init__(self, db, sql):
        self.db = db
        self.sql = sql
        self.params = ()

    def bind(self, *params):
        self.params = params
        return self

    async def first(self):
        if self.db.error is not None:
            raise self.db.error
        return self.db.row

    async def run(self):
        if self.db.error is not None:
            raise self.db.error
        self.db.runs.append((self.sql, self.params))
        return {"meta": {"changes": 1}}


class _Db:
    def __init__(self, *, row=None, error=None):
        self.row = row
        self.error = error
        self.runs = []

    def prepare(self, sql):
        return _Statement(self, sql)


def _request(db):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(account_data_db=db)))


# --- 3. shared session revoke: shadow subject -------------------------------------------


async def test_shadow_subject_failure_logs_and_returns_none(caplog):
    db = _Db(error=RuntimeError(SECRET))
    with caplog.at_level(logging.WARNING, logger=shared_session_revoke.__name__):
        assert await shared_session_revoke._shadow_subject(_request(db), USER) is None
    entry = _only_entry(caplog, shared_session_revoke.__name__,
                        event="shared_session_revoke", stage="shadow_subject",
                        exception="RuntimeError")
    assert entry["at"].endswith(":first")


async def test_shadow_subject_success_stays_silent(caplog):
    db = _Db(row={"canonical_subject_id": "sub_abc"})
    with caplog.at_level(logging.WARNING, logger=shared_session_revoke.__name__):
        assert await shared_session_revoke._shadow_subject(_request(db), USER) == "sub_abc"
    assert _records(caplog, shared_session_revoke.__name__) == []


# --- 4. shared session revoke: pending flush --------------------------------------------


async def test_shared_session_flush_failure_logs_and_returns_false(caplog):
    db = _Db(error=RuntimeError(SECRET))
    with caplog.at_level(logging.WARNING, logger=shared_session_revoke.__name__):
        assert await shared_session_revoke.flush_pending(_request(db), USER) is False
    entry = _only_entry(caplog, shared_session_revoke.__name__,
                        event="shared_session_revoke", stage="flush_pending",
                        exception="RuntimeError")
    assert entry["at"].endswith(":first")


async def test_shared_session_flush_success_stays_silent(caplog):
    db = _Db(row=None)
    with caplog.at_level(logging.WARNING, logger=shared_session_revoke.__name__):
        assert await shared_session_revoke.flush_pending(_request(db), USER) is True
    assert _records(caplog, shared_session_revoke.__name__) == []


# --- 5. external token revoke: pending flush --------------------------------------------


async def test_external_token_flush_failure_logs_and_returns_false(caplog):
    db = _Db(error=RuntimeError(SECRET))
    with caplog.at_level(logging.WARNING, logger=external_token_revoke.__name__):
        assert await external_token_revoke.flush_pending(_request(db), USER) is False
    entry = _only_entry(caplog, external_token_revoke.__name__,
                        event="external_token_revoke", stage="flush_pending",
                        exception="RuntimeError")
    assert entry["at"].endswith(":first")


async def test_external_token_flush_success_stays_silent(caplog):
    db = _Db(row=None)
    with caplog.at_level(logging.WARNING, logger=external_token_revoke.__name__):
        assert await external_token_revoke.flush_pending(_request(db), USER) is True
    assert _records(caplog, external_token_revoke.__name__) == []


# --- 6. operations audit store: append ---------------------------------------------------


async def test_ops_audit_append_failure_logs_and_returns_false(caplog):
    store = ops_audit_store.OpsAuditStore(_Db(error=RuntimeError(SECRET)))
    with caplog.at_level(logging.WARNING, logger=ops_audit_store.__name__):
        assert await store.append(
            actor_user_id="ops-tool", action="member_view",
            target_type="member", target_id="member_1",
        ) is False
    entry = _only_entry(caplog, ops_audit_store.__name__,
                        event="ops_audit_store", stage="append",
                        exception="RuntimeError")
    assert entry["at"].endswith(":run")


async def test_ops_audit_append_success_stays_silent(caplog):
    db = _Db()
    store = ops_audit_store.OpsAuditStore(db)
    with caplog.at_level(logging.WARNING, logger=ops_audit_store.__name__):
        assert await store.append(
            actor_user_id="ops-tool", action="member_view",
            target_type="member", target_id="member_1",
        ) is True
    assert db.runs
    assert _records(caplog, ops_audit_store.__name__) == []


# --- 7. connector retention: host in-flight reader --------------------------------------


def test_host_in_flight_reader_failure_logs_and_returns_none_pair(monkeypatch, caplog):
    monkeypatch.setattr("app.local_cpython._queue_env", lambda: {})

    def broken(*_args, **_kwargs):
        raise RuntimeError(SECRET)

    monkeypatch.setattr("app.queue_store_proxy.build_queue_client", broken)
    with caplog.at_level(logging.WARNING, logger=connector_retention.__name__):
        assert connector_retention._host_in_flight_reader(object()) == (None, None)
    entry = _only_entry(caplog, connector_retention.__name__,
                        event="connector_retention", stage="host_in_flight_reader",
                        exception="RuntimeError")
    assert entry["at"].endswith(":broken")


def test_host_in_flight_reader_local_success_stays_silent(monkeypatch, caplog):
    monkeypatch.setattr("app.local_cpython._queue_env", lambda: {})
    monkeypatch.setattr("app.queue_store_proxy.build_queue_client", lambda env: None)
    monkeypatch.setattr(connector_retention, "local_in_flight_reader", lambda binding: "reader")
    with caplog.at_level(logging.WARNING, logger=connector_retention.__name__):
        assert connector_retention._host_in_flight_reader(object()) == ("reader", None)
    assert _records(caplog, connector_retention.__name__) == []


# --- 8. MCP gateway shell: settle job run -----------------------------------------------


class _SealHistory:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    async def seal_connector_run(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return True


def _settle_request(history):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(history_store=history)))


async def test_settle_job_run_failure_logs_and_returns_none(monkeypatch, caplog):
    logger = logging.getLogger("test_10034_mid_a.shell")
    monkeypatch.setattr(shell, "_LOGGER", logger)
    history = _SealHistory(RuntimeError(SECRET))
    with caplog.at_level(logging.WARNING, logger=logger.name):
        result = await shell._settle_job_run(
            _settle_request(history), uid=USER, run_id="run_1", state="failed")
    assert result is None
    entry = _only_entry(caplog, logger.name, event="mcp_gateway_shell",
                        stage="settle_job_run", exception="RuntimeError")
    assert entry["at"].endswith(":seal_connector_run")


async def test_settle_job_run_success_stays_silent(monkeypatch, caplog):
    logger = logging.getLogger("test_10034_mid_a.shell_ok")
    monkeypatch.setattr(shell, "_LOGGER", logger)
    history = _SealHistory()
    with caplog.at_level(logging.WARNING, logger=logger.name):
        result = await shell._settle_job_run(
            _settle_request(history), uid=USER, run_id="run_1", state="failed")
    assert result is None
    assert history.calls == [{"user_id": USER, "run_id": "run_1",
                              "summary": "failed", "status": "failed"}]
    assert _records(caplog, logger.name) == []


# --- 9. Oracle Mesh result routes: close connector run ----------------------------------


async def test_close_connector_run_failure_logs_and_returns_none(monkeypatch, caplog):
    logger = logging.getLogger("test_10034_mid_a.result")
    monkeypatch.setattr(result_routes, "_RESULT_LOG", logger)
    history = _SealHistory(RuntimeError(SECRET))
    dispatch = {"user_id": USER, "run_id": "run_1"}
    with caplog.at_level(logging.WARNING, logger=logger.name):
        result = await result_routes._close_connector_run(history, dispatch, "summary")
    assert result is None
    entry = _only_entry(caplog, logger.name, event="oracle_mesh_result_routes",
                        stage="close_connector_run", exception="RuntimeError")
    assert entry["at"].endswith(":seal_connector_run")


async def test_close_connector_run_success_stays_silent(monkeypatch, caplog):
    logger = logging.getLogger("test_10034_mid_a.result_ok")
    monkeypatch.setattr(result_routes, "_RESULT_LOG", logger)
    history = _SealHistory()
    dispatch = {"user_id": USER, "run_id": "run_1"}
    with caplog.at_level(logging.WARNING, logger=logger.name):
        result = await result_routes._close_connector_run(history, dispatch, "summary")
    assert result is None
    assert history.calls == [{"user_id": USER, "run_id": "run_1",
                              "summary": "summary", "status": "completed"}]
    assert _records(caplog, logger.name) == []


# --- 10-11. chat routes: PC work context preflight --------------------------------------


class _PreflightRequest:
    def __init__(self):
        self.app = SimpleNamespace(state=SimpleNamespace(
            usage_gate_enforced=False, calendar_store=None,
            central_model_policy_store=None, b14_catalog_source=None,
            auto_grounding=SimpleNamespace(decide=lambda *args, **kwargs: None),
            b14_client=SimpleNamespace(complete=self._complete),
        ))
        self.headers = {}
        self.completed = []

    async def _complete(self, messages, **kwargs):
        self.completed.append(kwargs)
        return {"answer": "ok", "runtime": "mock"}


async def test_stream_preflight_pc_context_failure_logs_and_returns_none(monkeypatch, caplog):
    request = _PreflightRequest()
    timing = SimpleNamespace(mark=lambda name: None)

    async def drive(request, latest_user_text):
        return (None, ())

    async def broken(request, *, owner_id):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(chat_routes, "drive_general_grounding", drive)
    monkeypatch.setattr(pc_work_context, "build_pc_work_context_text", broken)
    messages = [{"role": "user", "content": "hello"}]
    with caplog.at_level(logging.WARNING, logger=chat_routes._LOG.name):
        response, values = await chat_routes._api_chat_stream_preflight(
            request, timing, USER, messages, "")
    assert response is None
    assert values[4] is None
    entry = _only_entry(caplog, chat_routes._LOG.name, event="chat_routes",
                        stage="pc_preflight", exception="RuntimeError")
    assert entry["at"].endswith(":broken")


async def test_stream_preflight_pc_context_success_stays_silent(monkeypatch, caplog):
    request = _PreflightRequest()
    timing = SimpleNamespace(mark=lambda name: None)

    async def drive(request, latest_user_text):
        return (None, ())

    async def pc(request, *, owner_id):
        return "pc context"

    monkeypatch.setattr(chat_routes, "drive_general_grounding", drive)
    monkeypatch.setattr(pc_work_context, "build_pc_work_context_text", pc)
    messages = [{"role": "user", "content": "hello"}]
    with caplog.at_level(logging.WARNING, logger=chat_routes._LOG.name):
        response, values = await chat_routes._api_chat_stream_preflight(
            request, timing, USER, messages, "")
    assert response is None
    assert values[4] == "pc context"
    assert _records(caplog, chat_routes._LOG.name) == []


def _patch_api_chat(monkeypatch, *, pc):
    values = ({}, [{"role": "user", "content": "hello"}], None, None, (),
              None, None, None, None, USER, None, None)

    async def intake(request):
        return None, values

    async def history_reference(request, raw, conversation_id, reference_context):
        return None, None, reference_context

    async def drive(request, latest_user_text):
        return (None, ())

    async def record_util(request, util_scope):
        return None

    @asynccontextmanager
    async def tier_context(request, tier):
        yield

    async def guard(*args, **kwargs):
        return None

    monkeypatch.setattr(chat_routes, "_api_chat_intake", intake)
    monkeypatch.setattr(chat_routes, "maybe_history_reference", history_reference)
    monkeypatch.setattr(chat_routes, "drive_general_grounding", drive)
    monkeypatch.setattr(pc_work_context, "build_pc_work_context_text", pc)
    monkeypatch.setattr(chat_routes, "record_util_for_request", record_util)
    monkeypatch.setattr(chat_routes, "chat_request_tier_context", tier_context)
    monkeypatch.setattr(chat_routes, "resolve_request_model_policy",
                        lambda messages: SimpleNamespace(model_id="test/model"))
    monkeypatch.setattr(chat_routes, "create_guard_from_request", guard)
    monkeypatch.setattr(chat_routes, "apply_guard_to_client", lambda client, guard: client)


async def test_api_chat_pc_context_failure_logs_and_still_answers(monkeypatch, caplog):
    request = _PreflightRequest()

    async def broken(request, *, owner_id):
        raise RuntimeError(SECRET)

    _patch_api_chat(monkeypatch, pc=broken)
    with caplog.at_level(logging.WARNING, logger=chat_routes._LOG.name):
        response = await chat_routes.api_chat(request)
    assert response.status_code == 200
    assert json.loads(response.body)["answer"] == "ok"
    entry = _only_entry(caplog, chat_routes._LOG.name, event="chat_routes",
                        stage="pc_preflight", exception="RuntimeError")
    assert entry["at"].endswith(":broken")


async def test_api_chat_pc_context_success_stays_silent(monkeypatch, caplog):
    request = _PreflightRequest()

    async def pc(request, *, owner_id):
        return "pc context"

    _patch_api_chat(monkeypatch, pc=pc)
    with caplog.at_level(logging.WARNING, logger=chat_routes._LOG.name):
        response = await chat_routes.api_chat(request)
    assert response.status_code == 200
    assert request.completed and request.completed[0]["additional_system_context"] == "pc context"
    assert _records(caplog, chat_routes._LOG.name) == []
