"""COM2 local tick that runs due automation rules through the existing compose.

`app.local_cron` is the timer entry. This module is the small adapter that
turns one local tick into the *existing* scheduled execution composition:
`compose_scheduled_automation_execution` → canonical due workspace discovery →
trigger boundary → background execution → P01 adapter → history/push. It adds
no engine, no table and no migration.

Two hard boundaries:

* The switch stays in `local_cron`; when it is off this module is not called.
* With no enabled rule the tick stops before any identity/engine/history
  service is built or called, and reports `IDLE`.

The observed instant is the minute `run-cron.sh` saw when the tick started
(`CHAT_CRON_STARTED_AT`, truncated to the minute), not the moment Python
finished importing. Without that value the wall clock at tick time is used.
Minutes that pass while the same process is still working are queued in order
after the round that took long finishes; the time the host was down before the
process started is never replayed. A rule that is not due at an observed minute
is logged as `not_due_at_observed_minute`, is not counted as skipped, and a
tick with nothing due reports `IDLE reason=nothing_due` instead of `RAN`.

This module never applies migrations: a pending migration stops the tick as
`NOT_CONFIGURED reason=migrations_pending` before anything is read or written.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import sqlite3
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from kagent.claw_automation import (
    ClawAutomationRule,
    ClawAutomationRuleAuthority,
    ClawScheduledRunStatus,
    FakeClawScheduler,
    _derived_occurrence_id,
    classify_rule_background_authority,
)
from kagent.claw_automation_trigger import (
    ClawAutomationTickRuntime,
    ClawAutomationTriggerBoundary,
)

from . import sqlite_settings, tier_order_runtime
from .claw_automation_due_workspace_discovery import (
    _MAX_DISCOVERY_PAGE_SIZE,
    _MAX_WORKSPACES_PER_PASS,
    compose_canonical_due_workspace_discovery,
)
from .claw_automation_background_execution import (
    _DEFAULT_RECOVERY_BOUND,
    project_ended_scheduled_run,
)
from .claw_automation_terminal_outcome_bridge import (
    finalize_interrupted_scheduled_run,
)
from .claw_automation_owner_resolution import ClawAutomationOwnerResolver
from .claw_automation_run_grade import (
    REFUSAL_GRADE_UNREADABLE,
    REFUSAL_NOT_APPROVED,
    OwnerRunGradeRefusal,
    build_run_grade_authority,
)
from .claw_automation_scheduled_execution import compose_scheduled_automation_execution
from .claw_automation_store import D1ClawAutomationStore
from .claw_push_subscriptions import D1ClawPushSubscriptionStore
from .claw_web_push_sender import VapidAuthority, WebPushSender
from .control_plane_identity import IdentityBridgeError
from .control_plane_identity_shadow import D1IdentityShadowStore
from .control_plane_identity_worker import CloudflareControlPlaneIdentityAuthority
from .d1_sqlite import SqliteD1
from .history import D1HistoryStore
from .local_cpython import LOCAL_LEDGER_TABLE, MIGRATIONS_DIR
from .local_p01_engine import (
    LOCAL_P01_UNBOUND_DIAGNOSTIC,
    local_p01_engine_config_from_env,
)
from .local_service_bridge import HttpRpcBinding
from .push_http_transport import build_host_push_transport
from .swallowed_failure_log import log_swallowed_failure
from .worker_config import binding_value

_LOG = logging.getLogger(__name__)

# Status line counts are the only per-tick facts added to stdout. No rule id,
# account, workspace, subject or content ever appears here or in the logs.
_NOT_CONFIGURED = "not_configured"
_IDLE = "idle"
_RAN = "ran"
_FAILED = "failed"

# Owner failure reasons are bounded codes, never "owner absent" for a failed
# verification. Withdrawal / lost permission is kept distinct from a lookup or
# authority failure.
_OWNER_WITHDRAWN = "owner_membership_inactive"
_OWNER_VERIFICATION_FAILED = "owner_verification_failed"
_OWNER_REFERENCE_MISSING = "owner_reference_missing"

_MEMBERSHIP_WITHDRAWN_CODES = frozenset(
    {
        "automation_owner_membership_invalid",
        "automation_owner_projection_inactive",
        "automation_owner_mismatch",
        "automation_owner_workspace_mismatch",
        "automation_owner_subject_mismatch",
        "canonical_tenant_membership_not_found",
        "canonical_tenant_membership_inactive",
        "canonical_auth_session_not_found",
        "control_plane_session_inactive",
        "automation_owner_session_inactive",
        "canonical_product_identity_link_not_found",
        "tenant_membership_not_found",
        "tenant_membership_inactive",
    }
)

# Public reasons only: the fixed strings below are safe to log with counts.
_REASON_LEGACY_RULE = "legacy_rule_quarantined"
_REASON_ALREADY_EXISTS = "occurrence_already_exists"
_REASON_NOT_DUE = "not_due_at_observed_minute"
_REASON_UNASSIGNED_SKIP = "unassigned_due_skipped"
_REASON_BUDGET_DEFERRED = "budget_deferred"
#: A PENDING row older than a later occurrence of the same rule: ended as skipped.
_REASON_STALE_SKIPPED = "stale_run_skipped"

#: The instant the timer's runner (`run-cron.sh`) started the tick, as UTC
#: ISO-8601 seconds. Absent or malformed falls back to the tick-time wall clock.
_STARTED_AT_ENV = "CHAT_CRON_STARTED_AT"
#: The runner proves it holds the tick's exclusive lock: while this is set no
#: other tick process is alive, so a run left RUNNING by an earlier process is
#: interrupted for certain.
_LOCK_HELD_ENV = "CHAT_CRON_LOCK_HELD"
#: The oneshot unit's own start timeout (TimeoutStartSec), rendered from the
#: profile's START_TIMEOUT. The tick uses it to stop starting new work near it.
_START_TIMEOUT_ENV = "CRON_START_TIMEOUT"
_IDENTITY_RPC_ORIGIN_ENV = "PADIEM_CHAT_LOCAL_IDENTITY_RPC_ORIGIN"
_IDENTITY_RPC_SECRET_ENV = "PADIEM_CHAT_LOCAL_IDENTITY_RPC_SECRET"
_PUSH_SCOPE_ORIGIN_ENV = "PADIEM_CHAT_PUBLIC_BASE_URL"


@dataclass(frozen=True, slots=True)
class LocalAutomationOutcome:
    state: str
    reason: str | None = None
    executed: int = 0
    skipped: int = 0
    failed: int = 0
    # Due rules (or whole minutes) this tick left for the next one because the
    # process budget left was too small to finish one rule.
    deferred: int = 0

    @classmethod
    def not_configured(cls, reason: str) -> "LocalAutomationOutcome":
        return cls(state=_NOT_CONFIGURED, reason=reason)

    @classmethod
    def idle(cls, reason: str) -> "LocalAutomationOutcome":
        return cls(state=_IDLE, reason=reason)

    @classmethod
    def failed_tick(cls, reason: str) -> "LocalAutomationOutcome":
        return cls(state=_FAILED, reason=reason)

    def status_line(self) -> str:
        prefix = "CHAT_LOCAL_CRON="
        if self.state == _RAN:
            line = (
                f"{prefix}RAN 실행 {self.executed}·건너뜀 {self.skipped}"
                f"·실패 {self.failed}"
            )
            if self.deferred:
                line += f"·보류 {self.deferred}"
            return line
        marker = {
            _IDLE: "IDLE",
            _NOT_CONFIGURED: "NOT_CONFIGURED",
            _FAILED: "FAILED",
        }.get(self.state, "NOT_CONFIGURED")
        return f"{prefix}{marker} reason={self.reason}"


@dataclass(frozen=True, slots=True)
class _PendingDueRule:
    workspace_id: str
    rule: ClawAutomationRule
    scheduled_time: datetime
    occurrence_key: str


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _observed_minute(now: datetime | None) -> datetime:
    current = now if now is not None else datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc).replace(second=0, microsecond=0)


def observed_minute_from_env(env: Mapping[str, Any]) -> datetime | None:
    """The timer start instant carried by the runner, truncated to the minute.

    Missing, empty or malformed values return ``None`` so the caller falls back
    to the wall clock, exactly as before the runner carried the instant.
    """

    raw = binding_value(env, _STARTED_AT_ENV)
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        started = datetime.strptime(raw.strip(), "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    return _observed_minute(started.replace(tzinfo=timezone.utc))


def _owner_failure_reason(exc: BaseException) -> str:
    if isinstance(exc, IdentityBridgeError):
        code = str(getattr(exc, "code", "") or "")
        if code in _MEMBERSHIP_WITHDRAWN_CODES:
            return _OWNER_WITHDRAWN
        status = getattr(exc, "status_code", 0)
        if status in (401, 403):
            return _OWNER_WITHDRAWN
        return _OWNER_VERIFICATION_FAILED
    return _OWNER_VERIFICATION_FAILED


class _RecordingIdentityAuthority:
    """Pass-through proxy that remembers why a workspace lookup failed.

    The canonical discovery already keeps membership-refused and
    lookup-failed workspaces apart in its receipt. The proxy only adds the
    bounded reason code per workspace; it never changes an answer.
    """

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.workspace_failures: dict[str, str] = {}

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._inner, name)
        if name != "resolve_active_tenant_membership" or not callable(attribute):
            return attribute

        async def call(*args: Any, **kwargs: Any) -> Any:
            try:
                return await _maybe_await(attribute(*args, **kwargs))
            except Exception as exc:
                workspace = kwargs.get("tenant_id")
                if not isinstance(workspace, str):
                    workspace = kwargs.get("workspace_id")
                if isinstance(workspace, str):
                    self.workspace_failures[workspace] = _owner_failure_reason(exc)
                raise

        return call


class _RecordingOwnerResolver:
    """Pass-through resolver that keeps the bounded failure reason in order."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.failures: list[str] = []

    async def resolve_owner(self, **kwargs: Any) -> Any:
        try:
            return await _maybe_await(self._inner.resolve_owner(**kwargs))
        except Exception as exc:
            self.failures.append(_owner_failure_reason(exc))
            raise

    def pop_failure(self, fallback: str) -> str:
        if self.failures:
            return self.failures.pop(0)
        return fallback


def local_data_dir_configured(env: Mapping[str, Any]) -> bool:
    raw = binding_value(env, "PADIEM_CHAT_LOCAL_DATA_DIR")
    return isinstance(raw, str) and bool(raw.strip())


def _pending_migration_names(connection: sqlite3.Connection) -> tuple[str, ...]:
    """Migrations the local ledger has not recorded, read without writing."""

    names = tuple(path.name for path in sorted(MIGRATIONS_DIR.glob("*.sql")))
    try:
        applied = {
            row[0]
            for row in connection.execute(f"SELECT name FROM {LOCAL_LEDGER_TABLE}")
        }
    except sqlite3.OperationalError:
        # No ledger table yet: the database has never been migrated here.
        applied = set()
    return tuple(name for name in names if name not in applied)


def _open_local_database(
    data_dir: str,
) -> tuple[sqlite3.Connection | None, str | None]:
    """Open the tick's connection with the server's own lock-wait stance.

    The same ``sqlite_settings`` writer policy the host uses applies here, so
    the tick waits for another writer instead of failing on the first busy
    second. This module never applies a migration: the host start-up owns the
    schema, and a pending migration ends the tick before any rule is read.
    """

    directory = Path(data_dir.strip())
    if not directory.is_dir():
        return None, "local_data_unavailable"
    connection = sqlite3.connect(
        str(directory / "chat.sqlite3"), isolation_level=None, check_same_thread=False,
    )
    connection.row_factory = sqlite3.Row
    try:
        sqlite_settings.configure_writer(connection)
        pending = _pending_migration_names(connection)
    except Exception:
        connection.close()
        raise
    if pending:
        connection.close()
        return None, "migrations_pending"
    return connection, None


async def _candidate_workspaces(store: Any) -> list[str]:
    """The bounded workspace page walk the tick and its cleanup share."""

    workspaces: list[str] = []
    cursor: str | None = None
    while len(workspaces) < _MAX_WORKSPACES_PER_PASS:
        page = await _maybe_await(
            store.list_candidate_workspace_page(
                page_size=_MAX_DISCOVERY_PAGE_SIZE,
                after_workspace_id=cursor,
            )
        )
        if not page:
            break
        for workspace_id in page:
            if workspace_id not in workspaces:
                workspaces.append(workspace_id)
            if len(workspaces) >= _MAX_WORKSPACES_PER_PASS:
                break
        cursor = page[-1]
        if len(page) < _MAX_DISCOVERY_PAGE_SIZE:
            break
    return workspaces


def _lock_held(env: Mapping[str, Any]) -> bool:
    raw = binding_value(env, _LOCK_HELD_ENV)
    return isinstance(raw, str) and raw.strip().lower() in {"1", "true", "yes", "on"}


def _rule_budget_seconds() -> float:
    """What one rule needs: the existing local engine call timeout.

    No new number is introduced — the tick's per-rule work is one bounded P01
    engine call, whose timeout the host already configures for this lane.
    """

    from .local_engine_transport import DEFAULT_TIMEOUT_SECONDS

    return float(DEFAULT_TIMEOUT_SECONDS)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _tick_budget(env: Mapping[str, Any]) -> Callable[[], bool] | None:
    """Whether there is still enough process time left to start one rule.

    Both values already exist on the host: the oneshot unit's start timeout
    (``CRON_START_TIMEOUT``, the profile's START_TIMEOUT) and the instant the
    runner started the tick (``CHAT_CRON_STARTED_AT``). Without them (a manual
    direct call) there is no wall to respect and nothing is deferred.
    """

    raw_timeout = binding_value(env, _START_TIMEOUT_ENV)
    raw_started = binding_value(env, _STARTED_AT_ENV)
    if not isinstance(raw_timeout, str) or not isinstance(raw_started, str):
        return None
    try:
        timeout_seconds = float(raw_timeout.strip())
        started = datetime.strptime(raw_started.strip(), "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return None
    if timeout_seconds <= 0:
        return None
    started = started.replace(tzinfo=timezone.utc)

    def within_budget() -> bool:
        elapsed = (_utc_now() - started).total_seconds()
        return (timeout_seconds - elapsed) >= _rule_budget_seconds()

    return within_budget


#: One process runs the interrupted-run cleanup once: the same process observing
#: the next minutes does not repeat it. Tests reset it per case.
_ABANDONED_RUNS_CHECKED = False
#: One process reads the model server's stored grade order once.
_STARTUP_TIER_ORDER_READY = False


def _tier_order_source(env: Mapping[str, Any]) -> Any | None:
    """The reader the Chat server already composes for its grade order.

    Origin and caller proof are the settings the server itself uses
    (``settings.b14_base_url`` and the caller proof secret variable); no new
    setting is introduced for the tick.
    """

    try:
        from .b14_tier_order_source import HttpsTierOrderSource
        from .config import Settings

        settings = Settings.from_env()
        origin = getattr(settings, "b14_base_url", None)
        secret = os.getenv("PADIEM_B14_SERVICE_PROOF_SECRET") or binding_value(
            env, "PADIEM_B14_SERVICE_PROOF_SECRET"
        )
        if not origin or not isinstance(secret, str) or not secret:
            return None
        return HttpsTierOrderSource(origin, secret)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="local_scheduled_automation",
            stage="tier_order_source", exc=exc,
        )
        return None


async def _read_tier_order_once(env: Mapping[str, Any]) -> None:
    """Read the model server's stored grade order once per process.

    With no stored order read, the scheduled route resolves exactly as before
    (the registry order). A failed read keeps that answer; the reader reports
    only a bounded code, never a value.
    """

    global _STARTUP_TIER_ORDER_READY
    if _STARTUP_TIER_ORDER_READY:
        return
    _STARTUP_TIER_ORDER_READY = True
    source = _tier_order_source(env)
    if source is None:
        return
    try:
        await tier_order_runtime.refresh_grade_orders(source)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="local_scheduled_automation",
            stage="tier_order_read", exc=exc,
        )
    finally:
        close = getattr(source, "aclose", None)
        if callable(close):
            try:
                await close()
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="local_scheduled_automation",
                    stage="tier_order_close", exc=exc,
                )


async def _finalize_abandoned_runs(
    env: Mapping[str, Any],
    store: Any,
    db: Any,
    observed_at: datetime,
    identity_authority: Any | None,
) -> tuple[str, ...]:
    """End the scheduled runs a dead tick left RUNNING, once per process.

    Only a tick that proves it holds the runner's exclusive lock may decide an
    earlier run is interrupted: while the lock is held no other tick process is
    alive (run-cron.sh takes ``flock -n`` and the python child inherits the
    locked descriptor), so any RUNNING scheduler row already in the store was
    left by a process that ended. Without that proof nothing is touched.

    The read is bounded and index-served (RUNNING rows only, a fixed number
    per workspace). One row that cannot be ended — a deleted rule, a legacy
    rule without an execution intent, any store error — is counted and logged,
    and the rows behind it are still processed.
    """

    global _ABANDONED_RUNS_CHECKED
    if _ABANDONED_RUNS_CHECKED:
        return ()
    _ABANDONED_RUNS_CHECKED = True
    if not _lock_held(env):
        return ()
    workspaces = await _candidate_workspaces(store)
    if not workspaces:
        return ()
    running_by_workspace: list[tuple[str, list[Any]]] = []
    for workspace_id in workspaces:
        running = await _maybe_await(store.list_running_runs(
            workspace_id, limit=_DEFAULT_RECOVERY_BOUND,
        ))
        if running:
            running_by_workspace.append((workspace_id, list(running)))
    if not running_by_workspace:
        return ()

    resolved_identity = identity_authority
    if resolved_identity is None:
        resolved_identity, error = _build_identity(env)
        if resolved_identity is None:
            _log_reasons(Counter({error or "identity_rpc_unbound": 1}))
            return ()
    resolver = ClawAutomationOwnerResolver(
        owner_authority=resolved_identity,
        session_authority=resolved_identity,
        shadow_store=D1IdentityShadowStore(db),
        canonical_owner_authority=resolved_identity,
    )
    history_store = D1HistoryStore(db)
    push_store, push_sender, push_scope = _push_delivery_parts(env, db)
    ended: list[str] = []
    failed = 0
    for workspace_id, running in running_by_workspace:
        for run in running:
            if len(ended) >= _DEFAULT_RECOVERY_BOUND:
                break
            if run.workspace_id != workspace_id:
                continue
            if run.scheduled_time > observed_at:
                continue
            # Only a row the scheduler itself created carries the
            # occurrence-derived run id; anything else is left as it is.
            if run.run_id != _derived_occurrence_id(
                "sched_run", workspace_id, run.rule_id, run.scheduled_time,
            ):
                continue
            try:
                rule = await _maybe_await(store.get_rule(run.rule_id, workspace_id))
                owner = None
                if rule is not None and rule.owner_ref is not None:
                    try:
                        resolved = await resolver.resolve_owner(
                            owner_ref=rule.owner_ref,
                            workspace_id=workspace_id,
                            canonical_subject_id=rule.canonical_subject_id,
                            now=observed_at,
                        )
                        if getattr(resolved, "workspace_id", None) == workspace_id:
                            owner = resolved
                    except Exception as exc:
                        log_swallowed_failure(
                            _LOG, event="local_scheduled_automation",
                            stage="interrupted_owner_resolution", exc=exc,
                        )
                        owner = None
                # A deleted rule or a legacy rule without an execution intent
                # still ends here: the exit records the interrupted failure and
                # the run is over; only its visible projection needs the rule.
                stopped = await finalize_interrupted_scheduled_run(
                    store=store, rule=rule, scheduled_run=run, completed_at=observed_at,
                )
                ended.append(run.run_id)
            except Exception as exc:
                failed += 1
                log_swallowed_failure(
                    _LOG, event="local_scheduled_automation",
                    stage="finalize_abandoned_run", exc=exc,
                )
                continue
            if rule is None or owner is None:
                continue
            try:
                await project_ended_scheduled_run(
                    rule=rule,
                    scheduled_run=stopped.scheduled_run,
                    owner=owner,
                    history_store=history_store,
                    push_store=push_store,
                    push_sender=push_sender,
                    push_scope=push_scope,
                )
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="local_scheduled_automation",
                    stage="interrupted_projection", exc=exc,
                )
        if len(ended) >= _DEFAULT_RECOVERY_BOUND:
            break
    if ended:
        _LOG.info("local_automation_tick interrupted_finalized=%d", len(ended))
    if failed:
        _LOG.info("local_automation_tick interrupted_failed=%d", failed)
    return tuple(ended)


async def _scan_due_candidates(
    store: Any, now: datetime,
) -> tuple[list[_PendingDueRule], Counter[str], int, int]:
    """Read existing rules and keep the ones due at this exact observed minute."""

    workspaces = await _candidate_workspaces(store)
    if not workspaces:
        return [], Counter(), 0, 0

    pending: list[_PendingDueRule] = []
    skipped_reasons: Counter[str] = Counter()
    enabled_count = 0
    due_count = 0
    # Enabled rules that are simply not due yet are not skips: they are counted
    # apart and only logged.
    for workspace_id in workspaces:
        rules = await _maybe_await(store.list_rules(workspace_id))
        rule_list = list(rules or ())
        enabled_count += sum(
            1 for rule in rule_list
            if isinstance(rule, ClawAutomationRule) and rule.enabled
        )
        due = FakeClawScheduler.snapshot_due_candidates(rule_list, now)
        due_count += len(due)
        for rule, scheduled_time, key in due:
            if (
                classify_rule_background_authority(rule)
                is not ClawAutomationRuleAuthority.CANONICAL_BACKGROUND_ELIGIBLE
            ):
                skipped_reasons[_REASON_LEGACY_RULE] += 1
                continue
            existing = await _maybe_await(
                store.get_run_for_occurrence(
                    key=key, workspace_id=workspace_id,
                )
            )
            if existing is not None:
                skipped_reasons[_REASON_ALREADY_EXISTS] += 1
                continue
            pending.append(
                _PendingDueRule(
                    workspace_id=workspace_id,
                    rule=rule,
                    scheduled_time=scheduled_time,
                    occurrence_key=key,
                )
            )
    not_due_count = max(enabled_count - due_count, 0)
    return pending, skipped_reasons, enabled_count, not_due_count


def _build_identity(env: Mapping[str, Any]) -> tuple[Any | None, str | None]:
    origin = binding_value(env, _IDENTITY_RPC_ORIGIN_ENV)
    secret = binding_value(env, _IDENTITY_RPC_SECRET_ENV)
    if not isinstance(origin, str) or not origin.strip():
        return None, "identity_rpc_unbound"
    if not isinstance(secret, str) or not secret.strip():
        return None, "identity_rpc_unbound"
    try:
        binding = HttpRpcBinding(origin, secret)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="local_scheduled_automation",
            stage="identity_rpc_binding", exc=exc,
        )
        return None, "identity_rpc_invalid"
    return CloudflareControlPlaneIdentityAuthority(binding), None


def _push_delivery_parts(
    env: Mapping[str, Any], db: Any,
) -> tuple[Any | None, Any | None, str]:
    origin = binding_value(env, _PUSH_SCOPE_ORIGIN_ENV)
    if not isinstance(origin, str) or not origin.strip():
        return None, None, ""
    try:
        store = D1ClawPushSubscriptionStore(db)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="local_scheduled_automation",
            stage="push_store_build", exc=exc,
        )
        return None, None, ""
    private = str(binding_value(env, "PADIEM_PUSH_VAPID_PRIVATE_KEY") or "").strip()
    public = str(binding_value(env, "PADIEM_PUSH_VAPID_PUBLIC_KEY") or "").strip()
    subject = str(binding_value(env, "PADIEM_PUSH_VAPID_SUBJECT") or "").strip()
    transport = build_host_push_transport()
    sender = None
    if private and public and subject and transport is not None:
        try:
            sender = WebPushSender(
                authority=VapidAuthority(
                    private_key=private, public_key=public, subject=subject,
                ),
                transport=transport,
            )
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="local_scheduled_automation",
                stage="push_sender_build", exc=exc,
            )
            sender = None
    return store, sender, origin.strip().rstrip("/") + "/"


class _RefusingRunGrade:
    """등급 판정자를 만들지 못했을 때: 아무 예약도 시작하지 않고 이유만 남긴다.

    등급을 모르는 채로 어느 등급으로든 실행하지 않는다(등급을 높여 실행하는 일도
    없다). 이 판정자도 틱이 실패한 규칙의 이유를 그 규칙에만 붙이도록 같은
    ``refusals`` 와 같은 거절 응답을 돌려준다.
    """

    def __init__(self, reason: str = REFUSAL_GRADE_UNREADABLE) -> None:
        self._reason = reason
        self.refusals: dict[str, str] = {}

    async def __call__(self, *, run: Any, owner: Any) -> OwnerRunGradeRefusal:
        run_id = getattr(run, "run_id", None)
        if isinstance(run_id, str) and run_id:
            self.refusals[run_id] = self._reason
        return OwnerRunGradeRefusal(self._reason)


def _resolve_workspace_owner_reason(
    workspace_id: str,
    *,
    lookup_failed: set[str],
    identity_recorder: _RecordingIdentityAuthority,
) -> str:
    if workspace_id in lookup_failed:
        return identity_recorder.workspace_failures.get(
            workspace_id, _OWNER_VERIFICATION_FAILED,
        )
    return _OWNER_WITHDRAWN


def _with_not_due(reasons: Counter[str], not_due_count: int) -> Counter[str]:
    if not_due_count <= 0:
        return Counter(reasons)
    merged = Counter(reasons)
    merged[_REASON_NOT_DUE] += not_due_count
    return merged


def _log_reasons(reasons: Counter[str]) -> None:
    if not reasons:
        return
    payload: dict[str, int] = {}
    for reason, count in sorted(reasons.items()):
        if count > 0:
            payload[str(reason)] = int(count)
    if payload:
        _LOG.info(
            "local_automation_tick reasons=%s",
            " ".join(f"{key}={value}" for key, value in payload.items()),
        )


async def _summarize_receipt(
    receipt: Any,
    store: Any,
    pending: list[_PendingDueRule],
    skipped_reasons: Counter[str],
    owner_recorder: _RecordingOwnerResolver,
    identity_recorder: _RecordingIdentityAuthority,
    grade_recorder: Any | None = None,
) -> tuple[int, int, int, int, Counter[str]]:
    reasons = Counter(skipped_reasons)
    executed = 0
    failed = 0
    skipped = 0

    discovery = receipt.discovery
    pending_by_workspace: Counter[str] = Counter()
    pending_by_rule: dict[tuple[str, str], ClawAutomationRule] = {}
    for item in pending:
        pending_by_workspace[item.workspace_id] += 1
        pending_by_rule[(item.workspace_id, item.rule.rule_id)] = item.rule

    lookup_failed = set(getattr(discovery, "lookup_failed_workspaces", ()) or ())
    workspace_skipped = 0
    skipped_workspaces = set(getattr(discovery, "skipped_workspaces", ()) or ())
    for workspace_id, count in pending_by_workspace.items():
        # The discovery receipt names a failed lookup in BOTH lists; the failed
        # lookup is a verification failure, never an owner withdrawal.
        if workspace_id in lookup_failed:
            reasons[_resolve_workspace_owner_reason(
                workspace_id,
                lookup_failed=lookup_failed,
                identity_recorder=identity_recorder,
            )] += count
            skipped += count
            workspace_skipped += count
        elif workspace_id in skipped_workspaces:
            reasons[_OWNER_WITHDRAWN] += count
            skipped += count
            workspace_skipped += count

    triggers_created = 0
    for trigger_receipt in getattr(discovery, "triggered_receipts", ()) or ():
        triggers_created += int(getattr(trigger_receipt, "due_count", 0) or 0)

    for execution in getattr(receipt, "executions", ()) or ():
        workspace_id = getattr(execution, "workspace_id", "")
        for run_id in getattr(execution, "execution_claimed_run_ids", ()) or ():
            row = await _maybe_await(store.get_run(run_id, workspace_id))
            status = str(getattr(getattr(row, "status", None), "value", getattr(row, "status", "")))
            if status.upper() == "COMPLETED":
                executed += 1
            else:
                failed += 1
        grade_refused = set(
            getattr(execution, "grade_refused_run_ids", ()) or ()
        )
        grade_reasons = getattr(grade_recorder, "refusals", {}) or {}
        for run_id in getattr(execution, "failed_before_dispatch_run_ids", ()) or ():
            if run_id in grade_refused:
                # The owner was resolved; the run was refused because that owner's
                # current grade could not be granted. Its own reason is counted
                # here and never borrows another rule's owner failure.
                reason = grade_reasons.get(run_id)
                reasons[reason if isinstance(reason, str) else REFUSAL_GRADE_UNREADABLE] += 1
                skipped += 1
                continue
            # The reason belongs to THIS run's rule: one rule without an owner
            # reference must never relabel another rule's failed verification.
            row = await _maybe_await(store.get_run(run_id, workspace_id))
            run_rule = pending_by_rule.get(
                (workspace_id, str(getattr(row, "rule_id", "") or "")),
            )
            if run_rule is not None and run_rule.owner_ref is None:
                reasons[_OWNER_REFERENCE_MISSING] += 1
            else:
                reasons[
                    owner_recorder.pop_failure(_OWNER_VERIFICATION_FAILED)
                ] += 1
            skipped += 1
        # Rows ended without a dispatch: an unapproved owner is not retried, and a
        # missed occurrence older than a later run of the same rule is skipped.
        for run_id in getattr(execution, "membership_refused_run_ids", ()) or ():
            if run_id in set(getattr(execution, "terminal_run_ids", ()) or ()):
                reasons[REFUSAL_NOT_APPROVED] += 1
                skipped += 1
        for run_id in getattr(execution, "stale_skipped_run_ids", ()) or ():
            if run_id in set(getattr(execution, "terminal_run_ids", ()) or ()):
                reasons[_REASON_STALE_SKIPPED] += 1
                skipped += 1

    deferred = 0
    for execution in getattr(receipt, "executions", ()) or ():
        deferred += len(getattr(execution, "deferred_run_ids", ()) or ())
    if deferred > 0:
        reasons[_REASON_BUDGET_DEFERRED] += deferred

    unassigned = len(pending) - triggers_created - workspace_skipped
    if unassigned > 0:
        # A due rule that reached neither a trigger receipt nor a workspace
        # skip is never silently called an owner withdrawal.
        reasons[_REASON_UNASSIGNED_SKIP] += unassigned
        skipped += unassigned
    return executed, skipped, failed, deferred, reasons


async def run_scheduled_automation_tick(
    env: Mapping[str, Any],
    *,
    now: datetime | None = None,
    adapter: Any | None = None,
    adapter_factory: Callable[[], tuple[Any | None, str | None]] | None = None,
    identity_authority: Any | None = None,
    database: Any | None = None,
) -> LocalAutomationOutcome:
    """Run one tick against the local SQLite store and existing composition."""

    observed_at = _observed_minute(now)
    connection: sqlite3.Connection | None = None
    if database is None:
        data_dir = binding_value(env, "PADIEM_CHAT_LOCAL_DATA_DIR")
        try:
            connection, open_refusal = _open_local_database(str(data_dir or ""))
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="local_scheduled_automation",
                stage="open_local_database", exc=exc,
            )
            return LocalAutomationOutcome.not_configured("local_data_unavailable")
        if connection is None:
            return LocalAutomationOutcome.not_configured(
                open_refusal or "local_data_unavailable"
            )
        db = SqliteD1(connection)
    else:
        db = database

    try:
        store = D1ClawAutomationStore(db)
        try:
            # A tick that holds the runner's lock may end a run an earlier
            # process left RUNNING; a cleanup failure never blocks the tick.
            await _finalize_abandoned_runs(
                env, store, db, observed_at, identity_authority,
            )
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="local_scheduled_automation",
                stage="finalize_abandoned_runs", exc=exc,
            )
        pending, skipped_reasons, enabled_count, not_due_count = (
            await _scan_due_candidates(store, observed_at)
        )
        if enabled_count == 0:
            return LocalAutomationOutcome.idle("no_enabled_rules")
        if not pending:
            # Nothing to execute at this minute: not-due rules are not skips and
            # the tick never claims RAN without a due rule.
            _log_reasons(_with_not_due(skipped_reasons, not_due_count))
            return LocalAutomationOutcome.idle("nothing_due")

        resolved_adapter = adapter
        if resolved_adapter is None:
            config, diagnostic = local_p01_engine_config_from_env(dict(env))
            if config is None:
                return LocalAutomationOutcome.not_configured(
                    diagnostic or LOCAL_P01_UNBOUND_DIAGNOSTIC
                )
            if adapter_factory is None:
                return LocalAutomationOutcome.not_configured(
                    LOCAL_P01_UNBOUND_DIAGNOSTIC
                )
            built_adapter, diagnostic = adapter_factory()
            if built_adapter is None:
                return LocalAutomationOutcome.not_configured(
                    diagnostic or LOCAL_P01_UNBOUND_DIAGNOSTIC
                )
            resolved_adapter = built_adapter

        resolved_identity = identity_authority
        if resolved_identity is None:
            resolved_identity, identity_error = _build_identity(env)
            if resolved_identity is None:
                return LocalAutomationOutcome.not_configured(
                    identity_error or "identity_rpc_unbound"
                )

        await _read_tier_order_once(env)
        # 등급은 예약을 만들 때가 아니라 실행 직전에, 그 예약 주인의 지금 회원
        # 정보로 정한다(웹 질문과 같은 판정 함수). 판정자를 만들지 못하면 어느
        # 예약도 시작하지 않고 이유만 남긴다.
        try:
            run_grade: Any = build_run_grade_authority(env, db)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="local_scheduled_automation",
                stage="run_grade_authority", exc=exc,
            )
            run_grade = _RefusingRunGrade()

        identity_recorder = _RecordingIdentityAuthority(resolved_identity)
        base_resolver = ClawAutomationOwnerResolver(
            owner_authority=resolved_identity,
            session_authority=resolved_identity,
            shadow_store=D1IdentityShadowStore(db),
            canonical_owner_authority=resolved_identity,
        )
        owner_recorder = _RecordingOwnerResolver(base_resolver)
        boundary = ClawAutomationTriggerBoundary(ClawAutomationTickRuntime(store))
        discovery = compose_canonical_due_workspace_discovery(
            automation_store=store,
            control_plane_identity_authority=identity_recorder,
            trigger_boundary=boundary,
        )
        history_store = D1HistoryStore(db)
        push_store, push_sender, push_scope = _push_delivery_parts(env, db)
        receipt = await compose_scheduled_automation_execution(
            discovery=discovery,
            boundary=boundary,
            store=store,
            adapter=resolved_adapter,
            owner_resolver=owner_recorder,
            history_store=history_store,
            push_store=push_store,
            push_sender=push_sender,
            push_scope=push_scope,
            run_grade=run_grade,
            now=observed_at,
            budget=_tick_budget(env),
        )
        executed, skipped, failed, deferred, reasons = await _summarize_receipt(
            receipt,
            store,
            pending,
            skipped_reasons,
            owner_recorder,
            identity_recorder,
            grade_recorder=run_grade,
        )
        _log_reasons(_with_not_due(reasons, not_due_count))
        return LocalAutomationOutcome(
            state=_RAN, executed=executed, skipped=skipped, failed=failed,
            deferred=deferred,
        )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="local_scheduled_automation",
            stage="run_tick", exc=exc,
        )
        return LocalAutomationOutcome.failed_tick("automation_tick_failed")
    finally:
        if connection is not None:
            connection.close()


def _series_outcome(outcomes: list[LocalAutomationOutcome]) -> LocalAutomationOutcome:
    """One status line for every minute this process observed."""

    for outcome in outcomes:
        if outcome.state == _FAILED:
            return LocalAutomationOutcome.failed_tick(
                outcome.reason or "automation_tick_failed"
            )
    for outcome in outcomes:
        if outcome.state == _NOT_CONFIGURED:
            return LocalAutomationOutcome.not_configured(
                outcome.reason or "not_configured"
            )
    ran = [outcome for outcome in outcomes if outcome.state == _RAN]
    if ran:
        return LocalAutomationOutcome(
            state=_RAN,
            executed=sum(outcome.executed for outcome in ran),
            skipped=sum(outcome.skipped for outcome in ran),
            failed=sum(outcome.failed for outcome in ran),
            deferred=sum(outcome.deferred for outcome in outcomes),
        )
    for outcome in outcomes:
        if outcome.state == _IDLE and outcome.reason == "nothing_due":
            return LocalAutomationOutcome.idle("nothing_due")
    if outcomes:
        return outcomes[-1]
    return LocalAutomationOutcome.idle("no_enabled_rules")


async def run_scheduled_automation_tick_series(
    env: Mapping[str, Any],
    *,
    started_at: datetime | None = None,
    clock: Callable[[], datetime] | None = None,
    adapter: Any | None = None,
    adapter_factory: Callable[[], tuple[Any | None, str | None]] | None = None,
    identity_authority: Any | None = None,
    database: Any | None = None,
) -> LocalAutomationOutcome:
    """Run every minute this process observed while it was running.

    The first observed minute is ``started_at`` (or the clock when the caller
    did not pass one), truncated to the minute. Minutes before it — the time
    the host was down — are never replayed. A round that takes minutes does not
    lose the minutes it ran through: each whole minute after the last observed
    one is queued in order and evaluated after the round finishes, one round
    per minute, with the existing occurrence_key dedup still deciding whether a
    run already exists. The series ends as soon as a round finishes before the
    next minute; the service's own start timeout bounds how long it may run.
    """

    active_clock = clock if clock is not None else lambda: datetime.now(timezone.utc)
    first = _observed_minute(
        started_at if started_at is not None else active_clock()
    )
    minutes: list[datetime] = [first]
    outcomes: list[LocalAutomationOutcome] = []
    budget = _tick_budget(env)
    unstarted_minutes = 0
    index = 0
    while index < len(minutes):
        if index > 0 and budget is not None and not budget():
            # Too little process time is left to finish one rule: the queued
            # minutes after this one are counted, not started.
            unstarted_minutes += len(minutes) - index
            break
        minute = minutes[index]
        index += 1
        outcomes.append(
            await run_scheduled_automation_tick(
                env,
                now=minute,
                adapter=adapter,
                adapter_factory=adapter_factory,
                identity_authority=identity_authority,
                database=database,
            )
        )
        current = _observed_minute(active_clock())
        last = minutes[-1]
        while last < current:
            last = last + timedelta(minutes=1)
            minutes.append(last)
    outcome = _series_outcome(outcomes)
    if unstarted_minutes:
        outcome = replace(outcome, deferred=outcome.deferred + unstarted_minutes)
    return outcome


def run_scheduled_automation_tick_sync(
    env: Mapping[str, Any],
    *,
    now: datetime | None = None,
    clock: Callable[[], datetime] | None = None,
    adapter_factory: Callable[[], tuple[Any | None, str | None]] | None = None,
) -> LocalAutomationOutcome:
    """Timer entry wrapper: the observed minutes on a fresh loop for the CLI."""

    return asyncio.run(
        run_scheduled_automation_tick_series(
            env, started_at=now, clock=clock, adapter_factory=adapter_factory,
        )
    )


__all__ = [
    "LocalAutomationOutcome",
    "local_data_dir_configured",
    "observed_minute_from_env",
    "run_scheduled_automation_tick",
    "run_scheduled_automation_tick_series",
    "run_scheduled_automation_tick_sync",
]
