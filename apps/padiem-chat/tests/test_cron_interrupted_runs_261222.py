"""Interrupted-run hardening of the COM2 tick: robustness, bounded reads, order.

Pinned here (real temp SQLite, real stores/compose, test doubles only):

* a RUNNING scheduled row whose rule was deleted — or is a legacy rule with no
  execution intent — is still ended as FAILED with the interrupted message, and
  the rows behind it are processed in the same pass; one failing row is
  counted and logged without blocking the rest;
* the RUNNING scan is the store's bounded, index-served read (RUNNING rows
  only, a fixed number per workspace) and it runs once per process, not on
  every minute the same process observes;
* the model server's stored grade order is read once at process start through
  the same reader the Chat server uses; with a stored order the grade's first
  stored model is the execution model, without one (or when the read fails)
  the behaviour is unchanged;
* a five-minute rule observed over ten minutes runs exactly once per due
  minute, also when the same minute is observed twice.
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kagent.claw_automation import (
    ClawScheduleExpression,
    ClawScheduleKind,
    ClawScheduledRun,
    ClawScheduledRunStatus,
    _derived_occurrence_id,
)

from app import local_scheduled_automation as lsa
from app.claw_automation_store import D1ClawAutomationStore
from app.d1_sqlite import SqliteD1
from app.local_cpython import apply_migrations
from kagent.contracts import ContractError
from _support.claw_automation import (
    NOW,
    RULE_ID,
    WORKSPACE,
    OutcomeAdapter,
    make_rule,
    approved_member,

)

SECOND_RULE_ID = "rule_s2f5b_2"
INTERRUPTED_MESSAGE = "실행 중에 멈춰 결과를 확인하지 못했습니다"
ORDER_FIRST = "grade-model-first"
ORDER_SECOND = "grade-model-second"


@pytest.fixture(autouse=True)
def _fresh_process_state(monkeypatch: pytest.MonkeyPatch):
    from app import tier_order_runtime as order_runtime

    monkeypatch.setattr(lsa, "_ABANDONED_RUNS_CHECKED", False)
    monkeypatch.setattr(lsa, "_STARTUP_TIER_ORDER_READY", False)
    monkeypatch.setattr(lsa, "_tier_order_source", lambda env: None)
    order_runtime.reset()
    yield
    order_runtime.reset()


class _FakeIdentity:
    async def resolve_active_tenant_membership(
        self, *, tenant_id: str, canonical_subject_id: str, now=None, **kwargs
    ):
        from padiem_control_plane.tenants import (
            TenantMembership,
            TenantMembershipRole,
            TenantMembershipState,
        )

        return TenantMembership(
            tenant_id=tenant_id,
            canonical_subject_id=canonical_subject_id,
            state=TenantMembershipState.ACTIVE,
            role=TenantMembershipRole.OWNER,
            created_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
        )

    async def resolve_product_user_for_subject(self, *, product_id: str, canonical_subject_id: str):
        from _support.claw_automation import OWNER_USER

        assert product_id == "b62"
        return OWNER_USER

    async def resolve_current_auth_session(
        self, *, product_id: str, product_user_id: str, now=None, **kwargs
    ):
        from padiem_control_plane.auth_sessions import AuthSessionState, AuthSessionSnapshot
        from padiem_control_plane.contracts import CanonicalSubjectRef, SubjectType
        from _support.claw_automation import SUBJECT

        return AuthSessionSnapshot(
            session_id="authsession:b54:interrupted",
            product_id=product_id,
            subject=CanonicalSubjectRef(subject_type=SubjectType.USER, subject_id=SUBJECT),
            issued_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
            expires_at=datetime(2035, 1, 1, tzinfo=timezone.utc),
            state=AuthSessionState.ACTIVE,
            revision=1,
            tenant_id=WORKSPACE,
        )


class _ModelRecordingAdapter(OutcomeAdapter):
    """OutcomeAdapter that also records the execution model it was given."""

    def __init__(self) -> None:
        super().__init__()
        self.models: list[str | None] = []

    async def execute(self, run, *, lease=None, product_tier=None,
                      central_route_model_id=None):
        self.models.append(central_route_model_id)
        return await super().execute(run, lease=lease, product_tier=product_tier)


class _FakeOrderSource:
    def __init__(self, payload=None, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error
        self.fetches = 0
        self.closed = 0

    async def fetch(self):
        self.fetches += 1
        if self.error is not None:
            raise self.error
        return self.payload

    async def aclose(self) -> None:
        self.closed += 1


def _connect(tmp_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(
        str(tmp_path / "chat.sqlite3"), isolation_level=None, check_same_thread=False,
    )
    connection.row_factory = sqlite3.Row
    apply_migrations(connection)
    return connection


async def _seed(tmp_path: Path, *rules) -> None:
    connection = _connect(tmp_path)
    try:
        # 예약 주인은 승인된 회원이다: 등급은 실행 직전에 이 행에서 정해진다.
        approved_member(connection)
        store = D1ClawAutomationStore(SqliteD1(connection))
        for rule in rules:
            await store.save_rule(rule)
    finally:
        connection.close()


async def _store_call(tmp_path: Path, action):
    connection = _connect(tmp_path)
    try:
        store = D1ClawAutomationStore(SqliteD1(connection))
        return await action(store)
    finally:
        connection.close()


async def _insert_running(tmp_path: Path, *, minute: datetime, rule_id: str = RULE_ID) -> str:
    identity = _derived_occurrence_id("sched_run", WORKSPACE, rule_id, minute)
    run = ClawScheduledRun(
        run_id=identity, workspace_id=WORKSPACE, rule_id=rule_id,
        status=ClawScheduledRunStatus.RUNNING, scheduled_time=minute, started_at=minute,
    )

    async def _record(store):
        await store.record_run(run)

    await _store_call(tmp_path, _record)
    return identity


def _env(tmp_path: Path, **overrides) -> dict[str, str]:
    base = {"PADIEM_CHAT_LOCAL_DATA_DIR": str(tmp_path)}
    base.update(overrides)
    return base


def _interval_rule(rule_id: str = RULE_ID, *, legacy: bool = False):
    rule = replace(
        make_rule(rule_id=rule_id),
        schedule=ClawScheduleExpression(ClawScheduleKind.INTERVAL, "5m", "UTC"),
    )
    if legacy:
        rule = replace(rule, execution_intent=None)
    return rule


# ------------------------------------------------- interrupted rows, robustness
@pytest.mark.asyncio
async def test_a_deleted_rule_row_and_the_row_behind_it_both_end(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    # RULE_ID's rule is gone (deleted); SECOND_RULE_ID is healthy.
    await _seed(tmp_path, _interval_rule(SECOND_RULE_ID))
    deleted_run = await _insert_running(tmp_path, minute=NOW, rule_id=RULE_ID)
    healthy_run = await _insert_running(tmp_path, minute=NOW, rule_id=SECOND_RULE_ID)
    adapter = OutcomeAdapter()
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    await lsa.run_scheduled_automation_tick(
        _env(tmp_path, CHAT_CRON_LOCK_HELD="1"),
        now=NOW + timedelta(minutes=1),
        adapter=adapter,
        identity_authority=_FakeIdentity(),
    )

    runs = await _store_call(tmp_path, lambda store: store.list_runs(WORKSPACE))
    statuses = {run.run_id: run.status for run in runs}
    assert statuses[deleted_run] is ClawScheduledRunStatus.FAILED
    assert statuses[healthy_run] is ClawScheduledRunStatus.FAILED
    assert all(run.error_message == INTERRUPTED_MESSAGE for run in runs)
    assert "interrupted_finalized=2" in caplog.text
    assert "interrupted_failed" not in caplog.text
    history = _history_rows(tmp_path)
    assert [row["result_summary"] for row in history] == [INTERRUPTED_MESSAGE]


def _history_rows(tmp_path: Path):
    connection = _connect(tmp_path)
    try:
        return list(connection.execute(
            "SELECT result_summary FROM claw_run_history"
        ).fetchall())
    finally:
        connection.close()


@pytest.mark.asyncio
async def test_a_legacy_rule_row_without_a_plan_still_ends(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    await _seed(tmp_path, _interval_rule(legacy=True))
    legacy_run = await _insert_running(tmp_path, minute=NOW)
    adapter = OutcomeAdapter()
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    await lsa.run_scheduled_automation_tick(
        _env(tmp_path, CHAT_CRON_LOCK_HELD="1"),
        now=NOW + timedelta(minutes=1),
        adapter=adapter,
        identity_authority=_FakeIdentity(),
    )

    runs = await _store_call(tmp_path, lambda store: store.list_runs(WORKSPACE))
    assert [(run.run_id, run.status) for run in runs] == [
        (legacy_run, ClawScheduledRunStatus.FAILED),
    ]
    assert runs[0].error_message == INTERRUPTED_MESSAGE
    assert "interrupted_finalized=1" in caplog.text


@pytest.mark.asyncio
async def test_one_failing_row_is_counted_and_the_next_row_still_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    await _seed(tmp_path, _interval_rule(RULE_ID), _interval_rule(SECOND_RULE_ID))
    first = await _insert_running(tmp_path, minute=NOW, rule_id=RULE_ID)
    second = await _insert_running(tmp_path, minute=NOW, rule_id=SECOND_RULE_ID)
    real_finalize = lsa.finalize_interrupted_scheduled_run
    seen: list[str] = []

    async def flaky_finalize(*, store, rule, scheduled_run, completed_at):
        seen.append(scheduled_run.run_id)
        if scheduled_run.run_id == first:
            raise RuntimeError("store refused this row")
        return await real_finalize(
            store=store, rule=rule, scheduled_run=scheduled_run, completed_at=completed_at,
        )

    monkeypatch.setattr(lsa, "finalize_interrupted_scheduled_run", flaky_finalize)
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    await lsa.run_scheduled_automation_tick(
        _env(tmp_path, CHAT_CRON_LOCK_HELD="1"),
        now=NOW + timedelta(minutes=1),
        adapter=OutcomeAdapter(),
        identity_authority=_FakeIdentity(),
    )

    runs = await _store_call(tmp_path, lambda store: store.list_runs(WORKSPACE))
    statuses = {run.run_id: run.status for run in runs}
    assert statuses[first] is ClawScheduledRunStatus.RUNNING  # untouched, kept for next time
    assert statuses[second] is ClawScheduledRunStatus.FAILED
    assert "interrupted_finalized=1" in caplog.text
    assert "interrupted_failed=1" in caplog.text


# ------------------------------------------------------ bounded RUNNING read
@pytest.mark.asyncio
async def test_list_running_runs_reads_only_running_rows_bounded(tmp_path: Path) -> None:
    await _seed(tmp_path, _interval_rule())
    minute = NOW
    for _ in range(3):
        await _insert_running(tmp_path, minute=minute)
        minute += timedelta(minutes=5)
    # One finished row that must never come back from the RUNNING read.
    connection = _connect(tmp_path)
    try:
        connection.execute(
            "INSERT INTO claw_runs(run_id, workspace_id, rule_id, status, scheduled_time, "
            "started_at, completed_at) VALUES (?,?,?,?,?,?,?)",
            ("sched_run_done_fixture", WORKSPACE, RULE_ID, "completed",
             NOW.isoformat(), NOW.isoformat(), NOW.isoformat()),
        )
    finally:
        connection.close()

    async def _call(store):
        return await store.list_running_runs(WORKSPACE, limit=2)

    rows = await _store_call(tmp_path, _call)
    assert len(rows) == 2
    assert all(row.status is ClawScheduledRunStatus.RUNNING for row in rows)
    assert [row.scheduled_time for row in rows] == [NOW, NOW + timedelta(minutes=5)]

    for bad in (0, -1, 201, True, "3"):
        async def _bad(store, value=bad):
            return await store.list_running_runs(WORKSPACE, limit=value)

        with pytest.raises(ContractError):
            await _store_call(tmp_path, _bad)

    # The query the read uses is served by the existing workspace+status index.
    connection = _connect(tmp_path)
    try:
        from app.claw_automation_store import _SELECT_RUNNING_RUNS_FOR_WORKSPACE

        plan = " | ".join(
            str(row[3]) for row in connection.execute(
                "EXPLAIN QUERY PLAN " + _SELECT_RUNNING_RUNS_FOR_WORKSPACE,
                (WORKSPACE, "running", 8),
            ).fetchall()
        )
        assert "idx_claw_runs_workspace_status" in plan, plan
    finally:
        connection.close()


@pytest.mark.asyncio
async def test_the_cleanup_runs_once_per_process(tmp_path: Path) -> None:
    await _seed(tmp_path, _interval_rule())
    adapter = OutcomeAdapter()
    env = _env(tmp_path, CHAT_CRON_LOCK_HELD="1")
    first = await _insert_running(tmp_path, minute=NOW)
    await lsa.run_scheduled_automation_tick(
        env, now=NOW + timedelta(minutes=1), adapter=adapter,
        identity_authority=_FakeIdentity(),
    )
    # A row left by a later process appears while this process observes on.
    second = await _insert_running(tmp_path, minute=NOW + timedelta(minutes=5))
    await lsa.run_scheduled_automation_tick(
        env, now=NOW + timedelta(minutes=6), adapter=adapter,
        identity_authority=_FakeIdentity(),
    )
    runs = await _store_call(tmp_path, lambda store: store.list_runs(WORKSPACE))
    statuses = {run.run_id: run.status for run in runs}
    assert statuses[first] is ClawScheduledRunStatus.FAILED
    # Same process does not repeat the startup cleanup on the next minute.
    assert statuses[second] is ClawScheduledRunStatus.RUNNING

    # A fresh process (flag reset) ends it.
    lsa._ABANDONED_RUNS_CHECKED = False
    await lsa.run_scheduled_automation_tick(
        env, now=NOW + timedelta(minutes=11), adapter=adapter,
        identity_authority=_FakeIdentity(),
    )
    runs = await _store_call(tmp_path, lambda store: store.list_runs(WORKSPACE))
    assert {run.run_id: run.status for run in runs}[second] is ClawScheduledRunStatus.FAILED


# ------------------------------------------------------ stored grade order
@pytest.mark.asyncio
async def test_the_stored_grade_order_primary_becomes_the_execution_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(tmp_path, _interval_rule())
    source = _FakeOrderSource(payload={
        "effective": {
            "plus": {"order": [ORDER_FIRST, ORDER_SECOND], "image_order": []},
        },
    })
    monkeypatch.setattr(lsa, "_tier_order_source", lambda env: source)
    adapter = _ModelRecordingAdapter()

    outcome = await lsa.run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=_FakeIdentity(),
    )

    assert outcome.executed == 1
    assert adapter.models == [ORDER_FIRST]
    assert source.fetches == 1
    assert source.closed == 1

    # A second minute in the same process does not read the order again.
    second = await lsa.run_scheduled_automation_tick(
        _env(tmp_path), now=NOW + timedelta(minutes=5), adapter=adapter,
        identity_authority=_FakeIdentity(),
    )
    assert second.executed == 1
    assert adapter.models == [ORDER_FIRST, ORDER_FIRST]
    assert source.fetches == 1


@pytest.mark.asyncio
async def test_without_a_stored_order_the_execution_model_is_unchanged(
    tmp_path: Path,
) -> None:
    await _seed(tmp_path, _interval_rule())
    adapter = _ModelRecordingAdapter()
    outcome = await lsa.run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=_FakeIdentity(),
    )
    assert outcome.executed == 1
    assert adapter.models == [None]


@pytest.mark.asyncio
async def test_a_failed_order_read_keeps_the_behaviour_without_an_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.b14_tier_order_source import TierOrderUnavailable

    await _seed(tmp_path, _interval_rule())
    source = _FakeOrderSource(error=TierOrderUnavailable("b14_tier_order_unreachable"))
    monkeypatch.setattr(lsa, "_tier_order_source", lambda env: source)
    adapter = _ModelRecordingAdapter()
    outcome = await lsa.run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=_FakeIdentity(),
    )
    assert outcome.executed == 1
    assert adapter.models == [None]
    assert source.closed == 1


# ------------------------------------------------------------ schedule timing
@pytest.mark.asyncio
async def test_a_five_minute_rule_runs_once_per_due_minute_even_observed_twice(
    tmp_path: Path,
) -> None:
    await _seed(tmp_path, _interval_rule())
    adapter = OutcomeAdapter()
    # Minute 0 is observed twice (a late tick and a retry), then 1, 5, 5 again.
    offsets = [0, 0, 1, 2, 3, 4, 5, 5, 6]
    results = []
    for offset in offsets:
        results.append(
            await lsa.run_scheduled_automation_tick(
                _env(tmp_path), now=NOW + timedelta(minutes=offset),
                adapter=adapter, identity_authority=_FakeIdentity(),
            )
        )
    executed_at = [offset for offset, outcome in zip(offsets, results) if outcome.executed]
    assert executed_at == [0, 5]
    assert len(adapter.calls) == 2
    runs = await _store_call(tmp_path, lambda store: store.list_runs(WORKSPACE))
    assert [run.scheduled_time for run in runs] == [NOW, NOW + timedelta(minutes=5)]
    assert all(run.status is ClawScheduledRunStatus.COMPLETED for run in runs)
