"""#10034 batch 33 — Engine continuation: cancel claim release and lease close.

Three places in ``agent_skill_continuation_service`` used to lose a fact:

* a cancellation that failed after ``claim_cancel`` left the continuation in
  ``cancelling`` for good, so every later cancellation was refused;
* a run lease that could not be closed as ``failed`` was tried once and the
  original error was raised without any retry;
* an idempotency ``abort``/``release`` failure was swallowed (only the log
  remained) — the key stays reserved until its row expires.

Every test here keeps the existing answer shape and status code and asserts the
changed behaviour on the failure path next to the unchanged success path.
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
from padiem_ai_core.orchestration import OrchestrationError

from app import agent_skill_continuation_service as mod
from app.idempotency_binding import CloudflareD1IdempotencyAdapter
from app.orchestration_continuation import InMemoryContinuationStore

APP_ID = "p01"
TRACE_ID = "tr_cancel_release_1"
RUN_ID = "run_cancel_release_1"
TOOL_ID = "tool.read"
RUNTIME_ID = "runtime.agent.v1"


def _pause() -> ApprovalPause:
    now = datetime.now(timezone.utc)
    return ApprovalPause(
        pause_id="pause_cancel_release",
        run_id=RUN_ID,
        agent_runtime_id=RUNTIME_ID,
        tool_id=TOOL_ID,
        invocation_sha256="a" * 64,
        requirement=ApprovalRequirement.USER_CONFIRMATION,
        step_index=1,
        created_at=now,
        expires_at=now + timedelta(minutes=10),
        trace_id=TRACE_ID,
        plan_id=None,
        approval_scope=(),
    )


def _coordinator(store: Any, **kwargs: Any) -> mod.AgentSkillContinuationCoordinator:
    return mod.AgentSkillContinuationCoordinator(
        runtime_factory=lambda app_id: object(),
        binding_resolver=lambda app_id: None,  # type: ignore[arg-type,return-value]
        approval_decision_verifier=None,
        continuation_store=store,
        **kwargs,
    )


class _CancelRunner:
    """Stands in for ``OrchestrationRunner``: cancel raises on chosen calls."""

    calls: list[str] = []
    failures: list[BaseException] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def cancel_pause(self, pause: Any, **kwargs: Any) -> tuple[Any, ...]:
        type(self).calls.append(pause.pause_id)
        if type(self).failures:
            raise type(self).failures.pop(0)
        return ()


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> type[_CancelRunner]:
    _CancelRunner.calls = []
    _CancelRunner.failures = []
    monkeypatch.setattr(mod, "OrchestrationRunner", _CancelRunner)
    return _CancelRunner


def _cancel(coordinator: Any, ref: str) -> Any:
    return asyncio.run(
        coordinator.cancel_payload(
            {"app_id": APP_ID, "continuation_ref": ref, "reason": "user_cancelled"}
        )
    )


def _issued(store: InMemoryContinuationStore) -> str:
    return store.issue(app_id=APP_ID, pause=_pause(), plan_id=None)


def _state(store: InMemoryContinuationStore, ref: str) -> str:
    """The reference store refuses to resolve a finished record; peek instead."""
    return store._records[ref].state


# --- :615 a failed cancellation gives the cancel claim back ----------------


def test_unexpected_cancel_failure_releases_the_claim_for_the_retry(runner: Any) -> None:
    store = InMemoryContinuationStore()
    ref = _issued(store)
    coordinator = _coordinator(store)
    runner.failures = [RuntimeError("synthetic cancel failure")]

    first = _cancel(coordinator, ref)

    assert first.status_code == 500
    assert first.body["error"]["code"] == "engine_internal_error"
    # The answer is unchanged, and the claim is back: not stuck in "cancelling".
    assert store.resolve(app_id=APP_ID, continuation_ref=ref).state == "active"

    second = _cancel(coordinator, ref)

    assert second.status_code == 200
    assert second.body["status"] == "cancelled"
    assert _state(store, ref) == "cancelled"
    assert runner.calls == ["pause_cancel_release", "pause_cancel_release"]


def test_orchestration_error_also_releases_the_cancel_claim(runner: Any) -> None:
    store = InMemoryContinuationStore()
    ref = _issued(store)
    coordinator = _coordinator(store)
    runner.failures = [OrchestrationError("continuation_expired", "Continuation has expired.")]

    response = _cancel(coordinator, ref)

    assert response.status_code == 409
    assert response.body["error"]["code"] == "continuation_expired"
    assert store.resolve(app_id=APP_ID, continuation_ref=ref).state == "active"


def test_agent_lease_failure_also_releases_the_cancel_claim(runner: Any) -> None:
    """The 503 path keeps its answer and no longer swallows a failed release."""

    store = InMemoryContinuationStore()
    ref = _issued(store)
    released: list[str] = []
    original_release = store.release_cancel

    def counting_release(**kwargs: Any) -> Any:
        released.append(kwargs["claim_token"])
        return original_release(**kwargs)

    store.release_cancel = counting_release  # type: ignore[method-assign]

    class Ledger:
        async def cancel_awaiting_approval(self, **kwargs: Any) -> bool:
            return False

    response = _cancel(_coordinator(store, agent_run_ledger=Ledger()), ref)

    assert response.status_code == 503
    assert response.body["error"]["code"] == "agent_run_lease_unavailable"
    assert len(released) == 1
    assert store.resolve(app_id=APP_ID, continuation_ref=ref).state == "active"


def test_committed_cancel_does_not_release_the_claim(runner: Any) -> None:
    store = InMemoryContinuationStore()
    ref = _issued(store)
    released: list[str] = []
    original_release = store.release_cancel

    def counting_release(**kwargs: Any) -> Any:
        released.append(kwargs["claim_token"])
        return original_release(**kwargs)

    store.release_cancel = counting_release  # type: ignore[method-assign]

    response = _cancel(_coordinator(store), ref)

    assert response.status_code == 200
    assert released == []
    assert _state(store, ref) == "cancelled"


def test_release_failure_after_a_failed_cancel_is_recorded(
    runner: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """The 500 stays a 500; a release that fails too leaves its own record."""

    store = InMemoryContinuationStore()
    ref = _issued(store)

    def broken_release(**kwargs: Any) -> Any:
        raise RuntimeError("synthetic release failure")

    store.release_cancel = broken_release  # type: ignore[method-assign]
    runner.failures = [RuntimeError("synthetic cancel failure")]

    with caplog.at_level(logging.WARNING, logger="app.agent_skill_continuation_service"):
        response = _cancel(_coordinator(store), ref)

    assert response.status_code == 500
    stages = [
        json.loads(record.getMessage())["stage"]
        for record in caplog.records
        if record.name == "app.agent_skill_continuation_service"
    ]
    assert stages == ["cancel_payload", "cancel_claim_release"]


# --- :279 a failed lease is closed once more, then recorded ----------------


class _Ledger:
    def __init__(self, results: list[Any]) -> None:
        self.results = list(results)
        self.finish_calls = 0

    def execution_guard(self, lease: Any) -> Any:
        return object()

    def checkpoint(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def heartbeat(self, lease: Any, **kwargs: Any) -> bool:
        return True

    async def finish(self, lease: Any, **kwargs: Any) -> Any:
        self.finish_calls += 1
        outcome = self.results.pop(0) if self.results else True
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class _BrokenRunner:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def resume(self, request: Any) -> Any:
        raise RuntimeError("synthetic resume failure")


def _resume_with_ledger(ledger: Any) -> None:
    fake = SimpleNamespace(
        _agent_run_ledger=ledger,
        _runtime_factory=lambda app_id: object(),
        _idempotency=None,
    )
    original = mod.OrchestrationRunner
    mod.OrchestrationRunner = _BrokenRunner  # type: ignore[assignment]
    try:
        asyncio.run(
            mod.AgentSkillContinuationCoordinator._resume_with_ledger(
                fake, SimpleNamespace(app_id=APP_ID), object()
            )
        )
    finally:
        mod.OrchestrationRunner = original  # type: ignore[assignment]


def test_failed_lease_close_is_retried_once_and_then_succeeds(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ledger = _Ledger([RuntimeError("synthetic finish failure"), True])

    with caplog.at_level(logging.WARNING, logger="app.agent_skill_continuation_service"):
        with pytest.raises(RuntimeError, match="synthetic resume failure"):
            _resume_with_ledger(ledger)

    assert ledger.finish_calls == 2
    assert caplog.records == []


def test_failed_lease_close_that_fails_twice_is_recorded_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ledger = _Ledger(
        [RuntimeError("synthetic finish failure"), RuntimeError("synthetic finish failure")]
    )

    with caplog.at_level(logging.WARNING, logger="app.agent_skill_continuation_service"):
        with pytest.raises(RuntimeError, match="synthetic resume failure"):
            _resume_with_ledger(ledger)

    assert ledger.finish_calls == 2
    entries = [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == "app.agent_skill_continuation_service"
    ]
    assert len(entries) == 1
    assert set(entries[0]) == {"event", "stage", "exception", "at"}
    assert entries[0]["event"] == "agent_skill_continuation_service"
    assert entries[0]["stage"] == "failed_lease_finish"
    assert entries[0]["exception"] == "RuntimeError"


def test_lost_lease_close_records_the_lost_lease(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``finish`` answering False is a close that did not happen either."""

    ledger = _Ledger([False, False])

    with caplog.at_level(logging.WARNING, logger="app.agent_skill_continuation_service"):
        with pytest.raises(RuntimeError, match="synthetic resume failure"):
            _resume_with_ledger(ledger)

    assert ledger.finish_calls == 2
    entries = [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == "app.agent_skill_continuation_service"
    ]
    assert [entry["stage"] for entry in entries] == ["failed_lease_finish"]
    assert entries[0]["exception"] == "AgentDurableLeaseError"


# --- :178 an idempotency abort failure is recorded, and expiry frees the key


def test_idempotency_abort_failure_is_recorded(caplog: pytest.LogCaptureFixture) -> None:
    class Adapter:
        def abort(self, **kwargs: Any) -> None:
            raise RuntimeError("synthetic abort failure")

    fake = SimpleNamespace(_idempotency=Adapter())
    with caplog.at_level(logging.WARNING, logger="app.agent_skill_continuation_service"):
        asyncio.run(
            mod.AgentSkillContinuationCoordinator._abort_idempotency(
                fake,
                app_id=APP_ID,
                context=SimpleNamespace(idempotency_key="key_1"),
                reason="continuation_issue_failed",
            )
        )

    entries = [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == "app.agent_skill_continuation_service"
    ]
    assert [entry["stage"] for entry in entries] == ["idempotency_abort"]
    assert entries[0]["exception"] == "RuntimeError"


class _Statement:
    def __init__(self, table: dict[tuple[str, str], dict[str, Any]], sql: str) -> None:
        self._table = table
        self._sql = sql
        self._params: tuple[Any, ...] = ()

    def bind(self, *params: Any) -> "_Statement":
        self._params = params
        return self

    async def first(self) -> dict[str, Any] | None:
        app_id, key = self._params
        row = self._table.get((app_id, key))
        return dict(row) if row is not None else None

    async def run(self) -> dict[str, Any]:
        if self._sql.startswith("DELETE FROM"):
            app_id, key, not_state, expires_at = self._params
            row = self._table.get((app_id, key))
            if row is not None and row["state"] != not_state and row["expires_at"] == expires_at:
                del self._table[(app_id, key)]
            return {"success": True}
        if self._sql.startswith("INSERT INTO"):
            app_id, key, fingerprint, state = self._params[:4]
            expires_at = self._params[-1]
            self._table[(app_id, key)] = {
                "app_id": app_id,
                "idempotency_key": key,
                "request_fingerprint": fingerprint,
                "state": state,
                "result_json": None,
                "expires_at": expires_at,
            }
            return {"success": True}
        raise AssertionError(f"unexpected sql: {self._sql}")


class _Binding:
    def __init__(self, table: dict[tuple[str, str], dict[str, Any]]) -> None:
        self._table = table

    def prepare(self, sql: str) -> _Statement:
        return _Statement(self._table, sql)


def test_a_reservation_left_by_a_failed_abort_is_freed_by_its_expiry() -> None:
    """The abort failure is not a wedge: the row expires and ``begin`` reuses the key."""

    expired = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    table = {
        (APP_ID, "key_1"): {
            "app_id": APP_ID,
            "idempotency_key": "key_1",
            "request_fingerprint": "fp_1",
            "state": "reserved",
            "result_json": None,
            "expires_at": expired,
        }
    }
    adapter = CloudflareD1IdempotencyAdapter(_Binding(table))

    outcome = asyncio.run(
        adapter.begin(app_id=APP_ID, idempotency_key="key_1", request_fingerprint="fp_1")
    )

    assert outcome is None
    # The stale reservation is gone and a fresh one holds the same key.
    assert table[(APP_ID, "key_1")]["state"] == "reserved"
    assert table[(APP_ID, "key_1")]["expires_at"] > expired
