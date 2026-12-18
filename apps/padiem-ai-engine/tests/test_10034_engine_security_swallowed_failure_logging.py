"""#10034 — ten Engine security/permission failures keep their answer and log kind/place.

Each site answers what it answered before: the same fail-closed response or ``None``.
What is new is one WARNING line with the exception kind and raised location, never
its message. A successful call leaves no line.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import importlib
import json
import logging
import sys
import types
from types import SimpleNamespace

import pytest

from padiem_ai_core.agent_approval import ApprovalPause, ApprovalRequirement, tool_invocation_digest
from padiem_ai_core.memory import (
    MemoryNamespace, MemoryProvenance, MemoryScope,
    MemoryWriteAuthorization, MemoryWriteOrigin, MemoryWritePolicy,
)
from padiem_ai_core.memory_receipt import MemoryWriteDisposition, MemoryWriteReceipt
from padiem_ai_core.tool_runtime import ToolInvocation

from app import document_context_service as doc_service
from app import orchestration_service as orch
from app.agent_preview_authority import (
    DEPLOY_ENV_NAME, ENABLE_ENV_NAME, PREVIEW_ENABLE_MARKER, _env_value, preview_lane_enabled,
)
from app.approval_smoke_binding import (
    APPROVAL_SMOKE_AGENT_ID, APPROVAL_SMOKE_APP_ID,
    APPROVAL_SMOKE_RUNTIME_TOOL_ID, build_approval_smoke_binding,
)
from app.approval_verifier import AuthenticatedFirstPartyApprovalDecisionVerifier
from app.document_context_service import DocumentContextEngineService, TrustedCallerScope
from app.idempotency_binding import CloudflareD1IdempotencyAdapter
from app.idempotency_replay_service import IdempotencyReplayEngineService
from app.memory_service import (
    EngineMemoryWriteBinding, MemoryRetrievalEngineService, MemoryWriteClassification,
)
from app.orchestration_continuation import ContinuationRecord, InMemoryContinuationStore
from app.orchestration_service import OrchestrationEngineService
from app.tool_execution_service import ToolExecutionEngineService
from app.web_xlsx_p01_tool_binding import (
    AGENT_ID as READ_AGENT_ID, APP_ID as READ_APP_ID,
    CANONICAL_TOOL as READ_CANONICAL_TOOL, RUNTIME_TOOL as READ_RUNTIME_TOOL,
)
from app.web_xlsx_quote_write_tool_binding import (
    AGENT_ID as WRITE_AGENT_ID, APP_ID as WRITE_APP_ID,
    CANONICAL_TOOL as WRITE_CANONICAL_TOOL, RUNTIME_TOOL as WRITE_RUNTIME_TOOL,
)

MARKER = "synthetic-failure-marker-must-not-leak"
MEMORY_APP = "b61-conformance"
LOGGER_TOOL = "app.tool_execution_service"
LOGGER_DOC = "app.document_context_service"
LOGGER_MEMORY = "app.memory_service"
LOGGER_ORCH = "app.orchestration_service"
LOGGER_IDEMPOTENCY = "app.idempotency_replay_service"

def _records(caplog, logger_name):
    return [record for record in caplog.records if record.name == logger_name]

def _only_entry(caplog, logger_name, *, event, stage, exception="RuntimeError"):
    records = _records(caplog, logger_name)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert MARKER not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (event, stage, exception)
    assert entry["at"] and entry["at"] != "unknown"
    assert "E:" not in entry["at"] and "\\" not in entry["at"]
    return entry

# --- 1. preview authority environment gate ---------------------------------------------
class _BrokenEnv:
    def __getattr__(self, _name):
        raise RuntimeError(MARKER)

def test_preview_env_read_failure_stays_disabled_and_logs(caplog):
    with caplog.at_level(logging.WARNING, logger=_env_value.__module__):
        assert preview_lane_enabled(_BrokenEnv()) is False
    _only_entry(caplog, _env_value.__module__,
                event="agent_preview_authority", stage="env_value")

def test_preview_env_read_that_works_is_silent(caplog):
    env = {DEPLOY_ENV_NAME: "preview", ENABLE_ENV_NAME: PREVIEW_ENABLE_MARKER}
    with caplog.at_level(logging.WARNING, logger=_env_value.__module__):
        assert preview_lane_enabled(env) is True
    assert _records(caplog, _env_value.__module__) == []

# --- 2. idempotency durable replay authority -------------------------------------------
class _EmptyStatement:
    def bind(self, *_params):
        return self

    async def first(self):
        return None

class _EmptyD1:
    def prepare(self, _sql):
        return _EmptyStatement()

class _BrokenD1:
    def prepare(self, _sql):
        raise RuntimeError(MARKER)

async def _replay(adapter):
    service = IdempotencyReplayEngineService(idempotency_adapter=adapter)
    body = json.dumps({
        "app_id": "b62", "idempotency_key": "exec_1", "request_fingerprint": "f" * 64,
    }).encode("utf-8")
    return await service.handle(
        method="POST", path="/internal/v1/idempotency/completed/replay",
        content_type="application/json", body=body,
    )

def test_idempotency_replay_failure_is_503_and_logged(caplog):
    adapter = CloudflareD1IdempotencyAdapter(_BrokenD1())
    with caplog.at_level(logging.WARNING, logger=LOGGER_IDEMPOTENCY):
        response = asyncio.run(_replay(adapter))
    assert response.status_code == 503
    assert response.body["error"]["code"] == "idempotency_unavailable"
    _only_entry(caplog, LOGGER_IDEMPOTENCY,
                event="idempotency_replay_service", stage="durable_replay")

def test_idempotency_replay_that_works_is_silent(caplog):
    adapter = CloudflareD1IdempotencyAdapter(_EmptyD1())
    with caplog.at_level(logging.WARNING, logger=LOGGER_IDEMPOTENCY):
        response = asyncio.run(_replay(adapter))
    assert response.status_code == 200
    assert response.body["replayed"] is False
    assert _records(caplog, LOGGER_IDEMPOTENCY) == []

# --- 3. document scope authority -------------------------------------------------------
class _RaisingScopeAuthority:
    async def scope_for_request(self, **_kwargs):
        raise RuntimeError(MARKER)

class _ReturningScopeAuthority:
    async def scope_for_request(self, **_kwargs):
        return TrustedCallerScope(app_id="b62", subject_id="user.1", tenant_id="tenant.1")

def _document_service(authority):
    return DocumentContextEngineService(
        scope_authority=authority,
        document_resolver=SimpleNamespace(resolve=lambda *a, **k: None),
        evidence_storage=SimpleNamespace(store=lambda *a, **k: None),
    )

_DOC_REQUEST = {"app_id": "b62", "session_id": "sess:1", "document_ref": "att_fixture"}

def test_document_scope_authority_failure_is_503_and_logged(caplog):
    with caplog.at_level(logging.WARNING, logger=LOGGER_DOC):
        response = asyncio.run(
            _document_service(_RaisingScopeAuthority()).execute_document_context(_DOC_REQUEST)
        )
    assert response.status_code == 503
    assert response.body["error"]["code"] == "document_authority_unavailable"
    _only_entry(caplog, LOGGER_DOC, event="document_context_service", stage="scope_authority")

def test_document_scope_authority_that_works_is_silent(monkeypatch, caplog):
    class _Context:
        def to_dict(self):
            return {"kind": "text"}

    class _Evidence:
        evidence_id = "ev_10034"

    async def _bridge(*_args, **_kwargs):
        return _Context(), _Evidence()

    monkeypatch.setattr(doc_service, "att_to_context_evidence", _bridge)
    with caplog.at_level(logging.WARNING, logger=LOGGER_DOC):
        response = asyncio.run(
            _document_service(_ReturningScopeAuthority()).execute_document_context(_DOC_REQUEST)
        )
    assert response.status_code == 200
    assert response.body["ok"] is True
    assert _records(caplog, LOGGER_DOC) == []

# --- 4/5. memory write authority classification and persistence ------------------------
class _WriteAdapter:
    def __init__(self, *, error=None):
        self.error = error
        self.calls = 0

    async def write(self, prepared):
        self.calls += 1
        if self.error is not None:
            raise self.error
        request = prepared.request
        return MemoryWriteReceipt(
            memory_id=request.memory_id,
            namespace_key=request.namespace.key,
            idempotency_scope=request.idempotency_scope,
            disposition=MemoryWriteDisposition.CREATED,
            adapter_id="fixture-store",
            storage_ref="private-storage-1",
        )

def _classifier(*, error=None):
    def classify(candidate):
        if error is not None:
            raise error
        return MemoryWriteClassification(
            origin=MemoryWriteOrigin.USER_EXPLICIT,
            provenance=MemoryProvenance(
                source_type="attested_action",
                source_ref="private-server-ref-1",
                trace_id=candidate.trace_id,
            ),
        )
    return classify

def _memory_binding(*, classifier, adapter):
    namespace = MemoryNamespace(app_id=MEMORY_APP, scope=MemoryScope.USER, subject_id="u-1")
    return EngineMemoryWriteBinding(
        authorization=MemoryWriteAuthorization(
            app_id=MEMORY_APP, writable_namespaces=(namespace.key,),
            approved_model_proposals=("proposal-1",),
        ),
        adapter=adapter, classifier=classifier, write_policy=MemoryWritePolicy(),
    )

def _run_memory_write(service):
    return asyncio.run(service.write_payload({
        "app_id": MEMORY_APP, "memory_id": "mem-1",
        "namespace": {"scope": "user", "subject_id": "u-1"},
        "content": "remember to review chapter four",
        "idempotency_key": "idem-1", "trace_id": "trace-1",
    }))

@pytest.mark.parametrize("case,stage,code", [
    ("classifier", "write_authority_classification", "memory_write_authority_unavailable"),
    ("adapter", "authorized_write_persist", "memory_write_provider_unavailable"),
])
def test_memory_write_failure_is_503_and_logged(caplog, case, stage, code):
    adapter = _WriteAdapter(error=RuntimeError(MARKER) if case == "adapter" else None)
    classifier = _classifier(error=RuntimeError(MARKER) if case == "classifier" else None)
    binding = _memory_binding(classifier=classifier, adapter=adapter)
    service = MemoryRetrievalEngineService(write_bindings={MEMORY_APP: binding})
    with caplog.at_level(logging.WARNING, logger=LOGGER_MEMORY):
        response = _run_memory_write(service)
    assert response.status_code == 503
    assert response.body["error"]["code"] == code
    assert adapter.calls == (1 if case == "adapter" else 0)
    _only_entry(caplog, LOGGER_MEMORY, event="memory_service", stage=stage)

def test_memory_write_success_is_silent(caplog):
    adapter = _WriteAdapter()
    binding = _memory_binding(classifier=_classifier(), adapter=adapter)
    service = MemoryRetrievalEngineService(write_bindings={MEMORY_APP: binding})
    with caplog.at_level(logging.WARNING, logger=LOGGER_MEMORY):
        response = _run_memory_write(service)
    assert response.status_code == 200
    assert response.body["ok"] is True
    assert adapter.calls == 1
    assert _records(caplog, LOGGER_MEMORY) == []

# --- 6/7. XLSX owner READ and WRITE approval guards ------------------------------------
class _ToolStore:
    def __init__(self, record, state):
        self.record, self.state = record, state

    async def issue(self, **_kwargs):
        return "cont_10034_tool"

    async def resolve(self, **_kwargs):
        return self.record

    async def claim(self, **_kwargs):
        return self.record

    async def commit(self, **_kwargs):
        return None

    async def release(self, **_kwargs):
        return None

    async def load_tool_pending(self, **_kwargs):
        return self.state

def _tool_guard_service(app_id, agent_id, canonical_tool_id, runtime_tool, *, guard, write):
    now = datetime.now(timezone.utc)
    invocation = ToolInvocation(tool_id=runtime_tool, arguments={"fixture": "value"})
    pause = ApprovalPause(
        pause_id="pause_10034_tool", run_id="run_10034_tool",
        agent_runtime_id="agent_runtime_10034", tool_id=runtime_tool,
        invocation_sha256=tool_invocation_digest(invocation),
        requirement=ApprovalRequirement.USER_CONFIRMATION, step_index=1,
        created_at=now - timedelta(minutes=1), expires_at=now + timedelta(minutes=4),
    )
    record = ContinuationRecord(
        app_id=app_id, pause=pause, continuation_ref="cont_10034_tool", plan_id=None,
    )
    state = {
        "app_id": app_id, "canonical_agent_id": agent_id,
        "canonical_tool_id": canonical_tool_id, "tool_id": runtime_tool,
        "arguments": invocation.arguments_copy(),
    }
    kwargs = ({"web_quote_write_approval_grant": guard} if write else
              {"web_xlsx_owner_approval_grant": guard})
    service = ToolExecutionEngineService(
        approval_decision_verifier=AuthenticatedFirstPartyApprovalDecisionVerifier(),
        continuation_store=_ToolStore(record, state), **kwargs,
    )
    return service, {
        "app_id": app_id, "continuation_ref": "cont_10034_tool",
        "decision": {
            "decision_id": "decision_10034_tool", "pause_id": pause.pause_id,
            "outcome": "approved", "authority_ref": "user:owner",
            "evidence_ref": "session:fixture", "decided_at": now.isoformat(),
        },
    }

def _raising_guard(**_kwargs):
    raise RuntimeError(MARKER)

def _denying_guard(**_kwargs):
    return False

TOOL_GUARDS = [
    ("owner", READ_APP_ID, READ_AGENT_ID, READ_CANONICAL_TOOL, READ_RUNTIME_TOOL,
     False, "web_xlsx_owner_decision_guard",
     "web_xlsx_owner_grant_unavailable", "web_xlsx_owner_grant_denied"),
    ("write", WRITE_APP_ID, WRITE_AGENT_ID, WRITE_CANONICAL_TOOL, WRITE_RUNTIME_TOOL,
     True, "web_xlsx_write_approval_guard",
     "web_xlsx_write_grant_unavailable", "web_xlsx_write_grant_denied"),
]

@pytest.mark.parametrize("case,app,agent,canonical,tool,write,stage,code,denied", TOOL_GUARDS)
def test_web_xlsx_guard_failure_is_503_and_logged(
    caplog, case, app, agent, canonical, tool, write, stage, code, denied,
):
    service, payload = _tool_guard_service(
        app, agent, canonical, tool, guard=_raising_guard, write=write,
    )
    with caplog.at_level(logging.WARNING, logger=LOGGER_TOOL):
        response = asyncio.run(service.resume_payload(payload))
    assert response.status_code == 503
    assert response.body["error"]["code"] == code
    assert case in ("owner", "write")
    _only_entry(caplog, LOGGER_TOOL, event="tool_execution_service", stage=stage)

def test_working_owner_read_and_write_guards_are_silent(caplog):
    for _case, app, agent, canonical, tool, write, _stage, _code, denied in TOOL_GUARDS:
        service, payload = _tool_guard_service(
            app, agent, canonical, tool, guard=_denying_guard, write=write,
        )
        with caplog.at_level(logging.WARNING, logger=LOGGER_TOOL):
            response = asyncio.run(service.resume_payload(payload))
        assert response.status_code == 403
        assert response.body["error"]["code"] == denied
    assert _records(caplog, LOGGER_TOOL) == []

# --- 8. Office authorization receipt persistence ---------------------------------------
class _ProviderBombRuntime:
    async def run(self, _request):
        raise AssertionError("provider runtime must not run")

class _RaisingOfficeSink:
    async def record_verified_office_read(self, _receipt):
        raise RuntimeError(MARKER)

class _UnusedOfficeSink:
    async def record_verified_office_read(self, _receipt):
        return True

def _orchestration_service(*, sink):
    binding = build_approval_smoke_binding()
    store = InMemoryContinuationStore()
    service = OrchestrationEngineService(
        runtime_factory=lambda _app_id: _ProviderBombRuntime(),
        b14_service_bound=True, continuation_store=store,
        approval_decision_verifier=AuthenticatedFirstPartyApprovalDecisionVerifier(),
        tool_binding_resolver=lambda app_id: binding if app_id == APPROVAL_SMOKE_APP_ID else None,
        approved_office_read_sink=sink,
    )
    return service, store, binding

def _orchestration_payload(binding):
    profile = binding.resolve_authority(APPROVAL_SMOKE_AGENT_ID).compiled.runtime_profile
    return {
        "app_id": APPROVAL_SMOKE_APP_ID,
        "agent": {
            "id": profile.id, "title": profile.title, "description": profile.description,
            "system_instruction": profile.system_instruction, "task_type": profile.task_type,
            "optimize_for": profile.optimize_for, "max_tokens": profile.max_tokens,
            "model_policy": {"model": "test/none"},
        },
        "messages": [{"role": "user", "content": "Run the approval smoke fixture."}],
        "trace_id": "tr_10034_office_receipt",
        "execution_context": {"trace_id": "tr_10034_office_receipt", "timeout_seconds": 5.0},
        "agent_plan": {
            "agent_id": APPROVAL_SMOKE_AGENT_ID,
            "steps": [{
                "step_id": "step_1", "objective": "Confirm synthetic approval smoke",
                "tool_id": APPROVAL_SMOKE_RUNTIME_TOOL_ID,
            }],
        },
        "tool_arguments": {"step_1": {"nonce": "approval-smoke-1"}},
        "subject_id": "subject:approval-smoke",
        "require_evidence": False, "require_verification": False,
    }

async def _resume_after_pause(service, store, payload):
    paused = await service.orchestrate_payload(payload)
    assert paused.status_code == 200, paused.body
    continuation_ref = paused.body["orchestration"]["continuation_ref"]
    record = store.resolve(app_id=APPROVAL_SMOKE_APP_ID, continuation_ref=continuation_ref)
    decided_at = max(record.pause.created_at, datetime.now(timezone.utc))
    if decided_at > record.pause.expires_at:
        decided_at = record.pause.created_at
    resumed = {
        key: value for key, value in payload.items()
        if key not in {"require_evidence", "require_verification"}
    }
    resumed["continuation_ref"] = continuation_ref
    resumed["decision"] = {
        "decision_id": "dec_approval_smoke_1", "pause_id": record.pause.pause_id,
        "outcome": "approved", "authority_ref": "user:approval-smoke",
        "evidence_ref": "session:approval-smoke", "decided_at": decided_at.isoformat(),
    }
    return await service.resume_payload(resumed)

def test_office_receipt_persistence_failure_is_503_and_logged(monkeypatch, caplog):
    service, store, binding = _orchestration_service(sink=_RaisingOfficeSink())
    monkeypatch.setattr(orch, "prepare_approved_office_read_receipt", lambda **_kwargs: object())
    with caplog.at_level(logging.WARNING, logger=LOGGER_ORCH):
        response = asyncio.run(_resume_after_pause(service, store, _orchestration_payload(binding)))
    assert response.status_code == 503
    assert response.body["error"]["code"] == "office_approval_receipt_unavailable"
    _only_entry(caplog, LOGGER_ORCH, event="orchestration_service", stage="office_read_receipt")

def test_office_receipt_not_applicable_success_is_silent(caplog):
    service, store, binding = _orchestration_service(sink=_UnusedOfficeSink())
    with caplog.at_level(logging.WARNING, logger=LOGGER_ORCH):
        response = asyncio.run(_resume_after_pause(service, store, _orchestration_payload(binding)))
    assert response.status_code == 200
    assert response.body["ok"] is True
    assert _records(caplog, LOGGER_ORCH) == []

# --- 9/10. B14 service proof secret retrieval (identity and legacy entrypoints) -------
class _BrokenGetter:
    def get(self):
        raise RuntimeError(MARKER)

class _FakeWorkerEntrypoint:
    def __init__(self, _ctx, _env):
        pass

@pytest.fixture
def worker_modules():
    saved = {name: sys.modules.get(name) for name in ("workers", "worker", "worker_identity")}
    stub = types.ModuleType("workers")
    stub.Request = lambda *args, **kwargs: None
    stub.Response = lambda *args, **kwargs: SimpleNamespace()
    stub.WorkerEntrypoint = _FakeWorkerEntrypoint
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

def test_proof_secret_getter_failure_returns_none_and_logs(worker_modules, caplog):
    legacy, identity = worker_modules
    env = SimpleNamespace(PADIEM_B14_SERVICE_PROOF_SECRET=_BrokenGetter())
    for module in (legacy, identity):
        with caplog.at_level(logging.WARNING, logger=module.__name__):
            assert asyncio.run(module._resolve_b14_proof_secret(env)) is None
        _only_entry(caplog, module.__name__,
                    event=module.__name__, stage="resolve_b14_proof_secret")

def test_proof_secret_read_that_works_is_silent(worker_modules, caplog):
    legacy, identity = worker_modules
    env = SimpleNamespace(PADIEM_B14_SERVICE_PROOF_SECRET="fixture-proof-value")
    for module in (legacy, identity):
        with caplog.at_level(logging.WARNING, logger=module.__name__):
            assert asyncio.run(module._resolve_b14_proof_secret(env)) == "fixture-proof-value"
        assert _records(caplog, module.__name__) == []
