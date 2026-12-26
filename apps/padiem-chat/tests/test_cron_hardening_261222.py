"""Pre-enable hardening of the COM2 tick: interrupted runs and the time budget.

Every case runs against a real temp SQLite database with the application
migrations applied and the real stores/compose; the identity authority and the
P01 adapter are the existing test doubles. No network call is made.

Pinned here:

* a scheduled run a dead tick left RUNNING is ended as FAILED with the
  plain-language interrupted message (never success, never re-run) only when
  the tick proves it holds the runner's exclusive lock, and only for a row the
  scheduler created (occurrence-derived ``sched_run_`` id, not in the future);
* without the lock proof, and for rows with another id shape, nothing is
  touched;
* the interrupted failure reaches the run history the screen reads;
* when the remaining process budget (the unit's own start timeout minus the
  elapsed time) is less than what one rule needs (the existing local engine
  call timeout), a due rule is not started: it stays PENDING, the count is
  recorded, and the next tick runs it exactly once;
* a five-minute interval rule runs exactly once per five minutes across a
  series of observed minutes, and minutes left over by an exhausted budget are
  counted instead of started.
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
from _support.claw_automation import (
    NOW,
    RULE_ID,
    WORKSPACE,
    OutcomeAdapter,
    make_rule,
    approved_member,

)

INTERRUPTED_MESSAGE = "실행 중에 멈춰 결과를 확인하지 못했습니다"



class _FakeIdentity:
    """Minimal canonical identity authority double (no network)."""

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
            session_id="authsession:b54:harden",
            product_id=product_id,
            subject=CanonicalSubjectRef(subject_type=SubjectType.USER, subject_id=SUBJECT),
            issued_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
            expires_at=datetime(2035, 1, 1, tzinfo=timezone.utc),
            state=AuthSessionState.ACTIVE,
            revision=1,
            tenant_id=WORKSPACE,
        )



@pytest.fixture(autouse=True)
def _fresh_process_state(monkeypatch: pytest.MonkeyPatch):
    """Each case is a fresh tick process: no startup read, no cleanup yet."""

    from app import tier_order_runtime as order_runtime

    monkeypatch.setattr(lsa, "_ABANDONED_RUNS_CHECKED", False)
    monkeypatch.setattr(lsa, "_STARTUP_TIER_ORDER_READY", False)
    monkeypatch.setattr(lsa, "_tier_order_source", lambda env: None)
    order_runtime.reset()
    yield
    order_runtime.reset()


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


def _history_rows(tmp_path: Path) -> list[sqlite3.Row]:
    connection = _connect(tmp_path)
    try:
        return list(connection.execute(
            "SELECT channel, status, result_summary FROM claw_run_history"
        ).fetchall())
    finally:
        connection.close()


def _env(tmp_path: Path, **overrides) -> dict[str, str]:
    base = {"PADIEM_CHAT_LOCAL_DATA_DIR": str(tmp_path)}
    base.update(overrides)
    return base


def _interval_rule(expression: str = "5m"):
    rule = make_rule(rule_id=RULE_ID)
    return replace(
        rule,
        schedule=ClawScheduleExpression(ClawScheduleKind.INTERVAL, expression, "UTC"),
    )


async def _insert_running(tmp_path: Path, *, minute: datetime, run_id: str | None = None) -> str:
    """Write one RUNNING row the way the scheduler's claim leaves it."""

    identity = run_id or _derived_occurrence_id("sched_run", WORKSPACE, RULE_ID, minute)
    run = ClawScheduledRun(
        run_id=identity,
        workspace_id=WORKSPACE,
        rule_id=RULE_ID,
        status=ClawScheduledRunStatus.RUNNING,
        scheduled_time=minute,
        started_at=minute,
    )

    async def _record(store):
        await store.record_run(run)

    await _store_call(tmp_path, _record)
    return identity


# --------------------------------------------------------- interrupted RUNNING
@pytest.mark.asyncio
async def test_a_run_left_running_by_a_dead_tick_is_ended_as_failed_and_shown(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    await _seed(tmp_path, _interval_rule())
    run_id = await _insert_running(tmp_path, minute=NOW)
    adapter = OutcomeAdapter()
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    # The next tick: the runner proves it holds the exclusive lock.
    outcome = await lsa.run_scheduled_automation_tick(
        _env(tmp_path, CHAT_CRON_LOCK_HELD="1"),
        now=NOW + timedelta(minutes=1),
        adapter=adapter,
        identity_authority=_FakeIdentity(),
    )

    assert adapter.calls == []  # never dispatched again
    runs = await _store_call(tmp_path, lambda store: store.list_runs(WORKSPACE))
    assert [(run.run_id, run.status) for run in runs] == [
        (run_id, ClawScheduledRunStatus.FAILED),
    ]
    assert runs[0].error_message == INTERRUPTED_MESSAGE
    assert runs[0].completed_at == NOW + timedelta(minutes=1)
    history = _history_rows(tmp_path)
    assert len(history) == 1
    assert history[0]["status"].lower() == "failed"
    assert history[0]["result_summary"] == INTERRUPTED_MESSAGE
    assert "interrupted_finalized=1" in caplog.text


@pytest.mark.asyncio
async def test_without_the_lock_proof_a_running_row_is_never_touched(tmp_path: Path) -> None:
    await _seed(tmp_path, _interval_rule())
    run_id = await _insert_running(tmp_path, minute=NOW)
    adapter = OutcomeAdapter()

    await lsa.run_scheduled_automation_tick(
        _env(tmp_path),  # no CHAT_CRON_LOCK_HELD
        now=NOW + timedelta(minutes=1),
        adapter=adapter,
        identity_authority=_FakeIdentity(),
    )

    runs = await _store_call(tmp_path, lambda store: store.list_runs(WORKSPACE))
    assert [(run.run_id, run.status) for run in runs] == [
        (run_id, ClawScheduledRunStatus.RUNNING),
    ]
    assert runs[0].error_message is None
    assert _history_rows(tmp_path) == []


@pytest.mark.asyncio
async def test_a_running_row_the_scheduler_did_not_create_is_left_alone(tmp_path: Path) -> None:
    await _seed(tmp_path, _interval_rule())
    # Same shape and status, but not the occurrence-derived scheduler identity.
    await _insert_running(tmp_path, minute=NOW, run_id="run_now_manual_0001")
    adapter = OutcomeAdapter()

    await lsa.run_scheduled_automation_tick(
        _env(tmp_path, CHAT_CRON_LOCK_HELD="1"),
        now=NOW + timedelta(minutes=1),
        adapter=adapter,
        identity_authority=_FakeIdentity(),
    )

    runs = await _store_call(tmp_path, lambda store: store.list_runs(WORKSPACE))
    assert [(run.run_id, run.status) for run in runs] == [
        ("run_now_manual_0001", ClawScheduledRunStatus.RUNNING),
    ]
    assert _history_rows(tmp_path) == []


@pytest.mark.asyncio
async def test_a_running_row_for_a_future_minute_is_not_ended(tmp_path: Path) -> None:
    await _seed(tmp_path, _interval_rule())
    future = NOW + timedelta(minutes=30)
    await _insert_running(tmp_path, minute=future)
    adapter = OutcomeAdapter()

    await lsa.run_scheduled_automation_tick(
        _env(tmp_path, CHAT_CRON_LOCK_HELD="1"),
        now=NOW + timedelta(minutes=1),
        adapter=adapter,
        identity_authority=_FakeIdentity(),
    )

    runs = await _store_call(tmp_path, lambda store: store.list_runs(WORKSPACE))
    assert [run.status for run in runs] == [ClawScheduledRunStatus.RUNNING]


# ---------------------------------------------------------------- time budget
@pytest.mark.asyncio
async def test_near_the_limit_a_due_rule_is_not_started_and_the_count_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    await _seed(tmp_path, _interval_rule())
    adapter = OutcomeAdapter()
    started = NOW
    # 45 s into a 60 s unit timeout: only 15 s left, less than one engine call.
    monkeypatch.setattr(lsa, "_utc_now", lambda: started + timedelta(seconds=45))
    env = _env(
        tmp_path,
        CHAT_CRON_STARTED_AT="2026-09-23T09:00:00Z",
        CRON_START_TIMEOUT="60",
    )
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    outcome = await lsa.run_scheduled_automation_tick(
        env, now=NOW, adapter=adapter, identity_authority=_FakeIdentity(),
    )

    assert adapter.calls == []  # nothing was started
    assert outcome.state == "ran"
    assert (outcome.executed, outcome.failed, outcome.deferred) == (0, 0, 1)
    assert outcome.status_line() == "CHAT_LOCAL_CRON=RAN 실행 0·건너뜀 0·실패 0·보류 1"
    assert "budget_deferred=1" in caplog.text
    runs = await _store_call(tmp_path, lambda store: store.list_runs(WORKSPACE))
    assert [run.status for run in runs] == [ClawScheduledRunStatus.PENDING]

    # The next minute where the rule is due (the 5-minute grid) has time in hand.
    # The deferred minute 0 is now older than this minute's occurrence of the same
    # rule, so it is ended as missed instead of replayed; only this minute runs.
    monkeypatch.setattr(lsa, "_utc_now", lambda: started + timedelta(seconds=5))
    second = await lsa.run_scheduled_automation_tick(
        env, now=NOW + timedelta(minutes=5), adapter=adapter,
        identity_authority=_FakeIdentity(),
    )
    assert (second.executed, second.skipped, second.failed, second.deferred) == (1, 1, 0, 0)
    assert len(adapter.calls) == 1
    runs = await _store_call(tmp_path, lambda store: store.list_runs(WORKSPACE))
    runs = sorted(runs, key=lambda run: run.scheduled_time)
    assert [(run.scheduled_time, run.status) for run in runs] == [
        (NOW, ClawScheduledRunStatus.FAILED),
        (NOW + timedelta(minutes=5), ClawScheduledRunStatus.COMPLETED),
    ]
    assert runs[0].error_message == "제때 실행하지 못해 건너뛰었습니다"


@pytest.mark.asyncio
async def test_enough_budget_left_starts_the_rule_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(tmp_path, _interval_rule())
    adapter = OutcomeAdapter()
    started = NOW
    monkeypatch.setattr(lsa, "_utc_now", lambda: started + timedelta(seconds=30))
    env = _env(
        tmp_path,
        CHAT_CRON_STARTED_AT="2026-09-23T09:00:00Z",
        CRON_START_TIMEOUT="60",
    )

    outcome = await lsa.run_scheduled_automation_tick(
        env, now=NOW, adapter=adapter, identity_authority=_FakeIdentity(),
    )

    assert (outcome.executed, outcome.failed, outcome.deferred) == (1, 0, 0)
    assert "보류" not in outcome.status_line()
    assert len(adapter.calls) == 1


@pytest.mark.asyncio
async def test_without_the_units_time_values_nothing_is_deferred(tmp_path: Path) -> None:
    """A direct call carries no unit start timeout: the old behaviour stands."""

    await _seed(tmp_path, _interval_rule())
    adapter = OutcomeAdapter()
    outcome = await lsa.run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=_FakeIdentity(),
    )
    assert (outcome.executed, outcome.deferred) == (1, 0)
    assert len(adapter.calls) == 1


# ------------------------------------------------------------------- schedule
@pytest.mark.asyncio
async def test_a_five_minute_rule_runs_exactly_once_per_five_minutes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(tmp_path, _interval_rule("5m"))
    adapter = OutcomeAdapter()
    minutes = [NOW + timedelta(minutes=offset) for offset in range(10)]
    results = []
    for minute in minutes:
        results.append(
            await lsa.run_scheduled_automation_tick(
                _env(tmp_path), now=minute, adapter=adapter,
                identity_authority=_FakeIdentity(),
            )
        )
    ran = [offset for offset, outcome in enumerate(results) if outcome.executed]
    assert ran == [0, 5]
    assert len(adapter.calls) == 2
    runs = await _store_call(tmp_path, lambda store: store.list_runs(WORKSPACE))
    assert [run.scheduled_time for run in runs] == [minutes[0], minutes[5]]
    assert all(run.status is ClawScheduledRunStatus.COMPLETED for run in runs)


@pytest.mark.asyncio
async def test_a_series_stops_starting_minutes_when_the_budget_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(tmp_path, _interval_rule("5m"))
    adapter = OutcomeAdapter()
    started = NOW
    # The first rule run is slow: by the time the minute series continues, the
    # unit timeout has almost elapsed.
    state = {"calls": 0}
    real_tick = lsa.run_scheduled_automation_tick

    monkeypatch.setattr(lsa, "_utc_now", lambda: started)

    async def slow_tick(env, *, now, **kwargs):
        state["calls"] += 1
        result = await real_tick(env, now=now, **kwargs)
        if state["calls"] == 1:
            # The first rule run was slow: 50 of the 60 unit seconds are gone.
            monkeypatch.setattr(lsa, "_utc_now", lambda: started + timedelta(seconds=50))
        return result

    monkeypatch.setattr(lsa, "run_scheduled_automation_tick", slow_tick)
    env = _env(
        tmp_path,
        CHAT_CRON_STARTED_AT="2026-09-23T09:00:00Z",
        CRON_START_TIMEOUT="60",
    )

    outcome = await lsa.run_scheduled_automation_tick_series(
        env,
        started_at=started,
        clock=lambda: started + timedelta(minutes=3),
        adapter=adapter,
        identity_authority=_FakeIdentity(),
    )

    # The first minute ran; the minutes queued behind it were not started and
    # are counted in the record.
    assert state["calls"] == 1  # minute 0 ran; the queued minutes were not started
    assert outcome.deferred == 3
    assert "보류 3" in outcome.status_line()
