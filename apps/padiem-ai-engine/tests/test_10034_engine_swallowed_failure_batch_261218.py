"""#10034 — ten more Engine swallowed failures keep their answer and log kind/place.

Each site keeps its previous return value or response. A failure now leaves one
WARNING line with the exception kind and raised place, never its message. A
normal call leaves no line.
"""
from __future__ import annotations

import asyncio
import importlib
import json
import logging
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

APP_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_ROOT.parents[1]
for _relative in (
    "packages/padiem-ai-core",
    "packages/padiem-control-plane",
    "apps/korean-ai-code-agent/src",
    "apps/padiem-ai-engine",
):
    _path = str(REPO_ROOT / _relative)
    if _path not in sys.path:
        sys.path.insert(0, _path)

from padiem_ai_core import (  # noqa: E402
    B14RouteMetadata,
    ExecutionResult,
    RunMetadata,
    RunStatus,
)

from app import authority_diagnostic as diagnostic  # noqa: E402
from app import drive_case_folder_service as folder_service  # noqa: E402
from app import drive_case_pdf_binary as pdf_binary  # noqa: E402
from app import drive_case_pdf_rpc as pdf_rpc  # noqa: E402
from app import pc_browser_execution as browser_execution  # noqa: E402
from app import streaming_service  # noqa: E402
from app.orchestration_service import OrchestrationEngineService  # noqa: E402
from app.service import ServiceResponse  # noqa: E402
from app.streaming_service import PreparedStream, STREAM_PATH, StreamingEngineService  # noqa: E402
from kagent.pc_browser_tools import BROWSER_OPEN_TOOL_ID  # noqa: E402
from kagent.pc_query_adapter import PC_QUERY_OWNER, PC_QUERY_RUN_SCOPE  # noqa: E402

SECRET = "swallowed-marker-fixture-must-not-leak"


class FakeWorkerEntrypoint:
    def __init__(self, ctx, env):
        self.ctx = ctx
        self.env = env


class _FakeResponse:
    def __init__(self, body=None, status=200, headers=None):
        self.body = body
        self.status = status
        self.headers = headers or {}


def _records(caplog, logger_name):
    return [record for record in caplog.records if record.name == logger_name]


def _only_entry(caplog, logger_name, *, event, stage, exception="RuntimeError"):
    records = _records(caplog, logger_name)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert SECRET not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (event, stage, exception)
    assert entry["at"] and entry["at"] != "unknown"
    assert "\\" not in entry["at"]
    return entry


@pytest.fixture
def worker_modules():
    saved = {name: sys.modules.get(name) for name in ("workers", "worker", "worker_identity")}
    stub = types.ModuleType("workers")
    stub.Request = lambda *args, **kwargs: None
    stub.Response = _FakeResponse
    stub.WorkerEntrypoint = FakeWorkerEntrypoint
    sys.modules["workers"] = stub
    for name in ("worker", "worker_identity"):
        sys.modules.pop(name, None)
    try:
        yield importlib.import_module("worker"), importlib.import_module("worker_identity")
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


# --- 1/2. authority diagnostic: parse verdict and operator header --------------------

def test_parse_verdict_failure_stays_invalid_and_logs(caplog):
    def broken(_raw):
        raise RuntimeError(SECRET)

    with caplog.at_level(logging.WARNING, logger=diagnostic.__name__):
        assert diagnostic._parse_verdict("fixture-registry", broken) == "INVALID"
    _only_entry(caplog, diagnostic.__name__, event="authority_diagnostic", stage="parse_verdict")


def test_parse_verdict_that_works_is_silent(caplog):
    seen = []

    def parser(raw):
        seen.append(raw)

    with caplog.at_level(logging.WARNING, logger=diagnostic.__name__):
        assert diagnostic._parse_verdict("fixture-registry", parser) == "OK"
    assert seen == ["fixture-registry"]
    assert _records(caplog, diagnostic.__name__) == []


def test_header_value_failure_stays_none_and_logs(caplog):
    class BrokenHeaders:
        def get(self, _name):
            raise RuntimeError(SECRET)

    with caplog.at_level(logging.WARNING, logger=diagnostic.__name__):
        assert diagnostic._header_value(BrokenHeaders(), "x-fixture-header") is None
    _only_entry(caplog, diagnostic.__name__, event="authority_diagnostic", stage="header_value")


def test_header_value_that_works_is_silent(caplog):
    headers = {"x-fixture-header": "fixture-header-value"}
    with caplog.at_level(logging.WARNING, logger=diagnostic.__name__):
        assert diagnostic._header_value(headers, "x-fixture-header") == "fixture-header-value"
    assert _records(caplog, diagnostic.__name__) == []


# --- 3/4. connector allowlist ports --------------------------------------------------

def _telegram_env(identity):
    env = SimpleNamespace()
    setattr(env, identity.ENGINE_TELEGRAM_BOT_TOKEN_ENV, "fixture-value")
    setattr(env, identity.ENGINE_TELEGRAM_PAIRED_CHAT_IDS_ENV, "fixture-chat")
    return env


def test_telegram_port_allowlist_failure_stays_none_and_logs(worker_modules, monkeypatch, caplog):
    _, identity = worker_modules

    def broken(_raw):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(identity, "parse_paired_chat_ids", broken)
    with caplog.at_level(logging.WARNING, logger=identity.__name__):
        assert identity._telegram_port_for_env(_telegram_env(identity)) is None
    _only_entry(caplog, identity.__name__, event="worker_identity", stage="telegram_port")


def test_telegram_port_allowlist_success_is_silent(worker_modules, monkeypatch, caplog):
    _, identity = worker_modules

    class DummyPort:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    monkeypatch.setattr(identity, "parse_paired_chat_ids", lambda _raw: frozenset({1}))
    monkeypatch.setattr(identity, "HttpxTelegramReadPort", DummyPort)
    with caplog.at_level(logging.WARNING, logger=identity.__name__):
        port = identity._telegram_port_for_env(_telegram_env(identity))
    assert isinstance(port, DummyPort)
    assert port.kwargs["paired_chat_ids"] == frozenset({1})
    assert _records(caplog, identity.__name__) == []


def _slack_env(identity):
    env = SimpleNamespace()
    setattr(env, identity.ENGINE_SLACK_BOT_TOKEN_ENV, "fixture-value")
    setattr(env, identity.ENGINE_SLACK_ALLOWED_CHANNELS_ENV, "fixture-channel")
    return env


def test_slack_port_allowlist_failure_stays_none_and_logs(worker_modules, monkeypatch, caplog):
    _, identity = worker_modules

    def broken(_raw):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(identity, "parse_slack_channel_ids", broken)
    with caplog.at_level(logging.WARNING, logger=identity.__name__):
        assert identity._slack_port_for_env(_slack_env(identity)) is None
    _only_entry(caplog, identity.__name__, event="worker_identity", stage="slack_port")


def test_slack_port_allowlist_success_is_silent(worker_modules, monkeypatch, caplog):
    _, identity = worker_modules

    class DummyPort:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    monkeypatch.setattr(identity, "parse_slack_channel_ids", lambda _raw: frozenset({"C012345"}))
    monkeypatch.setattr(identity, "HttpxSlackReadPort", DummyPort)
    with caplog.at_level(logging.WARNING, logger=identity.__name__):
        port = identity._slack_port_for_env(_slack_env(identity))
    assert isinstance(port, DummyPort)
    assert port.kwargs["allowed_channel_ids"] == frozenset({"C012345"})
    assert _records(caplog, identity.__name__) == []


# --- 5. Drive case-folder service generic boundary -----------------------------------

def _folder_body():
    return json.dumps({"workspace_ref": "ws_fixture", "project_id": "proj_fixture"}).encode()


def test_folder_service_unexpected_failure_stays_500_and_logs(monkeypatch, caplog):
    service = folder_service.DriveCaseFolderEngineService()

    async def broken(_path, _payload):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(service, "_dispatch", broken)
    with caplog.at_level(logging.WARNING, logger=folder_service.__name__):
        response = asyncio.run(service.handle(
            method="POST", path=folder_service.STATUS_PATH,
            content_type="application/json", body=_folder_body(),
        ))
    assert response.status_code == 500
    assert response.body["error"]["code"] == "drive_case_folder_failed"
    _only_entry(caplog, folder_service.__name__, event="drive_case_folder_service", stage="handle")


def test_folder_service_success_is_silent(monkeypatch, caplog):
    service = folder_service.DriveCaseFolderEngineService()

    async def good(_path, _payload):
        return ServiceResponse(status_code=200, body={"ok": True})

    monkeypatch.setattr(service, "_dispatch", good)
    with caplog.at_level(logging.WARNING, logger=folder_service.__name__):
        response = asyncio.run(service.handle(
            method="POST", path=folder_service.STATUS_PATH,
            content_type="application/json", body=_folder_body(),
        ))
    assert response.status_code == 200
    assert response.body == {"ok": True}
    assert _records(caplog, folder_service.__name__) == []


# --- 6/7. Drive case PDF binary route and RPC ----------------------------------------

def _pdf_body():
    return json.dumps({
        "app_id": pdf_binary.DRIVE_REFERENCE_APP_ID,
        "workspace_ref": "ws_fixture",
        "project_id": "proj_fixture",
        "file_id": "file_fixture",
    }).encode()


def test_pdf_binary_unexpected_failure_stays_500_and_logs(caplog):
    class BrokenService:
        async def read_binary(self, **_kwargs):
            raise RuntimeError(SECRET)

    with caplog.at_level(logging.WARNING, logger=pdf_binary.__name__):
        response = asyncio.run(pdf_binary.drive_case_pdf_binary_read(
            BrokenService(), body=_pdf_body(),
        ))
    assert response.status_code == 500
    assert json.loads(response.body)["error"]["code"] == "drive_case_pdf_failed"
    _only_entry(caplog, pdf_binary.__name__, event="drive_case_pdf_binary", stage="read")


def test_pdf_binary_success_is_silent(caplog):
    class GoodService:
        async def read_binary(self, **_kwargs):
            return {
                "payload": b"%PDF-fixture",
                "file": {"file_id": "file_fixture"},
                "version_evidence": {},
                "authorization": {},
            }

    with caplog.at_level(logging.WARNING, logger=pdf_binary.__name__):
        response = asyncio.run(pdf_binary.drive_case_pdf_binary_read(
            GoodService(), body=_pdf_body(),
        ))
    assert response.status_code == 200
    assert response.content_type == pdf_binary.B67_CASE_PDF_BINARY_CONTENT_TYPE
    assert _records(caplog, pdf_binary.__name__) == []


def _rpc_payload():
    return {"workspace_ref": "ws_fixture", "project_id": "proj_fixture", "file_id": "file_fixture"}


def test_pdf_rpc_unexpected_failure_stays_500_and_logs(caplog):
    class BrokenService:
        async def read(self, **_kwargs):
            raise RuntimeError(SECRET)

    with caplog.at_level(logging.WARNING, logger=pdf_rpc.__name__):
        result = asyncio.run(pdf_rpc.drive_case_pdf_rpc(
            BrokenService(), operation=pdf_rpc.READ_OPERATION, payload=_rpc_payload(),
        ))
    assert result["ok"] is False
    assert result["error"]["code"] == "drive_case_pdf_failed"
    _only_entry(caplog, pdf_rpc.__name__, event="drive_case_pdf_rpc", stage="rpc")


def test_pdf_rpc_success_is_silent(caplog):
    class GoodService:
        async def read(self, **_kwargs):
            return {"ok": True, "fixture": True}

    with caplog.at_level(logging.WARNING, logger=pdf_rpc.__name__):
        result = asyncio.run(pdf_rpc.drive_case_pdf_rpc(
            GoodService(), operation=pdf_rpc.READ_OPERATION, payload=_rpc_payload(),
        ))
    assert result == {"ok": True, "fixture": True}
    assert _records(caplog, pdf_rpc.__name__) == []


# --- 8. Streaming idempotency begin --------------------------------------------------

def _stream_payload():
    return {
        "app_id": "lovebud",
        "agent": {
            "id": "relationship-coach",
            "title": "Relationship Coach",
            "description": "Bounded assistant.",
            "system_instruction": "Answer calmly.",
            "task_type": "korean",
            "optimize_for": "korean",
            "max_tokens": 512,
            "required_capabilities": ["free"],
            "model_policy": {
                "model": "testowner/example-model.v1",
                "allow_external_fallback": False,
            },
        },
        "messages": [{"role": "user", "content": "안녕"}],
        "session_id": "session-1",
        "trace_id": "trace-1",
        "execution_context": {"trace_id": "trace-1", "idempotency_key": "idem-fixture-1"},
    }


def _never_runtime(_app_id):
    raise AssertionError("runtime must not run")


def test_streaming_idempotency_begin_failure_stays_503_and_logs(caplog):
    class BrokenAdapter:
        async def begin(self, **_kwargs):
            raise RuntimeError(SECRET)

    service = StreamingEngineService(
        runtime_factory=_never_runtime,
        b14_service_bound=True,
        idempotency_adapter=BrokenAdapter(),
    )
    with caplog.at_level(logging.WARNING, logger=streaming_service.__name__):
        response = asyncio.run(service.prepare(
            method="POST", path=STREAM_PATH,
            content_type="application/json", body=json.dumps(_stream_payload()).encode(),
        ))
    assert isinstance(response, ServiceResponse)
    assert response.status_code == 503
    assert response.body["error"]["code"] == "idempotency_unavailable"
    _only_entry(caplog, streaming_service.__name__, event="streaming_service", stage="idempotency_begin")


def test_streaming_idempotency_replay_is_silent(caplog):
    class ReplayAdapter:
        async def begin(self, **_kwargs):
            return ExecutionResult(
                answer="fixture answer",
                route=B14RouteMetadata(),
                metadata=RunMetadata(
                    trace_id="trace-1",
                    app_id="lovebud",
                    agent_id="relationship-coach",
                    status=RunStatus.COMPLETED,
                ),
            )

    service = StreamingEngineService(
        runtime_factory=_never_runtime,
        b14_service_bound=True,
        idempotency_adapter=ReplayAdapter(),
    )
    with caplog.at_level(logging.WARNING, logger=streaming_service.__name__):
        prepared = asyncio.run(service.prepare(
            method="POST", path=STREAM_PATH,
            content_type="application/json", body=json.dumps(_stream_payload()).encode(),
        ))
    assert isinstance(prepared, PreparedStream)
    assert prepared.replayed is True
    assert _records(caplog, streaming_service.__name__) == []


# --- 9. Durable tool result ledger factory ------------------------------------------

def test_tool_result_ledger_factory_failure_stays_none_and_logs(caplog):
    def broken(_app_id, _subject_id):
        raise RuntimeError(SECRET)

    service = OrchestrationEngineService(
        runtime_factory=lambda _app_id: object(),
        b14_service_bound=True,
        tool_result_ledger_factory=broken,
    )
    with caplog.at_level(logging.WARNING, logger="app.orchestration_service"):
        assert service._tool_result_ledger("b62", "subject:fixture") is None
    _only_entry(caplog, "app.orchestration_service",
                event="orchestration_service", stage="tool_result_ledger")


def test_tool_result_ledger_factory_success_is_silent(caplog):
    sentinel = object()

    def good(_app_id, _subject_id):
        return sentinel

    service = OrchestrationEngineService(
        runtime_factory=lambda _app_id: object(),
        b14_service_bound=True,
        tool_result_ledger_factory=good,
    )
    with caplog.at_level(logging.WARNING, logger="app.orchestration_service"):
        assert service._tool_result_ledger("b62", "subject:fixture") is sentinel
    assert _records(caplog, "app.orchestration_service") == []


# --- 10. PC browser handler unexpected failure ---------------------------------------

def _browser_context():
    owner = ("subject:fixture", "run_fixture", "padiem-chat", "device_fixture")
    owner_token = PC_QUERY_OWNER.set(owner)
    scope_token = PC_QUERY_RUN_SCOPE.set({})
    return owner, owner_token, scope_token


def test_browser_handler_unexpected_failure_stays_unavailable_and_logs(monkeypatch, caplog):
    owner, owner_token, scope_token = _browser_context()
    try:
        def broken(_tool_id, _arguments):
            raise RuntimeError(SECRET)

        monkeypatch.setattr(browser_execution, "validate_arguments", broken)
        handler = browser_execution._make_pc_browser_handler(
            tool_id=BROWSER_OPEN_TOOL_ID,
            service=object(),
            request_factory=lambda *args, **kwargs: None,
            secret="fixture-value",
            poll_interval=0,
        )
        with caplog.at_level(logging.WARNING, logger=browser_execution.__name__):
            result = asyncio.run(handler({"url": "https://example.com/"}))
    finally:
        PC_QUERY_RUN_SCOPE.reset(scope_token)
        PC_QUERY_OWNER.reset(owner_token)
    assert result["ok"] is False
    assert result["execution_confirmed"] is False
    assert result["dispatch_id"] is None
    assert result["action_verification"]["reason"] == "pc_browser_unavailable"
    assert owner[1] == "run_fixture"
    _only_entry(caplog, browser_execution.__name__,
                event="pc_browser_execution", stage="handler")


def test_browser_handler_success_is_silent(monkeypatch, caplog):
    owner, owner_token, scope_token = _browser_context()
    dispatch_id = "dsp_" + "a" * 32
    row = {
        "dispatch_id": dispatch_id,
        "kind": "command",
        "run_id": owner[1],
        "device_id": owner[3],
    }

    async def fake_call(*, service, request_factory, secret, owner, payload, mode):
        del service, request_factory, secret, owner, payload
        if mode == "dispatch":
            return {"dispatch": dict(row)}
        if mode == "command_status":
            return {"dispatch": {**row, "state": "done"}}
        if mode == "result":
            return {"dispatch": {
                **row,
                "state": "done",
                "termination": "exited",
                "exit_code": 0,
                "output": json.dumps({
                    "ok": "true",
                    "result": {
                        "state": "opened",
                        "url": "https://example.com/",
                        "title": "Example Domain",
                    },
                }),
            }}
        raise AssertionError(mode)

    try:
        monkeypatch.setattr(browser_execution, "_signed_browser_call", fake_call)
        handler = browser_execution._make_pc_browser_handler(
            tool_id=BROWSER_OPEN_TOOL_ID,
            service=object(),
            request_factory=lambda *args, **kwargs: None,
            secret="fixture-value",
            poll_interval=0,
        )
        with caplog.at_level(logging.WARNING, logger=browser_execution.__name__):
            result = asyncio.run(handler({"url": "https://example.com/"}))
    finally:
        PC_QUERY_RUN_SCOPE.reset(scope_token)
        PC_QUERY_OWNER.reset(owner_token)
    assert result["ok"] is True
    assert result["execution_confirmed"] is True
    assert result["dispatch_id"] == dispatch_id
    assert _records(caplog, browser_execution.__name__) == []
