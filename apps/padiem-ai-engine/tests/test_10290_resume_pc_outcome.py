"""#10290 a resumed approval keeps the PC step outcome it ended with."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from padiem_ai_core import (
    ApprovalOutcome,
    ApprovalPause,
    ApprovalRequirement,
    B14RouteMetadata,
    ExecutionResult,
    OrchestrationResult,
    RunMetadata,
    RunStatus,
    VerifiedApprovalDecision,
)

import app.execution_admission_service as admissions_mod
import app.orchestration_identity_service as identity_mod
from app.continuation_binding import InMemoryIdentityBoundContinuationStore
from app.continuation_identity import build_continuation_execution_identity
from app.execution_admission import TrustedExecutionAdmission
from app.execution_admission_service import AdmissionBoundOrchestrationEngineService
from app.orchestration_identity_service import IdentityBoundOrchestrationEngineService
from app.orchestration_service import _parse_agent_plan
from app.service import build_execution_request

APP_ID = "padiem-chat"
AGENT_ID = "agent:padiem:chat-pc-query@1"


class _Verifier:
    def verify(self, submission, *, pause, app_id):
        return VerifiedApprovalDecision(
            decision_id=submission.decision_id,
            pause_id=submission.pause_id,
            outcome=submission.outcome,
            authority_ref=submission.authority_ref,
            evidence_ref=submission.evidence_ref,
            decided_at=submission.decided_at,
        )


def _payload() -> dict:
    return {
        "app_id": APP_ID,
        "agent": {
            "id": "agent:padiem:test_pc_1",
            "title": "PC",
            "description": "PC",
            "system_instruction": "PC",
            "task_type": "general",
            "optimize_for": "balanced",
            "max_tokens": 2048,
            "required_capabilities": ["chat"],
            "model_policy": {"model": "test/route"},
        },
        "messages": [{"role": "user", "content": "PC 드라이브를 확인해줘"}],
        "session_id": "session_resume_pc",
        "trace_id": "tr_resume_pc",
        "execution_context": {"trace_id": "tr_resume_pc", "timeout_seconds": 15.0},
        "subject_id": "subject_resume_pc",
        "max_retries": 3,
        "require_evidence": False,
        "require_verification": False,
        "agent_plan": {
            "agent_id": AGENT_ID,
            "steps": [
                {"step_id": "query_drives", "objective": "Query PC drives",
                 "tool_id": "claw.pc.query_drives"},
            ],
        },
    }


def _pause(payload: dict) -> ApprovalPause:
    now = datetime.now(timezone.utc)
    return ApprovalPause(
        pause_id="pause_resume_pc",
        run_id="run_resume_pc",
        agent_runtime_id=payload["agent"]["id"],
        tool_id="claw.pc.query_drives",
        invocation_sha256="0" * 64,
        requirement=ApprovalRequirement.EXTERNAL_AUTHORIZATION,
        step_index=1,
        created_at=now,
        expires_at=now + timedelta(minutes=10),
        trace_id="tr_resume_pc",
        plan_id=AGENT_ID,
    )


def _decision() -> dict:
    return {
        "decision_id": "decision_resume_pc",
        "pause_id": "pause_resume_pc",
        "outcome": ApprovalOutcome.APPROVED.value,
        "authority_ref": "user:admin",
        "evidence_ref": "session:auth",
        "decided_at": datetime.now(timezone.utc).isoformat(),
    }


def _issue(store: InMemoryIdentityBoundContinuationStore, payload: dict) -> str:
    _, request, context = build_execution_request({
        key: payload[key]
        for key in (
            "app_id", "agent", "messages", "session_id",
            "additional_system_context", "trace_id", "execution_context",
        ) if key in payload
    })
    assert context is not None
    identity = build_continuation_execution_identity(
        app_id=payload["app_id"], request=request, context=context,
        subject_id=payload.get("subject_id"),
        plan=_parse_agent_plan(payload.get("agent_plan")),
        recovery_policy=None, max_retries=payload.get("max_retries", 3),
        require_evidence=False, require_verification=False,
    )
    return store.issue(app_id=payload["app_id"], pause=_pause(payload),
                       execution_identity=identity)


class _Runner:
    driver = None
    pause = None

    def __init__(self, *, runtime=None, idempotency=None):
        pass

    def _result(self, request, *, pause=None):
        execution = ExecutionResult(
            answer="resumed" if pause is None else "paused",
            route=B14RouteMetadata(selected_provider="mock", selected_model="mock"),
            metadata=RunMetadata(
                trace_id=request.context.trace_id, app_id=request.app_id,
                agent_id=request.execution_request.agent.id,
                status=RunStatus.COMPLETED if pause is None else RunStatus.PAUSED,
            ),
        )
        return OrchestrationResult(
            execution_result=execution, context=request.context, app_id=request.app_id,
            subject_id=request.subject_id, plan=request.agent_plan, activated_skill=None,
            resolved_tool_ids=(), evidence_graph=None, claim_assessments=(),
            grounded_citations=(), events=(), approval_pause=pause,
        )

    async def run(self, request):
        assert request.agent_step_driver is type(self).driver
        return self._result(request, pause=type(self).pause)

    async def resume(self, request):
        assert request.agent_step_driver is type(self).driver
        return self._result(request)


class _Allowing:
    def resolve_admission(self, request):
        now = datetime.now(timezone.utc)
        return TrustedExecutionAdmission(
            decision_id="adm_pc_resume", app_id=request.app_id,
            subject_id=request.subject_id, capability=request.capability,
            allowed=True, authority_ref="control-plane:entitlement",
            policy_revision="policy:1", issued_at=now - timedelta(minutes=1),
            expires_at=now + timedelta(minutes=5),
            request_fingerprint=request.request_fingerprint,
        )


@pytest.mark.parametrize("outcome,reason,expected", [
    ("failed", "path_not_found",
     {"pc_outcome": "failed", "pc_failure_reason": "path_not_found"}),
    ("needs_info", None, {"pc_outcome": "needs_info"}),
    ("completed", None, {"pc_outcome": "completed"}),
])
def test_resumed_identity_engine_body_carries_pc_outcome(monkeypatch, outcome, reason, expected):
    store = InMemoryIdentityBoundContinuationStore()
    payload = _payload()
    ref = _issue(store, payload)
    driver = SimpleNamespace(pc_outcome=outcome, pc_failure_reason=reason)
    _Runner.driver = driver
    monkeypatch.setattr(identity_mod, "OrchestrationRunner", _Runner)
    service = IdentityBoundOrchestrationEngineService(
        runtime_factory=lambda app_id: object(),
        b14_service_bound=True,
        approval_decision_verifier=_Verifier(),
        continuation_store=store,
        pc_query_step_driver_factory=lambda *args, **kwargs: driver,
    )
    request = dict(payload)
    request["continuation_ref"] = ref
    request["decision"] = _decision()
    response = asyncio.run(service.resume_payload(request))
    assert response.status_code == 200, response.body
    orchestration = response.body["orchestration"]
    for key, value in expected.items():
        assert orchestration[key] == value
    if reason is None:
        assert "pc_failure_reason" not in orchestration


@pytest.mark.parametrize("outcome,reason,expected", [
    ("failed", "path_not_found",
     {"pc_outcome": "failed", "pc_failure_reason": "path_not_found"}),
    ("needs_info", None, {"pc_outcome": "needs_info"}),
    ("completed", None, {"pc_outcome": "completed"}),
])
def test_resumed_admission_engine_body_carries_pc_outcome(monkeypatch, outcome, reason, expected):
    store = InMemoryIdentityBoundContinuationStore()
    payload = _payload()
    driver = SimpleNamespace(pc_outcome=outcome, pc_failure_reason=reason)
    _Runner.driver = driver
    _Runner.pause = _pause(payload)
    monkeypatch.setattr(identity_mod, "OrchestrationRunner", _Runner)
    monkeypatch.setattr(admissions_mod, "OrchestrationRunner", _Runner)
    service = AdmissionBoundOrchestrationEngineService(
        runtime_factory=lambda app_id: object(), b14_service_bound=True,
        admission_adapter=_Allowing(), continuation_store=store,
        approval_decision_verifier=_Verifier(),
        pc_query_step_driver_factory=lambda *args, **kwargs: driver,
    )
    started = asyncio.run(service.orchestrate_payload(payload))
    assert started.status_code == 200, started.body
    continuation_ref = started.body["orchestration"]["continuation_ref"]
    request = dict(payload)
    request["continuation_ref"] = continuation_ref
    request["decision"] = _decision()
    response = asyncio.run(service.resume_payload(request))
    assert response.status_code == 200, response.body
    orchestration = response.body["orchestration"]
    for key, value in expected.items():
        assert orchestration[key] == value
    if reason is None:
        assert "pc_failure_reason" not in orchestration
