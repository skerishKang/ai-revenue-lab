"""#10034 batch 33 — a failed rule/membership lookup is no longer "no rules".

Before: ``resolve_workspace_memberships`` and ``_resolve_memberships`` turned a
lookup failure into an empty answer, so the workspace was skipped exactly like a
workspace whose membership was revoked — the pass and the receipt could not tell
the two apart, and a truncated pass moved the continuation cursor past the failed
workspace for good.

Now: a lookup failure is logged and raised as ``DueWorkspaceMembershipLookupError``,
the pass retries that workspace once right away, and a workspace that still fails
is named in ``lookup_failed_workspaces`` (never executed this pass) with the
continuation anchored on it so the next pass retries it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_HERE = Path(__file__).resolve()
_CHAT = _HERE.parent.parent
_REPO = _CHAT.parent.parent
_KAGENT_SRC = _REPO / "apps" / "korean-ai-code-agent" / "src"
if (_KAGENT_SRC / "kagent" / "__init__.py").exists():
    sys.path.insert(0, str(_KAGENT_SRC))

from kagent.claw_automation import (  # noqa: E402
    ClawAutomationOutputType,
    ClawAutomationRule,
    ClawAutomationTarget,
    ClawAutomationTickRuntime,
    ClawScheduleExpression,
    ClawScheduleKind,
    InMemoryClawAutomationStore,
)
from kagent.claw_automation_trigger import ClawAutomationTriggerBoundary  # noqa: E402
from kagent.workspace_visibility import (  # noqa: E402
    TrustedWorkspaceMembershipProjection,
    WorkspaceRole,
)

from app import claw_automation_due_workspace_discovery as cdwd  # noqa: E402

NOW = datetime(2026, 9, 24, 3, 0, tzinfo=timezone.utc)
LOGGER_NAME = cdwd.__name__


class CursorPageStore:
    """The bounded, cursor-ordered candidate page the real store answers."""

    def __init__(self, workspaces: list[str]) -> None:
        self._workspaces = list(workspaces)
        self.calls: list[tuple[int, str | None]] = []

    def list_candidate_workspace_page(
        self, *, page_size: int, after_workspace_id: str | None = None
    ) -> list[str]:
        self.calls.append((page_size, after_workspace_id))
        rows = [
            workspace
            for workspace in self._workspaces
            if after_workspace_id is None or workspace > after_workspace_id
        ]
        return rows[:page_size]


class FlakyMembershipAuthority:
    """Proves membership it knows, and FAILS a chosen number of times."""

    def __init__(
        self,
        workspaces: list[str] | None = None,
        *,
        failures: dict[str, int] | None = None,
    ) -> None:
        self._workspaces = list(workspaces or [])
        self.failures = dict(failures or {})
        self.calls: list[str] = []

    def resolve_workspace_memberships(
        self, *, workspace_id: str, now: datetime
    ) -> tuple[TrustedWorkspaceMembershipProjection, ...]:
        self.calls.append(workspace_id)
        remaining = self.failures.get(workspace_id, 0)
        if remaining > 0:
            self.failures[workspace_id] = remaining - 1
            raise RuntimeError("synthetic lookup failure")
        if workspace_id not in self._workspaces:
            return ()
        return (
            TrustedWorkspaceMembershipProjection(
                membership_id=f"mem_{workspace_id}",
                workspace_id=workspace_id,
                principal_ref=f"prin_{workspace_id}",
                role=WorkspaceRole.OWNER,
                authority_ref="auth_test",
                issued_at=now - timedelta(minutes=5),
                expires_at=now + timedelta(hours=1),
            ),
        )


def _rule(workspace_id: str, rule_id: str) -> ClawAutomationRule:
    return ClawAutomationRule(
        rule_id=rule_id,
        workspace_id=workspace_id,
        name=f"rule {rule_id}",
        schedule=ClawScheduleExpression(
            kind=ClawScheduleKind.CRON, expression="* * * * *", timezone="UTC"
        ),
        target_source=ClawAutomationTarget.INBOX,
        output_type=ClawAutomationOutputType.REPORT,
        enabled=True,
        owner_ref=f"own_{workspace_id}",
    )


def _discovery(
    page_store: CursorPageStore, authority: Any, tick_store: Any
) -> cdwd.ClawAutomationDueWorkspaceDiscovery:
    return cdwd.ClawAutomationDueWorkspaceDiscovery(
        store=page_store,
        membership_authority=authority,
        trigger_boundary=ClawAutomationTriggerBoundary(
            ClawAutomationTickRuntime(tick_store)
        ),
    )


def _entries(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == LOGGER_NAME
    ]


def _setup(workspaces: list[str]) -> InMemoryClawAutomationStore:
    store = InMemoryClawAutomationStore()
    for index, workspace in enumerate(workspaces):
        store.save_rule(_rule(workspace, f"r_{index}"))
    return store


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


# --- success path stays exactly as it was ----------------------------------


def test_a_healthy_pass_authors_and_claims_as_before() -> None:
    store = _setup(["ws_a", "ws_b"])
    authority = FlakyMembershipAuthority(["ws_a", "ws_b"])
    receipt = _run(
        _discovery(
            CursorPageStore(["ws_a", "ws_b"]), authority, store
        ).discover_and_trigger(now=NOW, page_size=5)
    )

    assert receipt.discovered_workspaces == ("ws_a", "ws_b")
    assert receipt.authorized_workspaces == ("ws_a", "ws_b")
    assert receipt.skipped_workspaces == ()
    assert receipt.lookup_failed_workspaces == ()
    assert len(receipt.claimed_run_ids) == 2
    assert receipt.safe_dict()["lookup_failed_workspaces"] == []


# --- failure is distinguished from "no rules / not a member" ---------------


def test_rule_lookup_failure_raises_instead_of_answering_no_rules() -> None:
    def broken(workspace_id: str) -> Any:
        raise RuntimeError("synthetic rule read failure")

    authority = cdwd.CanonicalAutomationMembershipAuthority(
        rule_store=SimpleNamespace(list_rules=broken),
        control_plane_identity_authority=object(),
    )
    with pytest.raises(cdwd.DueWorkspaceMembershipLookupError):
        _run(
            authority.resolve_workspace_memberships(
                workspace_id="ws_a", now=NOW
            )
        )


def test_lookup_failure_is_named_apart_from_a_plain_skip() -> None:
    store = _setup(["ws_fail", "ws_not_a_member"])
    authority = FlakyMembershipAuthority(
        ["ws_fail"], failures={"ws_fail": 99}
    )
    receipt = _run(
        _discovery(
            CursorPageStore(["ws_fail", "ws_not_a_member"]), authority, store
        ).discover_and_trigger(now=NOW, page_size=5)
    )

    assert receipt.authorized_workspaces == ()
    # Both were skipped, but only one of them skipped because a lookup FAILED.
    assert receipt.skipped_workspaces == ("ws_fail", "ws_not_a_member")
    assert receipt.lookup_failed_workspaces == ("ws_fail",)
    assert store.list_runs("ws_fail") == []
    assert receipt.lookup_failed_workspaces == tuple(
        receipt.safe_dict()["lookup_failed_workspaces"]
    )


def test_a_deferred_workspace_leaves_a_record(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = _setup(["ws_fail"])
    authority = FlakyMembershipAuthority(["ws_fail"], failures={"ws_fail": 99})

    with caplog.at_level(logging.WARNING, logger=LOGGER_NAME):
        _run(
            _discovery(CursorPageStore(["ws_fail"]), authority, store)
            .discover_and_trigger(now=NOW, page_size=5)
        )

    entries = _entries(caplog)
    stages = [entry["stage"] for entry in entries]
    # Two failed attempts (each recorded where it failed) and the deferral.
    assert stages == [
        "workspace_memberships_resolve",
        "workspace_memberships_resolve",
        "workspace_lookup_deferred",
    ]
    assert all(entry["event"] == "claw_automation_due_workspace_discovery" for entry in entries)
    assert set(entries[-1]) == {"event", "stage", "exception", "at"}


# --- the retry path: same pass, then the next pass -------------------------


def test_a_single_failure_is_retried_and_executed_in_the_same_pass() -> None:
    store = _setup(["ws_a"])
    authority = FlakyMembershipAuthority(["ws_a"], failures={"ws_a": 1})
    receipt = _run(
        _discovery(CursorPageStore(["ws_a"]), authority, store)
        .discover_and_trigger(now=NOW, page_size=5)
    )

    assert authority.calls == ["ws_a", "ws_a"]
    assert receipt.authorized_workspaces == ("ws_a",)
    assert receipt.skipped_workspaces == ()
    assert receipt.lookup_failed_workspaces == ()
    assert len(receipt.claimed_run_ids) == 1
    assert len(store.list_runs("ws_a")) == 1


def test_a_workspace_that_fails_twice_is_picked_up_by_the_next_pass() -> None:
    store = _setup(["ws_a"])
    authority = FlakyMembershipAuthority(["ws_a"], failures={"ws_a": 2})
    engine = _discovery(CursorPageStore(["ws_a"]), authority, store)

    first = _run(engine.discover_and_trigger(now=NOW, page_size=5))

    assert first.lookup_failed_workspaces == ("ws_a",)
    assert first.authorized_workspaces == ()
    assert store.list_runs("ws_a") == []

    second = _run(engine.discover_and_trigger(now=NOW, page_size=5))

    assert second.lookup_failed_workspaces == ()
    assert second.authorized_workspaces == ("ws_a",)
    assert len(store.list_runs("ws_a")) == 1

    # The same occurrence is claimed once: a third pass never reruns it.
    third = _run(engine.discover_and_trigger(now=NOW, page_size=5))
    assert third.claimed_run_ids == ()
    assert third.triggered_receipts[0].created_run_ids == ()
    assert len(store.list_runs("ws_a")) == 1


def test_a_failed_lookup_does_not_stop_the_other_workspaces() -> None:
    store = _setup(["ws_a", "ws_b"])
    authority = FlakyMembershipAuthority(
        ["ws_a", "ws_b"], failures={"ws_a": 99}
    )
    receipt = _run(
        _discovery(CursorPageStore(["ws_a", "ws_b"]), authority, store)
        .discover_and_trigger(now=NOW, page_size=5)
    )

    assert receipt.lookup_failed_workspaces == ("ws_a",)
    assert receipt.authorized_workspaces == ("ws_b",)
    assert store.list_runs("ws_a") == []
    assert len(store.list_runs("ws_b")) == 1


# --- the continuation never steps over a workspace that failed -------------


def test_truncated_pass_anchors_the_continuation_on_the_failed_workspace() -> None:
    store = _setup(["ws_00", "ws_01", "ws_02"])
    authority = FlakyMembershipAuthority(
        ["ws_00", "ws_01", "ws_02"], failures={"ws_01": 2}
    )
    engine = _discovery(CursorPageStore(["ws_00", "ws_01", "ws_02"]), authority, store)

    first = _run(engine.discover_and_trigger(now=NOW, page_size=5, max_workspaces=3))

    assert first.lookup_failed_workspaces == ("ws_01",)
    assert first.truncated is True
    # Not "ws_02": a cursor past the failed workspace would drop it for good.
    assert first.next_cursor is not None
    assert first.next_cursor.after_workspace_id == "ws_00"

    second = _run(
        engine.discover_and_trigger(
            now=NOW, page_size=5, max_workspaces=3, continuation=first.next_cursor
        )
    )

    assert second.discovered_workspaces == ("ws_01", "ws_02")
    assert second.lookup_failed_workspaces == ()
    assert second.authorized_workspaces == ("ws_01", "ws_02")
    assert len(store.list_runs("ws_01")) == 1
    # ws_02 was already claimed by the first pass; it is never claimed twice.
    assert len(second.claimed_run_ids) == 1
    assert len(store.list_runs("ws_02")) == 1


def test_a_truncated_pass_without_failures_still_advances_the_cursor() -> None:
    store = _setup(["ws_00", "ws_01", "ws_02"])
    authority = FlakyMembershipAuthority(["ws_00", "ws_01", "ws_02"])
    receipt = _run(
        _discovery(CursorPageStore(["ws_00", "ws_01", "ws_02"]), authority, store)
        .discover_and_trigger(now=NOW, page_size=5, max_workspaces=2)
    )

    assert receipt.truncated is True
    assert receipt.next_cursor is not None
    assert receipt.next_cursor.after_workspace_id == "ws_01"
