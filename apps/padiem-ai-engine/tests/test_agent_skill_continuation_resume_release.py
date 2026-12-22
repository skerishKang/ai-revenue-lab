"""#10034 batch 34 D — resume_payload 의 릴리스 삼킴 3곳.

``resume_payload`` 는 클레임을 잡은 뒤 실패하면 continuation 클레임을 돌려주는데, 그
``release`` 가 실패해도 ``except ServiceContractError: pass`` 로 삼켰다. 그러면 레코드는
``claimed`` 에 남아 이후 재개가 409 ``continuation_claimed`` 로 영구히 막힌다.

이제 세 곳(승인 거절 lease 불가 503 / CancelledError / 일반 예외 500) 모두 릴리스를
**한 번 재시도**하고, 두 번 실패하면 ``resume_claim_release`` 로 기록한다. 응답은 그대로다.
성공 경로(200)는 릴리스를 하지 않고 아무것도 기록하지 않는다.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from padiem_ai_core.agent_approval import ApprovalPause, ApprovalRequirement
from padiem_ai_core.agent_durable_lease import AgentDurableLeaseError

from app import agent_skill_continuation_service as mod
from app.orchestration_continuation import InMemoryContinuationStore

APP_ID = "p01"
TRACE_ID = "tr_resume_release_1"
RUN_ID = "run_resume_release_1"
PLAN_ID = "agent.plan.1"
RUNTIME_ID = "runtime.agent.v1"
IDEMPOTENCY_KEY = "idem_resume_release_1"
LOGGER = "app.agent_skill_continuation_service"


def _pause() -> ApprovalPause:
    now = datetime.now(timezone.utc)
    return ApprovalPause(
        pause_id="pause_resume_release",
        run_id=RUN_ID,
        agent_runtime_id=RUNTIME_ID,
        tool_id="tool.read",
        invocation_sha256="a" * 64,
        requirement=ApprovalRequirement.USER_CONFIRMATION,
        step_index=1,
        created_at=now,
        expires_at=now + timedelta(minutes=10),
        trace_id=TRACE_ID,
        plan_id=None,
        approval_scope=(),
    )


def _issued(store: InMemoryContinuationStore) -> str:
    ref = store.issue(
        app_id=APP_ID,
        pause=_pause(),
        plan_id=PLAN_ID,
        idempotency_key=IDEMPOTENCY_KEY,
        request_fingerprint="fp_1",
    )
    return ref


def _wire() -> Any:
    return SimpleNamespace(
        selection=SimpleNamespace(
            plan=SimpleNamespace(agent_id=PLAN_ID),
            subject_id="sub_" + "b" * 32,
            authority=SimpleNamespace(
                definition="definition",
                compiled=SimpleNamespace(runtime_profile=SimpleNamespace(id=RUNTIME_ID)),
                authorization="tool_authorization",
            ),
        ),
        execution_request=SimpleNamespace(trace_id=TRACE_ID),
        context=SimpleNamespace(
            trace_id=TRACE_ID, idempotency_key=IDEMPOTENCY_KEY
        ),
        raw_tool_arguments={},
    )


def _coordinator(store: Any, **kwargs: Any) -> mod.AgentSkillContinuationCoordinator:
    return mod.AgentSkillContinuationCoordinator(
        runtime_factory=lambda app_id: object(),
        binding_resolver=lambda app_id: SimpleNamespace(
            tool_binding=SimpleNamespace(tool_runtime="tool_runtime")
        ),
        approval_decision_verifier=SimpleNamespace(verify=lambda *a, **k: None),
        continuation_store=store,
        **kwargs,
    )


@pytest.fixture(autouse=True)
def _stub_contract_plumbing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep everything BEFORE the claim real; stub only the payload plumbing."""

    monkeypatch.setattr(
        mod,
        "_parse_approval_decision_submission",
        lambda value: SimpleNamespace(pause_id="pause_resume_release"),
    )
    monkeypatch.setattr(mod, "build_trusted_agent_skill_request", lambda *a, **k: _wire())
    monkeypatch.setattr(mod, "parse_tool_arguments", lambda value: {})
    monkeypatch.setattr(
        mod.AgentSkillContinuationFingerprint,
        "decode",
        staticmethod(lambda value: SimpleNamespace()),
    )
    monkeypatch.setattr(mod, "assert_resume_identity", lambda **kwargs: None)
    monkeypatch.setattr(mod, "OrchestrationResumeRequest", lambda **kwargs: SimpleNamespace(**kwargs))


def _payload(ref: str) -> dict[str, Any]:
    return {"app_id": APP_ID, "continuation_ref": ref, "decision": {}}


def _entries(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == LOGGER
    ]


def _coordinator_with_verify(store: Any, **kwargs: Any) -> mod.AgentSkillContinuationCoordinator:
    coordinator = _coordinator(store, **kwargs)
    approved = SimpleNamespace(outcome=mod.ApprovalOutcome.APPROVED)

    async def verify(submission: Any, *, record: Any) -> Any:
        return approved

    coordinator._verify = verify  # type: ignore[method-assign]
    return coordinator


class _BrokenReleaseStore(InMemoryContinuationStore):
    """Releases fail a chosen number of times, then behave normally."""

    def __init__(self, failures: int) -> None:
        super().__init__()
        self.failures = failures
        self.release_calls = 0

    def release(self, **kwargs: Any) -> Any:
        self.release_calls += 1
        if self.failures > 0:
            self.failures -= 1
            raise RuntimeError("synthetic release failure")
        return super().release(**kwargs)


# --- 1. 승인-거절 lease 불가 503 경로 --------------------------------------


class _RefusingLedger:
    async def resume_approved_pause(self, **kwargs: Any) -> Any:
        raise AgentDurableLeaseError("synthetic lease refusal")


def test_a_failed_release_after_a_lease_refusal_is_retried_and_recorded(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = _BrokenReleaseStore(failures=99)
    coordinator = _coordinator_with_verify(store, agent_run_ledger=_RefusingLedger())
    ref = _issued(store)

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = asyncio.run(coordinator.resume_payload(_payload(ref)))

    assert response.status_code == 503
    assert response.body["error"]["code"] == "agent_run_lease_unavailable"
    # One retry, and the answer is unchanged.
    assert store.release_calls == 2
    entries = _entries(caplog)
    assert [entry["stage"] for entry in entries] == ["resume_claim_release"]
    assert set(entries[0]) == {"event", "stage", "exception", "at"}
    assert entries[0]["exception"] == "ServiceContractError"


def test_a_transient_release_failure_frees_the_claim_so_the_next_resume_can_claim(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = _BrokenReleaseStore(failures=1)
    coordinator = _coordinator_with_verify(store, agent_run_ledger=_RefusingLedger())
    ref = _issued(store)

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = asyncio.run(coordinator.resume_payload(_payload(ref)))

    assert response.status_code == 503
    assert store.release_calls == 2
    assert _entries(caplog) == []
    # The claim is back: a later resume resolves instead of 409 continuation_claimed.
    record = store.resolve(app_id=APP_ID, continuation_ref=ref)
    assert record.state == "active"
    assert record.claim_token is None


def test_a_clean_release_after_a_lease_refusal_logs_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = InMemoryContinuationStore()
    coordinator = _coordinator_with_verify(store, agent_run_ledger=_RefusingLedger())
    ref = _issued(store)

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = asyncio.run(coordinator.resume_payload(_payload(ref)))

    assert response.status_code == 503
    assert _entries(caplog) == []
    assert store.resolve(app_id=APP_ID, continuation_ref=ref).state == "active"


# --- 2. CancelledError 경로 ------------------------------------------------


class _CancellingCoordinator:
    async def _resume_with_ledger(self, request: Any, lease: Any) -> Any:
        raise asyncio.CancelledError()


def test_a_failed_release_on_cancellation_is_recorded(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = _BrokenReleaseStore(failures=99)
    coordinator = _coordinator_with_verify(store)
    ref = _issued(store)
    coordinator._resume_with_ledger = _CancellingCoordinator()._resume_with_ledger  # type: ignore[method-assign]

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(coordinator.resume_payload(_payload(ref)))

    assert store.release_calls == 2
    assert [entry["stage"] for entry in _entries(caplog)] == ["resume_claim_release"]


def test_cancellation_releases_the_claim_without_a_record(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = InMemoryContinuationStore()
    coordinator = _coordinator_with_verify(store)
    ref = _issued(store)
    coordinator._resume_with_ledger = _CancellingCoordinator()._resume_with_ledger  # type: ignore[method-assign]

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(coordinator.resume_payload(_payload(ref)))

    assert _entries(caplog) == []
    assert store.resolve(app_id=APP_ID, continuation_ref=ref).state == "active"


# --- 3. 일반 예외 500 경로 -------------------------------------------------


class _ExplodingCoordinator:
    async def _resume_with_ledger(self, request: Any, lease: Any) -> Any:
        raise RuntimeError("synthetic resume failure")


def test_a_failed_release_on_an_internal_error_is_recorded(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = _BrokenReleaseStore(failures=99)
    coordinator = _coordinator_with_verify(store)
    ref = _issued(store)
    coordinator._resume_with_ledger = _ExplodingCoordinator()._resume_with_ledger  # type: ignore[method-assign]

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = asyncio.run(coordinator.resume_payload(_payload(ref)))

    assert response.status_code == 500
    assert response.body["error"]["code"] == "engine_internal_error"
    assert store.release_calls == 2
    assert [entry["stage"] for entry in _entries(caplog)] == ["resume_claim_release"]


def test_an_internal_error_releases_the_claim_without_a_record(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = InMemoryContinuationStore()
    coordinator = _coordinator_with_verify(store)
    ref = _issued(store)
    coordinator._resume_with_ledger = _ExplodingCoordinator()._resume_with_ledger  # type: ignore[method-assign]

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = asyncio.run(coordinator.resume_payload(_payload(ref)))

    assert response.status_code == 500
    assert _entries(caplog) == []
    assert store.resolve(app_id=APP_ID, continuation_ref=ref).state == "active"


# --- 4. 성공 그대로: 커밋하고 릴리스하지 않는다 ---------------------------


class _CompletedCoordinator:
    async def _resume_with_ledger(self, request: Any, lease: Any) -> Any:
        return SimpleNamespace(approval_pause=None)


def test_a_successful_resume_commits_and_never_releases(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    store = _BrokenReleaseStore(failures=99)
    coordinator = _coordinator_with_verify(store)
    ref = _issued(store)
    coordinator._resume_with_ledger = _CompletedCoordinator()._resume_with_ledger  # type: ignore[method-assign]
    monkeypatch.setattr(mod, "project_agent_skill_result", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(mod, "project_agent_continuation_result", lambda *a, **k: {"ok": True})

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = asyncio.run(coordinator.resume_payload(_payload(ref)))

    assert response.status_code == 200
    assert response.body["ok"] is True
    assert store.release_calls == 0
    assert _entries(caplog) == []
