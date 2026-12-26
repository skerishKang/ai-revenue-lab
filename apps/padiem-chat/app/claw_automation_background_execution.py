"""#2833 S2F5B — recovery-safe PENDING occurrence execution composition.

COMPOSITION BOUNDARY ONLY. Every authority this lane needs already exists on
main; this module composes them, and the only new seam is the store's
conditional execution claim (``ClawAutomationStore.claim_execution``).

Canonical path:

```text
trusted ClawAutomationTrigger
        |
        v  existing ClawAutomationTriggerBoundary.handle()      (#2894)
existing durable tick / existing occurrence_key dedup            (#2940)
        |
        +--> newly created PENDING rows
        |
        +--> bounded recovery scan of EXISTING PENDING rows in the same workspace
                 (current rule + enablement + membership validity + the existing
                  occurrence-derived sched_run_<digest> identity)
        |
        v  existing ClawAutomationOwnerResolver.resolve_owner()
        |
        v  existing-store atomic PENDING -> RUNNING execution claim
        |
        v  existing execute_and_project_scheduled_occurrence()   (#2915/#2922)
        |
        v  existing project_terminal_scheduled_run_to_history()  (#2927,
        v    linked to the automation's own conversation — 대표 결정 2026-11-07)
```

Why the claim exists. After #2940 a durable tick can claim a ``PENDING`` row and
the process can die before executing it. The next trigger deduplicates that
occurrence, so a composition that executes only ``created_run_ids`` would strand
the row forever; blindly re-running a ``RUNNING`` row would duplicate P01 side
effects. The claim resolves both: exactly one caller turns ``PENDING`` into
``RUNNING``, and ``RUNNING``/``COMPLETED``/``FAILED``/``CANCELLED`` are never
dispatched again.

Invariants pinned here:

* ``PENDING_RECOVERY=YES`` — stranded ``PENDING`` rows in the trigger's own
  workspace are recovered, bounded by an explicit per-trigger maximum that is
  reported in the receipt. No other workspace is enumerated, no catch-up
  occurrence is created, and no future row is executed.
* ``AT_MOST_ONE_EXECUTION_CLAIM=YES`` — the claim is the existing scheduled-run
  row and status column. No new lock table, claim token, lease row, dedup key or
  run id is introduced, and the composition mints no sandbox lease.
* ``RUNNING_REDISPATCH=0`` / ``TERMINAL_P01_REDISPATCH=0`` — a ``RUNNING`` row is
  reported as bounded unresolved work and is deliberately NOT reconciled in this
  slice: a stuck row is preferred over duplicated external side effects. A
  terminal row is only ever retried through the existing projections.
* ``SECOND_*_AUTHORITY=0`` — scheduler, run id, dedup, owner, P01, history,
  session and Task/Alert authority all stay with their existing owners. This
  module constructs no Engine client, model router, provider transport, runner
  or record shape.
* OWNER IS RESOLVED, NEVER INFERRED — the rule's ``owner_ref`` is opaque
  provenance only. It is resolved through the existing owner authority, and a
  missing, foreign, expired or mismatched owner/session fails closed before the
  claim and before any dispatch. No client/browser identity enters this path.
* A DISPATCHABLE-BUT-UNAUTHORIZED ROW STAYS ``PENDING``. Because the owner check
  precedes the claim, a row whose owner cannot be resolved is never claimed and is
  never terminalized by this module. It is reported in
  ``failed_before_dispatch_run_ids`` on every trigger and remains recoverable once
  the owner authority can resolve it. Fabricating a terminal state for it would
  require a terminalization authority this slice deliberately does not create.
* EXTERNAL_SEND=0 / PROVIDER_CALLS=0 / CONNECTOR_WRITE=0 / REAL_SANDBOX_ALLOCATIONS=0
  / PRODUCTION_SCHEDULER_ACTIVATION=0 / PRODUCTION_MUTATION=0 — no path in this
  module can raise any of them. Actual cloud cron registration and Production
  scheduler activation are NOT part of this slice.
* TWO ENDINGS WITHOUT A DISPATCH. A row whose owner's membership is not approved
  is ended as FAILED with a plain-language reason (never retried, so a re-approval
  does not run old occurrences), and a PENDING row older than a later occurrence
  of the same rule is ended as FAILED for being missed. Both go through the
  terminal bridge's one write call site, stay unclaimed, reach the run history
  every time, and send no device notification. A transient grade read failure
  still leaves the row PENDING for the next minute.
* A projection-authority failure propagates unchanged. This composition never
  swallows an authority error and never reports an unexecuted dispatch as done.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

from kagent.claw_automation import (
    ClawAutomationOutput,
    ClawAutomationRule,
    ClawAutomationRuleAuthority,
    ClawScheduledRun,
    ClawScheduledRunStatus,
    ContractError,
    _aware_utc,
    _derived_occurrence_id,
    _safe_id,
    classify_rule_background_authority,
    select_automation_rule_membership,
)
from kagent.claw_automation_trigger import (
    ClawAutomationTrigger,
    ClawAutomationTriggerBoundary,
    ClawAutomationTriggerReceipt,
)
from kagent.contracts import SandboxLease
from kagent.workspace_visibility import TrustedWorkspaceMembershipProjection

from .claw_automation_execution_bridge import P01ExecutionPort
from .claw_automation_history_bridge import project_terminal_scheduled_run_to_history
from .claw_automation_owner_resolution import (
    ClawAutomationOwnerResolver,
    ResolvedAutomationOwner,
)
from .claw_automation_push_notification import (
    CONVERSATION_LINK_PATH,
    notify_terminal_run,
)
from .claw_automation_terminal_outcome_bridge import (
    MEMBERSHIP_REFUSED_RESULT_MESSAGE,
    STALE_SKIPPED_RESULT_MESSAGE,
    execute_and_project_scheduled_occurrence,
    finalize_unexecuted_scheduled_run,
)
from .history import HistoryStore

__all__ = [
    "BackgroundExecutionCompositionError",
    "BackgroundExecutionReceipt",
    "BackgroundExecutionStore",
    "compose_background_execution",
    "project_ended_scheduled_run",
]

# Fail closed on status evolution: only statuses explicitly classified as
# terminal may be treated as "never dispatched again". A new enum member is
# rejected until this allow-list and its contract test are deliberately updated.
_TERMINAL_STATUSES = frozenset(
    {
        ClawScheduledRunStatus.COMPLETED,
        ClawScheduledRunStatus.FAILED,
        ClawScheduledRunStatus.CANCELLED,
    }
)

# One trigger may recover at most this many stranded rows by default. The bound
# is explicit so a single trigger can never drain an unbounded backlog, and it is
# reported in the receipt rather than being an invisible constant.
_DEFAULT_RECOVERY_BOUND = 8
_MAX_RECOVERY_BOUND = 64

_ID_TUPLE_FIELDS = (
    "newly_claimed_run_ids",
    "recovered_pending_run_ids",
    "execution_claimed_run_ids",
    "terminal_run_ids",
    "projection_only_run_ids",
    "running_unresolved_run_ids",
    "failed_before_dispatch_run_ids",
    "dispatch_failed_run_ids",
    "deferred_run_ids",
    "grade_refused_run_ids",
    "membership_refused_run_ids",
    "stale_skipped_run_ids",
)


class BackgroundExecutionCompositionError(RuntimeError):
    """Fail-closed refusal raised before any dispatch attempt."""


class BackgroundExecutionStore(Protocol):
    """The existing automation-store surface this composition consumes.

    Every method here already belongs to ``ClawAutomationStore``; this Protocol
    only names the subset the composition needs, so a store that cannot serve it
    fails closed early instead of halfway through a trigger.

    ONE port, two durable homes. A method may answer synchronously (the durable
    SQLite reference store and the in-memory store) or through an awaitable (a
    D1-backed Worker store, where the binding is only reachable through awaited
    statements). This composition resolves either shape with ``_call`` instead of
    forcing a synchronous adapter over an async binding, so neither store has to
    lie about its runtime and no second port is introduced.
    """

    def list_runs(self, workspace_id: str) -> list[ClawScheduledRun]: ...

    def get_run(
        self, run_id: str, workspace_id: str
    ) -> ClawScheduledRun | None: ...

    def get_rule(
        self, rule_id: str, workspace_id: str
    ) -> ClawAutomationRule | None: ...

    def claim_execution(
        self,
        *,
        run_id: str,
        workspace_id: str,
        rule_id: str,
        scheduled_time: datetime,
    ) -> ClawScheduledRun | None: ...

    def update_run_projection(
        self,
        *,
        run_id: str,
        workspace_id: str,
        rule_id: str,
        scheduled_time: datetime,
        status: ClawScheduledRunStatus,
        completed_at: datetime | None = None,
        error_message: str | None = None,
        output: ClawAutomationOutput | None = None,
    ) -> ClawScheduledRun: ...


def _execution_instant(completed_at: datetime | None, clock: Callable[[], datetime] | None) -> datetime:
    value = completed_at if completed_at is not None else (clock or _utc_now)()
    if value.tzinfo is None or value.utcoffset() is None:
        raise BackgroundExecutionCompositionError("completed_at must be timezone-aware")
    return value.astimezone(timezone.utc)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class BackgroundExecutionReceipt:
    """Bounded, non-secret evidence for exactly one composed trigger.

    Counts and canonical run ids only: no output body, no provider payload, no
    credential material, no tenant/subject id, no owner internals and no tool
    arguments. It answers only "what did this trigger claim, execute and
    project", never "what did the run produce".
    """

    workspace_id: str
    trigger_id: str
    observed_at: datetime
    recovery_bound: int
    newly_claimed_run_ids: tuple[str, ...]
    recovered_pending_run_ids: tuple[str, ...]
    execution_claimed_run_ids: tuple[str, ...]
    terminal_run_ids: tuple[str, ...]
    projection_only_run_ids: tuple[str, ...]
    running_unresolved_run_ids: tuple[str, ...]
    failed_before_dispatch_run_ids: tuple[str, ...]
    # Additive to the slice's pinned receipt list. A P01 dispatch that raised has
    # already been terminalized by the existing terminal bridge, so it must not be
    # reported as a successful terminal row; this field is the truthful bucket for
    # it. It stays bounded to ids and counts like every other field.
    dispatch_failed_run_ids: tuple[str, ...]
    # Rows this trigger left PENDING on purpose because the process budget that
    # remained was too small to finish one rule. They stay claimable by the next
    # tick's PENDING recovery scan; nothing was executed, failed or skipped.
    deferred_run_ids: tuple[str, ...] = ()
    # Rows refused before the claim because the owner's current execution grade
    # could not be granted (not approved, unreadable, or no route for the grade).
    # They are a subset of failed_before_dispatch_run_ids and stay PENDING.
    grade_refused_run_ids: tuple[str, ...] = ()
    # Rows ended as FAILED without a dispatch: the owner's membership is not
    # approved (it is not retried), or a later run of the same rule already
    # exists (a missed occurrence is skipped, never replayed). Both are subsets
    # of terminal_run_ids; neither is ever claimed or dispatched.
    membership_refused_run_ids: tuple[str, ...] = ()
    stale_skipped_run_ids: tuple[str, ...] = ()
    # #2995: True when the trigger receipt was precomputed by the SAME trusted
    # boundary (``ahandle``) and the boundary was therefore NOT re-run here.
    # Pure provenance evidence; it grants nothing and changes no accounting.
    trigger_receipt_precomputed: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "workspace_id", _safe_id(self.workspace_id, "workspace_id"))
        object.__setattr__(self, "trigger_id", _safe_id(self.trigger_id, "trigger_id"))
        object.__setattr__(self, "observed_at", _aware_utc(self.observed_at, "observed_at"))
        bound = self.recovery_bound
        if isinstance(bound, bool) or not isinstance(bound, int) or bound < 0:
            raise BackgroundExecutionCompositionError(
                "recovery_bound must be a non-negative integer"
            )
        for field_name in _ID_TUPLE_FIELDS:
            value = getattr(self, field_name)
            if not isinstance(value, tuple):
                raise BackgroundExecutionCompositionError(f"{field_name} must be a tuple")
            normalised = tuple(_safe_id(item, field_name) for item in value)
            object.__setattr__(self, field_name, normalised)
            if len(normalised) != len(set(normalised)):
                raise BackgroundExecutionCompositionError(
                    f"{field_name} must not contain duplicates"
                )
        if not set(self.dispatch_failed_run_ids) <= set(self.execution_claimed_run_ids):
            raise BackgroundExecutionCompositionError(
                "a dispatch failure requires a held execution claim"
            )
        if not set(self.projection_only_run_ids) <= set(self.terminal_run_ids):
            raise BackgroundExecutionCompositionError(
                "a projection-only retry requires a terminal scheduled row"
            )
        if not set(self.grade_refused_run_ids) <= set(self.failed_before_dispatch_run_ids):
            raise BackgroundExecutionCompositionError(
                "a grade refusal requires a row refused before dispatch"
            )
        for field_name in ("membership_refused_run_ids", "stale_skipped_run_ids"):
            if not set(getattr(self, field_name)) <= set(self.terminal_run_ids):
                raise BackgroundExecutionCompositionError(
                    "an undispached end requires a terminal scheduled row"
                )

    def safe_dict(self) -> dict[str, Any]:
        return {
            "workspace_id": self.workspace_id,
            "trigger_id": self.trigger_id,
            "observed_at": _iso(self.observed_at),
            "recovery_bound": self.recovery_bound,
            "newly_claimed_run_ids": list(self.newly_claimed_run_ids),
            "recovered_pending_run_ids": list(self.recovered_pending_run_ids),
            "execution_claimed_run_ids": list(self.execution_claimed_run_ids),
            "terminal_run_ids": list(self.terminal_run_ids),
            "projection_only_run_ids": list(self.projection_only_run_ids),
            "running_unresolved_run_ids": list(self.running_unresolved_run_ids),
            "failed_before_dispatch_run_ids": list(self.failed_before_dispatch_run_ids),
            "dispatch_failed_run_ids": list(self.dispatch_failed_run_ids),
            "deferred_run_ids": list(self.deferred_run_ids),
            "grade_refused_run_ids": list(self.grade_refused_run_ids),
            "membership_refused_run_ids": list(self.membership_refused_run_ids),
            "stale_skipped_run_ids": list(self.stale_skipped_run_ids),
            "trigger_receipt_precomputed": self.trigger_receipt_precomputed,
            # Side-effect locks for this slice. They are constants, not claims: the
            # composition has no path that could raise them.
            "provider_calls": 0,
            "external_sends": 0,
            "connector_writes": 0,
            "real_sandbox_allocations": 0,
            "second_scheduler_authority": 0,
            "second_run_id": 0,
            "second_dedup_authority": 0,
            "second_owner_authority": 0,
            "legacy_rule_background_execution": 0,
            "second_p01_authority": 0,
            "second_history_store": 0,
            "second_session_authority": 0,
            "running_auto_redispatch": 0,
            "terminal_p01_redispatch": 0,
            "production_scheduler_activation": 0,
            "production_mutation": 0,
            "client_asserted_authority": False,
        }


def _require_trigger(trigger: object) -> ClawAutomationTrigger:
    if not isinstance(trigger, ClawAutomationTrigger):
        raise BackgroundExecutionCompositionError(
            "compose_background_execution accepts a ClawAutomationTrigger only"
        )
    return trigger


def _require_boundary(boundary: object) -> ClawAutomationTriggerBoundary:
    if not isinstance(boundary, ClawAutomationTriggerBoundary):
        raise BackgroundExecutionCompositionError(
            "the existing trusted trigger boundary is required; "
            "no scheduler authority is created here"
        )
    return boundary


def _require_precomputed_receipt(
    receipt: object, trigger: ClawAutomationTrigger
) -> ClawAutomationTriggerReceipt:
    """Admit a precomputed trigger receipt only if it provably matches (#2995).

    The receipt must be the exact type the trusted boundary returns and must
    describe this exact trigger -- source, correlation, workspace and observation
    instant -- so a caller cannot hand in another trigger's claims, another
    delivery's receipt or a foreign instant. Because supplying the receipt skips
    the boundary call, the trigger's trusted membership must also still cover the
    same observed instant before any claimed row can be consumed.
    The receipt class itself already validates ids, counts and duplicate-free
    run ids. Skipping the boundary never skips the tick that produced the rows:
    those rows can only exist because that boundary run claimed them, and the
    execution claim below keeps re-execution impossible either way.
    """

    if not isinstance(receipt, ClawAutomationTriggerReceipt):
        raise BackgroundExecutionCompositionError(
            "a precomputed trigger receipt must be a ClawAutomationTriggerReceipt"
        )
    if receipt.trigger_id != trigger.trigger_id:
        raise BackgroundExecutionCompositionError(
            "precomputed trigger receipt does not match the trigger source"
        )
    if receipt.correlation_id != trigger.correlation_id:
        raise BackgroundExecutionCompositionError(
            "precomputed trigger receipt does not match the trigger correlation"
        )
    if receipt.workspace_id != trigger.workspace_id:
        raise BackgroundExecutionCompositionError(
            "precomputed trigger receipt does not cover the trigger workspace"
        )
    if receipt.observed_at != trigger.observed_at:
        raise BackgroundExecutionCompositionError(
            "precomputed trigger receipt does not match the trigger instant"
        )
    if not any(
        membership.valid_at(trigger.observed_at)
        for membership in trigger.memberships
    ):
        raise BackgroundExecutionCompositionError(
            "precomputed trigger receipt requires membership active at the trigger instant"
        )
    return receipt


def _bounded_recovery_bound(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise BackgroundExecutionCompositionError("recovery_bound must be an integer")
    if value < 0 or value > _MAX_RECOVERY_BOUND:
        raise BackgroundExecutionCompositionError(
            f"recovery_bound must be between 0 and {_MAX_RECOVERY_BOUND}"
        )
    return value


async def _call(value: Any) -> Any:
    """Resolve one store result whether the store is sync or awaitable.

    The durable reference stores answer synchronously, while a D1-backed Worker
    store can only answer through awaited statements. Resolving both here keeps
    ONE store contract and lets either implementation be injected. It never
    wraps a coroutine in ``asyncio.run`` and never blocks the event loop.
    """

    return await value if inspect.isawaitable(value) else value


async def _rows_for_ids(
    *,
    store: BackgroundExecutionStore,
    run_ids: tuple[str, ...],
    workspace_id: str,
) -> list[ClawScheduledRun]:
    """Resolve the rows the trusted tick just claimed, or fail closed.

    A claimed occurrence the store cannot resolve is an authority violation, not
    a skip: the tick and this composition share one store, so a missing row means
    the composition is looking at the wrong authority.
    """

    rows: list[ClawScheduledRun] = []
    for run_id in run_ids:
        row = await _call(store.get_run(run_id, workspace_id))
        if row is None or row.workspace_id != workspace_id:
            raise BackgroundExecutionCompositionError(
                "the trusted tick claimed a run the automation store cannot resolve"
            )
        rows.append(row)
    return rows


async def _recoverable_pending_rows(
    *,
    store: BackgroundExecutionStore,
    workspace_id: str,
    observed_at: datetime,
    memberships: tuple[TrustedWorkspaceMembershipProjection, ...],
    exclude: frozenset[str],
    bound: int,
) -> list[ClawScheduledRun]:
    """Bounded scan for PENDING rows stranded by an interrupted earlier trigger.

    Reuses the existing ``list_runs(workspace_id)`` read surface and filters only
    rows that are still legitimately executable now: same workspace, not already
    claimed by this trigger, not in the future, backed by a current enabled rule
    with the same identity and matching per-rule membership projection, and still
    carrying the existing occurrence-derived ``sched_run_<digest>`` identity.

    Membership is evaluated at the observed instant only, deliberately: each
    projection is a bounded authorization for one canonical subject, and a row
    stranded longer ago than one projection lifetime would otherwise be
    unrecoverable by construction. The row's own occurrence instant was
    authorized by the tick that originally claimed it; this scan adds no second
    membership rule.

    Rows failing any filter are left exactly as they are: this scan never repairs,
    re-claims, re-schedules or terminalizes anything.
    """

    candidates: list[ClawScheduledRun] = []
    for run in await _call(store.list_runs(workspace_id)):
        if run.status is not ClawScheduledRunStatus.PENDING:
            continue
        if run.workspace_id != workspace_id or run.run_id in exclude:
            continue
        if run.scheduled_time > observed_at:
            continue
        rule = await _call(store.get_rule(run.rule_id, workspace_id))
        if rule is None:
            continue
        if rule.workspace_id != workspace_id or rule.rule_id != run.rule_id:
            continue
        if not rule.enabled:
            continue
        membership = select_automation_rule_membership(rule, memberships)
        if membership is None or not membership.valid_at(observed_at):
            continue
        expected = _derived_occurrence_id(
            "sched_run", workspace_id, run.rule_id, run.scheduled_time
        )
        if run.run_id != expected:
            continue
        candidates.append(run)
    candidates.sort(key=lambda run: (run.scheduled_time, run.run_id))
    return candidates[:bound]


async def _current_enabled_rule(
    *,
    store: BackgroundExecutionStore,
    run: ClawScheduledRun,
    workspace_id: str,
) -> ClawAutomationRule | None:
    """Re-read the rule immediately before dispatch, or refuse the candidate."""

    rule = await _call(store.get_rule(run.rule_id, workspace_id))
    if rule is None:
        return None
    if rule.workspace_id != workspace_id or rule.rule_id != run.rule_id:
        return None
    if not rule.enabled:
        return None
    return rule


async def _resolve_owner_or_none(
    *,
    resolver: ClawAutomationOwnerResolver,
    rule: ClawAutomationRule,
    workspace_id: str,
    observed_at: datetime,
) -> ResolvedAutomationOwner | None:
    """Resolve the rule's owner from canonical facts, or fail closed.

    ``owner_ref`` grants no execution authority by itself. Since #3247 the
    composition supplies the rule's server-persisted ``canonical_subject_id``
    alongside the workspace, so the resolver derives identity exclusively from
    canonical rule facts and the private Control Plane: exact active
    role-bearing tenant membership, the B62 product-user reverse link and the
    current B54 canonical session. A missing owner_ref, subject or session --
    and an unavailable authority -- all collapse into one non-disclosing
    refusal, so this path never becomes an oracle for another tenant's owner
    state. Legacy rules (no canonical subject) never reach this call: the
    ``classify_rule_background_authority()`` gate above refuses them first.
    """

    if not callable(getattr(resolver, "resolve_owner", None)):
        raise BackgroundExecutionCompositionError(
            "owner resolution authority is unavailable; "
            "no execution may proceed without it"
        )
    if rule.owner_ref is None:
        return None
    try:
        owner = await resolver.resolve_owner(
            owner_ref=rule.owner_ref,
            workspace_id=workspace_id,
            canonical_subject_id=rule.canonical_subject_id,
            now=observed_at,
        )
    except Exception:
        return None
    if not isinstance(owner, ResolvedAutomationOwner):
        return None
    if owner.workspace_id != workspace_id:
        return None
    return owner


def _automation_result_message_text(
    rule: ClawAutomationRule, scheduled_run: ClawScheduledRun
) -> str:
    """대표 결정(2026-11-07): the terminal result lands in the automation's own
    conversation as one truthful, bounded message. The notification stays a
    fixed short wording; this message is where the detail lives."""

    status = scheduled_run.status
    if status is ClawScheduledRunStatus.COMPLETED:
        output = scheduled_run.output
        if output is not None and isinstance(getattr(output, "content", None), str) \
                and output.content.strip():
            header = getattr(output, "title", None) or rule.name
            return f"{header}\n\n{output.content.strip()}"
        return f"[{rule.name}] 예약 작업이 완료되었습니다."
    if status is ClawScheduledRunStatus.FAILED:
        detail = str(getattr(scheduled_run, "error_message", "") or "").strip()
        base = f"[{rule.name}] 예약 작업이 완료되지 못했습니다."
        return base + ("\n\n" + detail if detail else "")
    return f"[{rule.name}] 예약 작업이 취소되었습니다."


async def _project_terminal_run(
    *,
    rule: ClawAutomationRule,
    scheduled_run: ClawScheduledRun,
    owner: ResolvedAutomationOwner,
    history_store: HistoryStore,
    push_store: Any | None = None,
    push_sender: Any | None = None,
    push_scope: str = "",
) -> None:
    """Reuse the existing terminal projections for one already-terminal row.

    대표 결정(2026-11-07): one automation owns one conversation. The first
    terminal projection creates it, every run of the same rule appends its
    result there as a message, and the run row links to that conversation.

    Run history first (now linked), then the idempotent result message, then
    Task/Alert — the projection stays additive and unchanged; the notification
    no longer waits for it: the terminal state alone decides, and the result
    message's own idempotency is what keeps one event to one device attempt.
    A push cannot change the record, cannot re-run the job and cannot raise
    into this lane.
    """

    conversation_id = await history_store.ensure_claw_automation_conversation(
        user_id=owner.product_user_id,
        rule_id=rule.rule_id,
        rule_name=rule.name,
    )
    await project_terminal_scheduled_run_to_history(
        rule=rule,
        scheduled_run=scheduled_run,
        owner=owner,
        store=history_store,
        conversation_id=conversation_id,
    )
    message_created = await history_store.append_step_result_message(
        user_id=owner.product_user_id,
        run_id=scheduled_run.run_id,
        message_id=scheduled_run.run_id + "_result",
        content=_automation_result_message_text(rule, scheduled_run),
    )
    if push_store is not None:
        # The status enum is a (str, Enum): str(member) is the qualified name on
        # this runtime, so the decision value must be the enum's own value.
        status_value = getattr(scheduled_run, "status", "")
        status_value = getattr(status_value, "value", status_value)
        await notify_terminal_run(
            push_store=push_store,
            push_sender=push_sender,
            workspace_id=owner.workspace_id,
            member_id=owner.member_id,
            scope=push_scope,
            run_status=str(status_value),
            created=message_created,
            conversation_url=CONVERSATION_LINK_PATH.format(
                conversation_id=conversation_id
            ),
        )


async def project_ended_scheduled_run(
    *,
    rule: ClawAutomationRule,
    scheduled_run: ClawScheduledRun,
    owner: ResolvedAutomationOwner,
    history_store: HistoryStore,
    push_store: Any | None = None,
    push_sender: Any | None = None,
    push_scope: str = "",
) -> None:
    """Public seam over the existing terminal projections for an ended row.

    Used by the interrupted-run cleanup, which ends a RUNNING row elsewhere and
    then needs the same run history, result message and notification a failed
    run gets. It is the same projection the normal failed path calls.
    """

    await _project_terminal_run(
        rule=rule,
        scheduled_run=scheduled_run,
        owner=owner,
        history_store=history_store,
        push_store=push_store,
        push_sender=push_sender,
        push_scope=push_scope,
    )


async def _latest_run_by_rule(
    store: BackgroundExecutionStore, workspace_id: str,
) -> dict[str, datetime]:
    """The newest scheduled occurrence each rule already has.

    A PENDING row older than that is a missed occurrence: it is ended as skipped
    instead of being replayed, so a long stop never runs a backlog in a row. The
    bound is the rule's own newest occurrence, never a new count.
    """

    latest: dict[str, datetime] = {}
    for stored_run in await _call(store.list_runs(workspace_id)):
        rule_id = getattr(stored_run, "rule_id", None)
        moment = getattr(stored_run, "scheduled_time", None)
        if not isinstance(rule_id, str) or not isinstance(moment, datetime):
            continue
        if rule_id not in latest or moment > latest[rule_id]:
            latest[rule_id] = moment
    return latest


async def _end_without_dispatch(
    *,
    store: BackgroundExecutionStore,
    rule: ClawAutomationRule,
    run: ClawScheduledRun,
    owner: ResolvedAutomationOwner,
    history_store: HistoryStore,
    push_scope: str,
    message: str,
    completed_at: datetime,
) -> bool:
    """End one PENDING row as FAILED with its reason and project it to history.

    Nothing is claimed or dispatched. The run history keeps the reason every
    time; no device notification is sent for an occurrence that never ran (the
    existing push device dedups one terminal event per run, not a streak of
    refused runs, so it would notify on every single one). Returns False when
    the row was no longer PENDING — another caller owns it now.
    """

    ended = await finalize_unexecuted_scheduled_run(
        store=store, rule=rule, scheduled_run=run,
        message=message, completed_at=completed_at,
    )
    if ended.scheduled_run.status is not ClawScheduledRunStatus.FAILED:
        return False
    await _project_terminal_run(
        rule=rule, scheduled_run=ended.scheduled_run, owner=owner,
        history_store=history_store, push_store=None, push_sender=None,
        push_scope=push_scope,
    )
    return True


async def compose_background_execution(
    *,
    trigger: ClawAutomationTrigger,
    boundary: ClawAutomationTriggerBoundary,
    store: BackgroundExecutionStore,
    adapter: P01ExecutionPort,
    owner_resolver: ClawAutomationOwnerResolver,
    history_store: HistoryStore,
    push_store: Any | None = None,
    push_sender: Any | None = None,
    push_scope: str = "",
    recovery_bound: int = _DEFAULT_RECOVERY_BOUND,
    lease: SandboxLease | None = None,
    product_tier: Any | None = None,
    central_route_model_id: str | None = None,
    completed_at: datetime | None = None,
    clock: Callable[[], datetime] | None = None,
    trigger_receipt: ClawAutomationTriggerReceipt | None = None,
    budget: Callable[[], bool] | None = None,
    run_grade: Callable[..., Any] | None = None,
) -> BackgroundExecutionReceipt:
    """Execute one trusted trigger through the existing chain, safely.

    The trigger is handled by the existing trusted boundary, so the existing
    durable tick remains the only occurrence claim and the existing
    ``occurrence_key`` remains the only dedup authority. This function then
    composes, for the newly claimed rows plus a bounded set of stranded PENDING
    rows in the same workspace: existing owner resolution, the existing-store
    execution claim, existing canonical P01 execution and the existing terminal
    projections.

    Per-candidate work is fail-closed and bounded. A candidate that cannot be
    dispatched (owner refusal, lost claim, unexpected store state) is recorded and
    the remaining candidates still run, so one poisoned row cannot stop a
    workspace's recovery. A P01 dispatch failure is recorded separately: the
    existing terminal bridge has already terminalized that row, and this function
    does not re-terminalize it, re-dispatch it, or report it as a success.

    ``lease`` is pass-through only. This composition never mints a sandbox lease,
    and when no already-authorized lease exists the existing P01 adapter keeps its
    own fail-closed rule.

    ``trigger_receipt`` (#2995) accepts a receipt the SAME trusted boundary has
    already produced (``ahandle`` on the async persistence seam). It must match
    this exact trigger's source, workspace and observation instant, and when it
    is supplied the boundary is NOT re-run -- the rows exist only because that
    receipt's tick claimed them, so an async discovery pass can compose
    execution without claiming occurrences twice. With ``None`` (the default)
    the behaviour is byte-identical to before.

    ``run_grade`` is the optional per-run execution-grade authority. It is
    awaited once per candidate with the resolved owner and answers either the
    binding for THAT row (``product_tier``, ``central_route_model_id``) or a
    refusal whose bounded ``reason`` leaves the row unclaimed. It replaces the
    trigger-wide ``product_tier`` / ``central_route_model_id`` scalars for that
    run only, so two rules of one workspace never share one grade; without it
    the scalars travel exactly as before.
    """

    checked_trigger = _require_trigger(trigger)
    checked_boundary = _require_boundary(boundary)
    bound = _bounded_recovery_bound(recovery_bound)

    workspace_id = checked_trigger.workspace_id
    observed_at = checked_trigger.observed_at
    memberships = checked_trigger.memberships
    if not memberships or not all(
        isinstance(item, TrustedWorkspaceMembershipProjection) for item in memberships
    ):
        raise BackgroundExecutionCompositionError(
            "trigger requires a trusted workspace membership projection"
        )
    if any(item.workspace_id != workspace_id for item in memberships):
        raise BackgroundExecutionCompositionError(
            "trigger membership projection does not cover the trigger workspace"
        )

    # 1. Existing trusted boundary -> existing durable tick -> existing dedup.
    #    #2995: a receipt precomputed by the SAME boundary (``ahandle``) may be
    #    supplied instead; it is validated against this exact trigger and the
    #    trigger is then NOT re-run, so async discovery and execution compose
    #    without a second claim of the same occurrences.
    if trigger_receipt is None:
        tick_receipt = checked_boundary.handle(checked_trigger)
    else:
        tick_receipt = _require_precomputed_receipt(
            trigger_receipt, checked_trigger
        )
    newly_claimed = tuple(tick_receipt.created_run_ids)
    candidates = await _rows_for_ids(
        store=store, run_ids=newly_claimed, workspace_id=workspace_id
    )

    # 2. Bounded recovery of PENDING rows stranded by an interrupted trigger.
    recovered = await _recoverable_pending_rows(
        store=store,
        workspace_id=workspace_id,
        observed_at=observed_at,
        memberships=memberships,
        exclude=frozenset(newly_claimed),
        bound=bound,
    )

    latest_by_rule = await _latest_run_by_rule(store, workspace_id)

    execution_claimed: list[str] = []
    terminal: list[str] = []
    projection_only: list[str] = []
    running_unresolved: list[str] = []
    failed_before_dispatch: list[str] = []
    dispatch_failed: list[str] = []
    grade_refused: list[str] = []
    membership_refused: list[str] = []
    stale_skipped: list[str] = []

    deferred: list[str] = []
    for run in (*candidates, *recovered):
        if budget is not None and not budget():
            # The process has too little time left to finish one rule: start
            # nothing new. The row stays PENDING and the next tick's recovery
            # scan claims it; this tick only records how many it left.
            deferred.append(run.run_id)
            continue
        rule = await _current_enabled_rule(
            store=store, run=run, workspace_id=workspace_id
        )
        if rule is None:
            # Filtered out by the scan, or the rule stopped being executable
            # between the scan and now. It is not a failure: nothing was claimed.
            continue
        if (
            classify_rule_background_authority(rule)
            is not ClawAutomationRuleAuthority.CANONICAL_BACKGROUND_ELIGIBLE
        ):
            failed_before_dispatch.append(run.run_id)
            continue
        rule_membership = select_automation_rule_membership(rule, memberships)
        if rule_membership is None or not rule_membership.valid_at(observed_at):
            failed_before_dispatch.append(run.run_id)
            continue
        owner = await _resolve_owner_or_none(
            resolver=owner_resolver,
            rule=rule,
            workspace_id=workspace_id,
            observed_at=observed_at,
        )
        if owner is None:
            failed_before_dispatch.append(run.run_id)
            continue

        latest = latest_by_rule.get(run.rule_id)
        if latest is not None and run.scheduled_time < latest:
            # A later run of this same rule already exists: this missed minute is
            # ended as skipped, never executed.
            if not await _end_without_dispatch(
                store=store, rule=rule, run=run, owner=owner, history_store=history_store,
                push_scope=push_scope, message=STALE_SKIPPED_RESULT_MESSAGE,
                completed_at=_execution_instant(completed_at, clock),
            ):
                running_unresolved.append(run.run_id)
                continue
            stale_skipped.append(run.run_id)
            terminal.append(run.run_id)
            continue

        run_product_tier = product_tier
        run_route_model = central_route_model_id
        if run_grade is not None:
            decision = await run_grade(run=run, owner=owner)
            reason = getattr(decision, "reason", None)
            if reason is not None and getattr(decision, "terminal", False) is True:
                # The owner's membership is not approved: nothing is dispatched and
                # the row is ended, so it neither accumulates nor runs later after
                # a re-approval.
                if not await _end_without_dispatch(
                    store=store, rule=rule, run=run, owner=owner, history_store=history_store,
                    push_scope=push_scope, message=MEMBERSHIP_REFUSED_RESULT_MESSAGE,
                    completed_at=_execution_instant(completed_at, clock),
                ):
                    running_unresolved.append(run.run_id)
                    continue
                membership_refused.append(run.run_id)
                terminal.append(run.run_id)
                continue
            if reason is not None:
                # A transient read failure: this row is not claimed and stays
                # PENDING for the next minute, and only this row is marked.
                grade_refused.append(run.run_id)
                failed_before_dispatch.append(run.run_id)
                continue
            run_product_tier = getattr(decision, "product_tier", None)
            run_route_model = getattr(decision, "central_route_model_id", None)

        try:
            claimed = await _call(
                store.claim_execution(
                    run_id=run.run_id,
                    workspace_id=workspace_id,
                    rule_id=run.rule_id,
                    scheduled_time=run.scheduled_time,
                )
            )
        except ContractError:
            failed_before_dispatch.append(run.run_id)
            continue

        if claimed is None:
            # NOT_CLAIMED: another caller owns this row, or it is already beyond
            # PENDING. Classify from the row itself, never by dispatching again.
            current = await _call(store.get_run(run.run_id, workspace_id))
            if current is None:
                failed_before_dispatch.append(run.run_id)
                continue
            if current.status is ClawScheduledRunStatus.RUNNING:
                running_unresolved.append(run.run_id)
                continue
            if current.status in _TERMINAL_STATUSES:
                projection_only.append(run.run_id)
                terminal.append(run.run_id)
                await _project_terminal_run(
                    rule=rule,
                    scheduled_run=current,
                    owner=owner,
                    history_store=history_store,
                        push_store=push_store,
                    push_sender=push_sender,
                    push_scope=push_scope,
                )
                continue
            failed_before_dispatch.append(run.run_id)
            continue

        execution_claimed.append(run.run_id)
        try:
            execution_kwargs: dict[str, Any] = {
                "rule": rule, "scheduled_run": claimed, "adapter": adapter,
                "store": store, "lease": lease, "product_tier": run_product_tier,
                "completed_at": completed_at, "clock": clock,
            }
            if run_route_model is not None:
                execution_kwargs["central_route_model_id"] = run_route_model
            projection = await execute_and_project_scheduled_occurrence(
                **execution_kwargs
            )
        except Exception:
            # Absorb a P01 execution exception only after the existing terminal
            # bridge has durably moved the row to a terminal state. A projection
            # or other authority failure can leave the row RUNNING (or otherwise
            # non-terminal); that error must propagate unchanged rather than be
            # mislabeled as a dispatch failure.
            current = await _call(store.get_run(run.run_id, workspace_id))
            if current is None or current.status not in _TERMINAL_STATUSES:
                raise
            dispatch_failed.append(run.run_id)
            terminal.append(run.run_id)
            await _project_terminal_run(
                rule=rule,
                scheduled_run=current,
                owner=owner,
                history_store=history_store,
                push_store=push_store,
                push_sender=push_sender,
                push_scope=push_scope,
            )
            continue

        terminal.append(run.run_id)
        await _project_terminal_run(
            rule=rule,
            scheduled_run=projection.scheduled_run,
            owner=owner,
            history_store=history_store,
                push_store=push_store,
            push_sender=push_sender,
            push_scope=push_scope,
        )

    return BackgroundExecutionReceipt(
        workspace_id=workspace_id,
        trigger_id=checked_trigger.trigger_id,
        observed_at=observed_at,
        recovery_bound=bound,
        newly_claimed_run_ids=newly_claimed,
        recovered_pending_run_ids=tuple(run.run_id for run in recovered),
        execution_claimed_run_ids=tuple(execution_claimed),
        terminal_run_ids=tuple(terminal),
        projection_only_run_ids=tuple(projection_only),
        running_unresolved_run_ids=tuple(running_unresolved),
        failed_before_dispatch_run_ids=tuple(failed_before_dispatch),
        dispatch_failed_run_ids=tuple(dispatch_failed),
        deferred_run_ids=tuple(deferred),
        grade_refused_run_ids=tuple(grade_refused),
        membership_refused_run_ids=tuple(membership_refused),
        stale_skipped_run_ids=tuple(stale_skipped),
        trigger_receipt_precomputed=trigger_receipt is not None,
    )
