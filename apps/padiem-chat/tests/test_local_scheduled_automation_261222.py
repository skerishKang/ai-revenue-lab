"""COM2 local scheduled execution through the existing compose (#261222).

Every test runs against a real temp SQLite database with the application
migrations applied, the real D1 automation store / history store / canonical
discovery / scheduled compose, and a deterministic fake identity authority and
fake P01 adapter. No network call is made.
"""
from __future__ import annotations

import logging
import sqlite3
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
    assert (second.executed, second.skipped, second.failed) == (0, 1, 0)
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


async def test_missed_instant_is_skipped_and_recorded_not_caught_up(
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

    assert outcome.status_line() == "CHAT_LOCAL_CRON=RAN 실행 0·건너뜀 1·실패 0"
    assert adapter.calls == []
    assert await _runs(tmp_path) == []
    assert "not_due_at_observed_minute=1" in caplog.text
    assert identity.membership_calls == 0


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
