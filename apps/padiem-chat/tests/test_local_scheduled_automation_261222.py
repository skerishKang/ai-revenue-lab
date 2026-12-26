"""COM2 local scheduled execution through the existing compose (#261222).

Every test runs against a real temp SQLite database with the application
migrations applied, the real D1 automation store / history store / canonical
discovery / scheduled compose, and a deterministic fake identity authority and
fake P01 adapter. No network call is made.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import asyncio
from dataclasses import replace

from kagent.claw_automation import (
    ClawScheduleExpression,
    ClawScheduleKind,
    ClawScheduledRunStatus,
)
from kagent.contracts import ClawRunStatus
from kagent.p01_adapter import ClawOrchestrationOutcome
from padiem_control_plane.auth_sessions import AuthSessionState, AuthSessionSnapshot
from padiem_control_plane.contracts import CanonicalSubjectRef, SubjectType
from padiem_control_plane.tenants import (
    TenantMembership,
    TenantMembershipRole,
    TenantMembershipState,
)

from app.claw_automation_store import D1ClawAutomationStore
from app.control_plane_identity import IdentityBridgeError
from app.d1_sqlite import SqliteD1
from app.local_cpython import apply_migrations
from app.local_scheduled_automation import (
    LocalAutomationOutcome,
    run_scheduled_automation_tick,
)
from _support.claw_automation import (
    NOW,
    OWNER_USER,
    RULE_ID,
    SUBJECT,
    WORKSPACE,
    OutcomeAdapter,
    make_rule,
    approved_member,

)

SECOND_RULE_ID = "rule_s2f5b_2"


class _FakeIdentity:
    """Minimal canonical identity authority double with controllable failures."""

    def __init__(
        self,
        *,
        withdrawn: bool = False,
        fail_membership: bool = False,
        fail_product_link: bool = False,
    ) -> None:
        self.withdrawn = withdrawn
        self.fail_membership = fail_membership
        self.fail_product_link = fail_product_link
        self.membership_calls = 0
        self.product_link_calls = 0
        self.session_calls = 0

    async def resolve_active_tenant_membership(
        self, *, tenant_id: str, canonical_subject_id: str, now=None, **kwargs
    ):
        self.membership_calls += 1
        if self.fail_membership:
            raise IdentityBridgeError(
                503, "control_plane_identity_rpc_unavailable", "identity lookup failed"
            )
        state = (
            TenantMembershipState.INACTIVE if self.withdrawn
            else TenantMembershipState.ACTIVE
        )
        return TenantMembership(
            tenant_id=tenant_id,
            canonical_subject_id=canonical_subject_id,
            state=state,
            role=TenantMembershipRole.OWNER,
            created_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
        )

    async def resolve_product_user_for_subject(self, *, product_id: str, canonical_subject_id: str):
        self.product_link_calls += 1
        if self.fail_product_link:
            raise IdentityBridgeError(
                503, "control_plane_identity_rpc_unavailable", "identity lookup failed"
            )
        assert product_id == "b62"
        return OWNER_USER

    async def resolve_current_auth_session(
        self, *, product_id: str, product_user_id: str, now=None, **kwargs
    ):
        self.session_calls += 1
        assert product_user_id == OWNER_USER
        return AuthSessionSnapshot(
            session_id="authsession:b54:261222",
            product_id=product_id,
            subject=CanonicalSubjectRef(
                subject_type=SubjectType.USER, subject_id=SUBJECT,
            ),
            issued_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
            expires_at=datetime(2035, 1, 1, tzinfo=timezone.utc),
            state=AuthSessionState.ACTIVE,
            revision=1,
            tenant_id=WORKSPACE,
        )


class _FlakyOnceAdapter:
    """Fails the first dispatch, completes the second — one rule must not stop the other."""

    def __init__(self) -> None:
        self.calls: list[object] = []

    async def execute(self, run, *, lease=None, product_tier=None):
        self.calls.append(run)
        if len(self.calls) == 1:
            raise RuntimeError("simulated engine failure")
        run.transition(ClawRunStatus.PREPARING, summary="prepared")
        run.transition(ClawRunStatus.RUNNING, summary="running")
        run.transition(ClawRunStatus.COMPLETED, summary="completed")
        return ClawOrchestrationOutcome(
            projection=run.projection(),
            answer="ok",
            p01_run_id="p01-test",
            p01_event_count=1,
        )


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


async def _runs(tmp_path: Path):
    connection = _connect(tmp_path)
    try:
        store = D1ClawAutomationStore(SqliteD1(connection))
        return await store.list_runs(WORKSPACE)
    finally:
        connection.close()


def _history_rows(tmp_path: Path) -> list[sqlite3.Row]:
    connection = _connect(tmp_path)
    try:
        return list(
            connection.execute(
                "SELECT channel, status, result_summary FROM claw_run_history"
            ).fetchall()
        )
    finally:
        connection.close()


def _env(tmp_path: Path, **overrides) -> dict[str, str]:
    base = {"PADIEM_CHAT_LOCAL_DATA_DIR": str(tmp_path)}
    base.update(overrides)
    return base


def test_switch_off_is_the_unchanged_status_line_and_calls_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import local_cron

    def _must_not_run(*args, **kwargs):
        raise AssertionError("nothing may be called while the switch is off")

    monkeypatch.setattr(local_cron, "run_scheduled_automation_tick_sync", _must_not_run)
    monkeypatch.setattr(local_cron, "build_local_p01_adapter", _must_not_run)
    for raw in (None, "", "false", "0", "off"):
        env = {"PADIEM_CHAT_CPYTHON_HOST": "1"}
        if raw is not None:
            env["PADIEM_CHAT_AUTOMATION_SCHEDULER_ENABLED"] = raw
        assert local_cron.run_once(env) == (
            "CHAT_LOCAL_CRON=SKIPPED reason=automation_scheduler_disabled"
        )


def test_enabled_with_zero_rules_reports_idle_and_makes_zero_service_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import local_cron, local_scheduled_automation

    connection = _connect(tmp_path)
    connection.close()

    def _must_not_run(*args, **kwargs):
        raise AssertionError("engine/identity must not be built when no rule is enabled")

    monkeypatch.setattr(local_cron, "build_local_p01_adapter", _must_not_run)
    monkeypatch.setattr(local_scheduled_automation, "_build_identity", _must_not_run)
    env = {
        "PADIEM_CHAT_CPYTHON_HOST": "1",
        "PADIEM_CHAT_AUTOMATION_SCHEDULER_ENABLED": "true",
        "PADIEM_CHAT_LOCAL_DATA_DIR": str(tmp_path),
        "PADIEM_CHAT_LOCAL_IDENTITY_RPC_ORIGIN": "https://identity.example",
        "PADIEM_CHAT_LOCAL_IDENTITY_RPC_SECRET": "s" * 40,
    }
    assert local_cron.run_once(env) == "CHAT_LOCAL_CRON=IDLE reason=no_enabled_rules"


async def test_one_rule_runs_once_truncates_the_minute_and_saves_history(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    await _seed(tmp_path, make_rule(rule_id=RULE_ID))
    adapter = OutcomeAdapter()
    identity = _FakeIdentity()
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    outcome = await run_scheduled_automation_tick(
        _env(tmp_path),
        now=NOW.replace(second=47, microsecond=123456),
        adapter=adapter,
        identity_authority=identity,
    )

    assert outcome.state == "ran"
    assert (outcome.executed, outcome.skipped, outcome.failed) == (1, 0, 0)
    assert outcome.status_line() == "CHAT_LOCAL_CRON=RAN 실행 1·건너뜀 0·실패 0"
    assert len(adapter.calls) == 1
    assert identity.membership_calls >= 1
    runs = await _runs(tmp_path)
    assert [(run.rule_id, run.status) for run in runs] == [
        (RULE_ID, ClawScheduledRunStatus.COMPLETED)
    ]
    history = _history_rows(tmp_path)
    assert len(history) == 1
    assert history[0]["channel"] == "claw_automation"
    assert history[0]["status"].lower() == "completed"
    # The status and log lines carry no rule id, account or content.
    for row in history:
        assert RULE_ID not in str(row["result_summary"] or "")


async def test_the_same_minute_twice_executes_only_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    await _seed(tmp_path, make_rule(rule_id=RULE_ID))
    adapter = OutcomeAdapter()
    identity = _FakeIdentity()
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    first = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=identity,
    )
    second = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=identity,
    )

    assert (first.executed, first.skipped, first.failed) == (1, 0, 0)
    # The second tick has nothing left to execute: no due rule is claimed and
    # the line never says RAN, while the reason is still logged with its count.
    assert second.status_line() == "CHAT_LOCAL_CRON=IDLE reason=nothing_due"
    assert (second.executed, second.skipped, second.failed) == (0, 0, 0)
    assert "occurrence_already_exists=1" in caplog.text
    assert len(adapter.calls) == 1
    assert len(await _runs(tmp_path)) == 1
    assert len(_history_rows(tmp_path)) == 1


async def test_withdrawn_owner_is_skipped_with_its_own_reason(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    await _seed(tmp_path, make_rule(rule_id=RULE_ID))
    adapter = OutcomeAdapter()
    identity = _FakeIdentity(withdrawn=True)
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    outcome = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=identity,
    )

    assert outcome.status_line() == "CHAT_LOCAL_CRON=RAN 실행 0·건너뜀 1·실패 0"
    assert adapter.calls == []
    assert await _runs(tmp_path) == []
    assert "owner_membership_inactive=1" in caplog.text
    assert "owner_absent" not in caplog.text
    assert "주인 없음" not in caplog.text


@pytest.mark.parametrize("failure", ["membership_lookup", "product_link"])
async def test_owner_verification_failure_is_not_recorded_as_owner_absent(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, failure: str,
) -> None:
    await _seed(tmp_path, make_rule(rule_id=RULE_ID))
    adapter = OutcomeAdapter()
    identity = _FakeIdentity(
        fail_membership=failure == "membership_lookup",
        fail_product_link=failure == "product_link",
    )
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    outcome = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=identity,
    )

    assert outcome.status_line() == "CHAT_LOCAL_CRON=RAN 실행 0·건너뜀 1·실패 0"
    assert adapter.calls == []
    assert "owner_verification_failed=1" in caplog.text
    assert "owner_membership_inactive" not in caplog.text
    assert "owner_absent" not in caplog.text
    assert "주인 없음" not in caplog.text


async def test_one_failing_rule_does_not_stop_the_other_rule(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    await _seed(
        tmp_path,
        make_rule(rule_id=RULE_ID),
        make_rule(rule_id=SECOND_RULE_ID),
    )
    adapter = _FlakyOnceAdapter()
    identity = _FakeIdentity()
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    outcome = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=identity,
    )

    assert outcome.status_line() == "CHAT_LOCAL_CRON=RAN 실행 1·건너뜀 0·실패 1"
    assert len(adapter.calls) == 2
    runs = await _runs(tmp_path)
    statuses = sorted(run.status.value for run in runs)
    assert statuses == ["completed", "failed"]
    history = _history_rows(tmp_path)
    assert sorted(str(row["status"]).lower() for row in history) == [
        "completed", "failed",
    ]


async def test_a_rule_that_is_not_due_yet_is_not_a_skip_and_reports_idle(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    await _seed(tmp_path, make_rule(rule_id=RULE_ID))
    adapter = OutcomeAdapter()
    identity = _FakeIdentity()
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    outcome = await run_scheduled_automation_tick(
        _env(tmp_path),
        now=NOW + timedelta(minutes=5),
        adapter=adapter,
        identity_authority=identity,
    )

    assert outcome.status_line() == "CHAT_LOCAL_CRON=IDLE reason=nothing_due"
    assert (outcome.executed, outcome.skipped, outcome.failed) == (0, 0, 0)
    assert adapter.calls == []
    assert await _runs(tmp_path) == []
    assert "not_due_at_observed_minute=1" in caplog.text
    assert "not_due_at_observed_minute=1" not in outcome.status_line()
    assert identity.membership_calls == 0


async def test_a_not_due_rule_is_not_counted_in_a_ran_tick_that_has_a_due_rule(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    every_minute = replace(
        make_rule(rule_id=RULE_ID),
        schedule=ClawScheduleExpression(ClawScheduleKind.CRON, "* * * * *", "UTC"),
    )
    later_today = replace(
        make_rule(rule_id=SECOND_RULE_ID),
        schedule=ClawScheduleExpression(ClawScheduleKind.CRON, "0 10 * * *", "UTC"),
    )
    await _seed(tmp_path, every_minute, later_today)
    adapter = OutcomeAdapter()
    identity = _FakeIdentity()
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    outcome = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=identity,
    )

    assert outcome.status_line() == "CHAT_LOCAL_CRON=RAN 실행 1·건너뜀 0·실패 0"
    assert len(adapter.calls) == 1
    assert "not_due_at_observed_minute=1" in caplog.text


def test_local_cron_wire_calls_the_existing_compose_for_a_due_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end through run_once: env gate -> local tick -> compose -> history."""
    from app import local_cron, local_scheduled_automation

    due_rule = replace(
        make_rule(rule_id=RULE_ID),
        schedule=ClawScheduleExpression(ClawScheduleKind.CRON, "* * * * *", "UTC"),
    )
    asyncio.run(_seed(tmp_path, due_rule))
    adapter = OutcomeAdapter()
    monkeypatch.setattr(
        local_scheduled_automation, "_build_identity",
        lambda env: (_FakeIdentity(), None),
    )
    monkeypatch.setattr(
        local_cron, "build_local_p01_adapter", lambda env: (adapter, None),
    )
    env = {
        "PADIEM_CHAT_CPYTHON_HOST": "1",
        "PADIEM_CHAT_AUTOMATION_SCHEDULER_ENABLED": "true",
        "PADIEM_CHAT_LOCAL_DATA_DIR": str(tmp_path),
        "PADIEM_CHAT_LOCAL_IDENTITY_RPC_ORIGIN": "https://identity.example",
        "PADIEM_CHAT_LOCAL_IDENTITY_RPC_SECRET": "s" * 40,
        "PADIEM_CHAT_LOCAL_P01_ENGINE_ORIGIN": "http://127.0.0.1:8798",
        "PADIEM_CHAT_LOCAL_P01_CALLER_ID": "caller_test",
        "PADIEM_CHAT_LOCAL_P01_ENGINE_CREDENTIAL": "c" * 40,
    }

    # run_once calls Settings.from_env(); pin the process env it reads.
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    status = local_cron.run_once(env)

    assert status == "CHAT_LOCAL_CRON=RAN 실행 1·건너뜀 0·실패 0"
    assert len(adapter.calls) == 1
    assert len(_history_rows(tmp_path)) == 1


def test_outcome_status_lines_are_bounded() -> None:
    assert LocalAutomationOutcome.not_configured("x").status_line() == (
        "CHAT_LOCAL_CRON=NOT_CONFIGURED reason=x"
    )
    assert LocalAutomationOutcome.idle("no_enabled_rules").status_line() == (
        "CHAT_LOCAL_CRON=IDLE reason=no_enabled_rules"
    )
    assert LocalAutomationOutcome.failed_tick("automation_tick_failed").status_line() == (
        "CHAT_LOCAL_CRON=FAILED reason=automation_tick_failed"
    )


class _ClockState:
    """Wall clock the tick reads, advanced by hand (no real waiting)."""

    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class _SlowOnceAdapter:
    """First execution takes three minutes on the tick's clock."""

    def __init__(self, clock: _ClockState) -> None:
        self.clock = clock
        self.calls: list[object] = []

    async def execute(self, run, *, lease=None, product_tier=None):
        self.calls.append(run)
        if len(self.calls) == 1:
            self.clock.now = self.clock.now + timedelta(minutes=3)
        run.transition(ClawRunStatus.PREPARING, summary="prepared")
        run.transition(ClawRunStatus.RUNNING, summary="running")
        run.transition(ClawRunStatus.COMPLETED, summary="completed")
        return ClawOrchestrationOutcome(
            projection=run.projection(),
            answer="ok",
            p01_run_id="p01-test",
            p01_event_count=1,
        )


def _schema_snapshot(tmp_path: Path):
    connection = sqlite3.connect(str(tmp_path / "chat.sqlite3"))
    try:
        objects = connection.execute(
            "SELECT type, name, COALESCE(sql, '') FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ).fetchall()
        rows = connection.execute("SELECT id FROM marker ORDER BY id").fetchall()
    finally:
        connection.close()
    return (
        [(str(kind), str(name), str(sql)) for kind, name, sql in objects],
        [(str(row[0]),) for row in rows],
    )


def test_the_runner_start_instant_is_truncated_to_the_minute() -> None:
    from app.local_scheduled_automation import observed_minute_from_env

    assert observed_minute_from_env(
        {"CHAT_CRON_STARTED_AT": "2026-09-23T09:00:58Z"}
    ) == datetime(2026, 9, 23, 9, 0, tzinfo=timezone.utc)
    for bad in (None, "", "   ", "09:00", "2026-09-23 09:00:58", "not-a-time"):
        env = {} if bad is None else {"CHAT_CRON_STARTED_AT": bad}
        assert observed_minute_from_env(env) is None


async def test_a_late_python_start_still_runs_the_minute_the_timer_fired(
    tmp_path: Path,
) -> None:
    """09:00:58 start, Python up at 09:01:05: the 09:00 rule still runs once."""

    from app.local_scheduled_automation import run_scheduled_automation_tick_series

    await _seed(tmp_path, make_rule(rule_id=RULE_ID))
    adapter = OutcomeAdapter()
    identity = _FakeIdentity()
    clock = _ClockState(NOW + timedelta(minutes=1, seconds=5))

    outcome = await run_scheduled_automation_tick_series(
        _env(tmp_path),
        started_at=NOW.replace(second=58),
        clock=clock,
        adapter=adapter,
        identity_authority=identity,
    )

    assert outcome.status_line() == "CHAT_LOCAL_CRON=RAN 실행 1·건너뜀 0·실패 0"
    assert len(adapter.calls) == 1
    runs = await _runs(tmp_path)
    assert [(run.rule_id, run.scheduled_time) for run in runs] == [(RULE_ID, NOW)]


def test_the_local_cron_entry_uses_the_runner_start_instant_not_the_tick_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real entry ignores the wall clock when the runner passed its start."""

    from app import local_cron, local_scheduled_automation

    started = (
        datetime.now(timezone.utc).replace(second=58, microsecond=0)
        - timedelta(minutes=3)
    )
    rule = replace(
        make_rule(rule_id=RULE_ID),
        schedule=ClawScheduleExpression(
            ClawScheduleKind.CRON, f"{started.minute} {started.hour} * * *", "UTC",
        ),
    )
    asyncio.run(_seed(tmp_path, rule))
    adapter = OutcomeAdapter()
    monkeypatch.setattr(
        local_scheduled_automation, "_build_identity",
        lambda env: (_FakeIdentity(), None),
    )
    monkeypatch.setattr(
        local_cron, "build_local_p01_adapter", lambda env: (adapter, None),
    )
    env = {
        "PADIEM_CHAT_CPYTHON_HOST": "1",
        "PADIEM_CHAT_AUTOMATION_SCHEDULER_ENABLED": "true",
        "PADIEM_CHAT_LOCAL_DATA_DIR": str(tmp_path),
        "PADIEM_CHAT_LOCAL_IDENTITY_RPC_ORIGIN": "https://identity.example",
        "PADIEM_CHAT_LOCAL_IDENTITY_RPC_SECRET": "s" * 40,
        "PADIEM_CHAT_LOCAL_P01_ENGINE_ORIGIN": "http://127.0.0.1:8798",
        "PADIEM_CHAT_LOCAL_P01_CALLER_ID": "caller_test",
        "PADIEM_CHAT_LOCAL_P01_ENGINE_CREDENTIAL": "c" * 40,
        "CHAT_CRON_STARTED_AT": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    status = local_cron.run_once(env)

    assert status == "CHAT_LOCAL_CRON=RAN 실행 1·건너뜀 0·실패 0"
    assert len(adapter.calls) == 1


async def test_minutes_passed_during_a_long_rule_run_execute_once_each_afterward(
    tmp_path: Path,
) -> None:
    from app.local_scheduled_automation import run_scheduled_automation_tick_series

    every_minute = replace(
        make_rule(rule_id=RULE_ID),
        schedule=ClawScheduleExpression(ClawScheduleKind.CRON, "* * * * *", "UTC"),
    )
    await _seed(tmp_path, every_minute)
    clock = _ClockState(NOW.replace(second=31))
    adapter = _SlowOnceAdapter(clock)
    identity = _FakeIdentity()

    outcome = await run_scheduled_automation_tick_series(
        _env(tmp_path),
        started_at=NOW.replace(second=30),
        clock=clock,
        adapter=adapter,
        identity_authority=identity,
    )

    assert outcome.status_line() == "CHAT_LOCAL_CRON=RAN 실행 4·건너뜀 0·실패 0"
    assert len(adapter.calls) == 4
    runs = await _runs(tmp_path)
    assert sorted(run.scheduled_time for run in runs) == [
        NOW + timedelta(minutes=offset) for offset in range(4)
    ]


async def test_minutes_before_the_process_started_are_not_replayed(
    tmp_path: Path,
) -> None:
    from app.local_scheduled_automation import run_scheduled_automation_tick_series

    before_start = replace(
        make_rule(rule_id=RULE_ID),
        schedule=ClawScheduleExpression(ClawScheduleKind.CRON, "59 8 * * *", "UTC"),
    )
    await _seed(tmp_path, before_start)
    clock = _ClockState(NOW.replace(second=31))
    adapter = OutcomeAdapter()

    outcome = await run_scheduled_automation_tick_series(
        _env(tmp_path),
        started_at=NOW.replace(second=30),
        clock=clock,
        adapter=adapter,
        identity_authority=_FakeIdentity(),
    )

    assert outcome.status_line() == "CHAT_LOCAL_CRON=IDLE reason=nothing_due"
    assert adapter.calls == []
    assert await _runs(tmp_path) == []


async def test_pending_migrations_end_the_tick_without_changing_the_database(
    tmp_path: Path,
) -> None:
    connection = sqlite3.connect(str(tmp_path / "chat.sqlite3"))
    try:
        connection.execute("CREATE TABLE marker (id TEXT PRIMARY KEY)")
        connection.execute("INSERT INTO marker (id) VALUES ('kept')")
        connection.commit()
    finally:
        connection.close()
    before = _schema_snapshot(tmp_path)
    adapter = OutcomeAdapter()

    outcome = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=_FakeIdentity(),
    )

    assert outcome.status_line() == (
        "CHAT_LOCAL_CRON=NOT_CONFIGURED reason=migrations_pending"
    )
    assert adapter.calls == []
    assert _schema_snapshot(tmp_path) == before
    assert "padiem_local_migration_ledger" not in [name for _t, name, _s in before[0]]


def test_the_tick_connection_uses_the_shared_sqlite_policy(tmp_path: Path) -> None:
    from app import sqlite_settings
    from app.local_scheduled_automation import _open_local_database

    connection = _connect(tmp_path)
    connection.close()

    opened, reason = _open_local_database(str(tmp_path))
    try:
        assert reason is None
        assert opened is not None
        assert opened.execute("PRAGMA busy_timeout").fetchone()[0] == (
            sqlite_settings.BUSY_TIMEOUT_MS
        )
        assert str(opened.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
    finally:
        if opened is not None:
            opened.close()


async def test_a_rule_without_owner_reference_is_recorded_as_owner_reference_missing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    await _seed(tmp_path, make_rule(rule_id=RULE_ID, owner_ref=None))
    adapter = OutcomeAdapter()
    identity = _FakeIdentity()
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    outcome = await run_scheduled_automation_tick(
        _env(tmp_path), now=NOW, adapter=adapter, identity_authority=identity,
    )

    assert outcome.status_line() == "CHAT_LOCAL_CRON=RAN 실행 0·건너뜀 1·실패 0"
    assert adapter.calls == []
    assert "owner_reference_missing=1" in caplog.text


async def test_owner_reference_missing_is_recorded_only_for_its_own_rule(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A rule without owner_ref must not relabel another rule's failure.

    Two runs stop before dispatch in the same receipt: one rule has no owner
    reference, the other one has it but its owner verification failed without
    the resolver raising. The old receipt-wide `any(owner_ref is None)` wrote
    `owner_reference_missing` for both.
    """

    from types import SimpleNamespace

    from app.local_scheduled_automation import (
        _PendingDueRule,
        _RecordingIdentityAuthority,
        _RecordingOwnerResolver,
        _log_reasons,
        _summarize_receipt,
    )

    class _SilentResolver:
        async def resolve_owner(self, **kwargs):
            raise AssertionError("no owner resolution belongs to this receipt")

    run_ids = {
        "run-without-owner-ref": RULE_ID,
        "run-with-owner-ref": SECOND_RULE_ID,
    }

    class _RunStore:
        async def get_run(self, run_id, workspace_id):
            assert workspace_id == WORKSPACE
            return SimpleNamespace(rule_id=run_ids[run_id])

    pending = [
        _PendingDueRule(
            WORKSPACE, make_rule(rule_id=RULE_ID, owner_ref=None), NOW, "occ-1",
        ),
        _PendingDueRule(
            WORKSPACE, make_rule(rule_id=SECOND_RULE_ID), NOW, "occ-2",
        ),
    ]
    discovery = SimpleNamespace(
        lookup_failed_workspaces=(),
        skipped_workspaces=(),
        triggered_receipts=(SimpleNamespace(due_count=2),),
    )
    receipt = SimpleNamespace(
        discovery=discovery,
        executions=(
            SimpleNamespace(
                workspace_id=WORKSPACE,
                execution_claimed_run_ids=(),
                failed_before_dispatch_run_ids=tuple(run_ids),
            ),
        ),
    )
    caplog.set_level(logging.INFO, logger="app.local_scheduled_automation")

    # The summariser now also returns the deferred count (rows a budget left
    # PENDING), so the receipt's counts unpack one value longer.
    executed, skipped, failed, deferred, reasons = await _summarize_receipt(
        receipt,
        _RunStore(),
        pending,
        Counter(),
        _RecordingOwnerResolver(_SilentResolver()),
        _RecordingIdentityAuthority(SimpleNamespace()),
    )
    _log_reasons(reasons)

    assert (executed, skipped, failed, deferred) == (0, 2, 0, 0)
    assert reasons["owner_reference_missing"] == 1
    assert reasons["owner_verification_failed"] == 1
    assert reasons["unassigned_due_skipped"] == 0
    assert "owner_reference_missing=1" in caplog.text
    assert "owner_verification_failed=1" in caplog.text


def test_the_cli_child_process_prints_the_skip_reason_and_count(
    tmp_path: Path, cross_app_source_paths: None,
) -> None:
    legacy = replace(
        make_rule(rule_id=RULE_ID),
        canonical_subject_id=None,
        schedule=ClawScheduleExpression(ClawScheduleKind.CRON, "* * * * *", "UTC"),
    )
    asyncio.run(_seed(tmp_path, legacy))
    child_env = {
        key: os.environ[key]
        for key in ("PATH", "SYSTEMROOT", "SystemRoot", "TEMP", "TMP", "USERPROFILE")
        if key in os.environ
    }
    child_env.update({
        "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
        "PADIEM_CHAT_CPYTHON_HOST": "1",
        "PADIEM_CHAT_AUTOMATION_SCHEDULER_ENABLED": "true",
        "PADIEM_CHAT_LOCAL_DATA_DIR": str(tmp_path),
        "PADIEM_CHAT_LOCAL_IDENTITY_RPC_ORIGIN": "https://identity.example",
        "PADIEM_CHAT_LOCAL_IDENTITY_RPC_SECRET": "s" * 40,
        "CHAT_CRON_STARTED_AT": datetime.now(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
    })

    result = subprocess.run(
        [sys.executable, "-m", "app.local_cron", "--once"],
        cwd=str(Path(__file__).resolve().parents[1]),
        env=child_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert "CHAT_LOCAL_CRON=IDLE reason=nothing_due" in result.stdout
    assert "local_automation_tick reasons=legacy_rule_quarantined=" in result.stderr
    assert RULE_ID not in result.stdout + result.stderr
    assert "s" * 40 not in result.stdout + result.stderr
