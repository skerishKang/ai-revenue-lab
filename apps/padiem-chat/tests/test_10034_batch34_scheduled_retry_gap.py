"""#10034 batch 34 — 먼저 확인: 두 번 실패한 workspace 의 그 시각 실행은 다음 회차에 도는가.

#10244 가 조회 실패를 한 번 재조회하고, 두 번 실패하면 그 workspace 를 이번 회차에서
건너뛰며 ``receipt.lookup_failed_workspaces`` 에 이름만 남긴다. 이 파일은 그 다음을
고정한다: Worker 는 receipt 를 버리고 continuation 커서를 들고 가지 않으며, 예약 실행에는
catch-up 이 없다(``catch_up_policy: none``). 그래서 **그 관찰 시각의 실행은 사라진다** —
회차가 잘리지 않은 경우와 잘린 경우 둘 다 시험으로 재현한다.

이 시험이 통과한다는 것은 지금 그 실행이 사라진다는 뜻이다. 다음 회차가 원래 관찰 시각으로
다시 평가하게 만들면(저장 자리가 필요해 이번 차례에는 설계만 한다) 이 파일의 단언이
뒤집히므로, 바뀐 동작을 이 파일에서 함께 고쳐야 한다.
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import replace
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
    ClawAutomationTickRuntime,
    ClawScheduleExpression,
    ClawScheduleKind,
    ClawScheduledRunStatus,
)
from kagent.claw_automation_trigger import ClawAutomationTriggerBoundary  # noqa: E402
from kagent.workspace_visibility import (  # noqa: E402
    TrustedWorkspaceMembershipProjection,
    WorkspaceRole,
)

from app.claw_automation_due_workspace_discovery import (  # noqa: E402
    ClawAutomationDueWorkspaceDiscovery,
)
from app.claw_automation_store import D1ClawAutomationStore  # noqa: E402
from app.worker_config import (  # noqa: E402
    D1_BINDING_NAME,
    IDENTITY_AUTHORITY_SERVICE_BINDING_NAME,
)

from _support.claw_automation import (  # noqa: E402
    NOW,
    SUBJECT,
    WORKSPACE,
    OutcomeAdapter,
    RecordingHistoryStore,
    make_rule,
    resolver,
)
from _support.claw_automation_worker_source import (  # noqa: E402
    _load_worker,
    _route_db,
)

# The shared session fixture stays valid for two hours after NOW, so the second
# tick sits one hour later: a second, distinct occurrence of the same rule.
NEXT_HOUR = NOW + timedelta(hours=1)
HOURLY = ClawScheduleExpression(ClawScheduleKind.CRON, "0 * * * *", "UTC")


class _BrokenIdentityBinding:
    """The membership lookup itself fails (not 'no member')."""

    async def resolve_active_tenant_membership(self, payload: dict[str, Any]) -> Any:
        raise RuntimeError("synthetic membership lookup failure")


class _HealthyIdentityBinding:
    async def resolve_active_tenant_membership(self, payload: dict[str, Any]) -> Any:
        return {
            "ok": True,
            "membership": {
                "tenant_id": payload["tenant_id"],
                "canonical_subject_id": payload["canonical_subject_id"],
                "state": "active",
                "created_at": "2025-01-01T00:00:00+00:00",
                "role": "owner",
            },
        }


def _ports() -> SimpleNamespace:
    return SimpleNamespace(
        adapter=OutcomeAdapter(),
        owner_resolver=resolver(),
        history_store=RecordingHistoryStore(),
    )


def _env(db: Any, binding: Any) -> SimpleNamespace:
    return SimpleNamespace(**{
        D1_BINDING_NAME: db,
        IDENTITY_AUTHORITY_SERVICE_BINDING_NAME: binding,
        "PADIEM_CHAT_AUTOMATION_SCHEDULER_ENABLED": True,
    })


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


# --- 회차가 잘리지 않은 경우 (Worker 실제 진입점) ---------------------------


def test_the_worker_pass_that_defers_a_workspace_loses_that_instant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _route_db()
    store = D1ClawAutomationStore(db)
    _run(store.save_rule(replace(make_rule(), schedule=HOURLY)))
    module = _load_worker(monkeypatch)

    deferred = _run(
        module.run_scheduled_automation_source(
            _env(db, _BrokenIdentityBinding()), now=NOW, execution_ports=_ports()
        )
    )

    # The lookup failed twice at NOW: named in the receipt, nothing executed.
    assert deferred is not None
    assert deferred.discovery.lookup_failed_workspaces == (WORKSPACE,)
    assert deferred.discovery.authorized_workspaces == ()
    assert _run(store.list_runs(WORKSPACE)) == []

    following = _run(
        module.run_scheduled_automation_source(
            _env(db, _HealthyIdentityBinding()),
            now=NEXT_HOUR,
            execution_ports=_ports(),
        )
    )

    assert following is not None
    assert following.discovery.lookup_failed_workspaces == ()
    rows = _run(store.list_runs(WORKSPACE))
    assert [row.scheduled_time for row in rows] == [NEXT_HOUR]
    assert [row.status for row in rows] == [ClawScheduledRunStatus.COMPLETED]
    # NOW's own instant was never executed and never will be: no catch-up.
    assert NOW not in {row.scheduled_time for row in rows}

    # And the one occurrence it did claim is never claimed twice.
    again = _run(
        module.run_scheduled_automation_source(
            _env(db, _HealthyIdentityBinding()),
            now=NEXT_HOUR,
            execution_ports=_ports(),
        )
    )
    assert again.discovery.claimed_run_ids == ()
    assert again.discovery.triggered_receipts[0].created_run_ids == ()
    assert len(_run(store.list_runs(WORKSPACE))) == 1


# --- 회차가 잘린 경우 (같은 discovery, 페이지 상한만 작게) -----------------


class _FlakyMembershipAuthority:
    def __init__(self, workspaces: list[str], failures: dict[str, int]) -> None:
        self._workspaces = list(workspaces)
        self.failures = dict(failures)

    def resolve_workspace_memberships(
        self, *, workspace_id: str, now: datetime
    ) -> tuple[TrustedWorkspaceMembershipProjection, ...]:
        remaining = self.failures.get(workspace_id, 0)
        if remaining > 0:
            self.failures[workspace_id] = remaining - 1
            raise RuntimeError("synthetic membership lookup failure")
        if workspace_id not in self._workspaces:
            return ()
        return (
            TrustedWorkspaceMembershipProjection(
                membership_id=f"mem_{workspace_id}",
                workspace_id=workspace_id,
                principal_ref=SUBJECT,
                role=WorkspaceRole.OWNER,
                authority_ref="auth_test",
                issued_at=now - timedelta(minutes=5),
                expires_at=now + timedelta(hours=1),
            ),
        )


class _CursorPageStore:
    def __init__(self, workspaces: list[str]) -> None:
        self._workspaces = list(workspaces)

    def list_candidate_workspace_page(
        self, *, page_size: int, after_workspace_id: str | None = None
    ) -> list[str]:
        rows = [
            workspace
            for workspace in self._workspaces
            if after_workspace_id is None or workspace > after_workspace_id
        ]
        return rows[:page_size]


def test_a_truncated_pass_that_defers_a_workspace_loses_that_instant_too() -> None:
    names = ["ws_00", "ws_01", "ws_02"]
    db = _route_db()
    store = D1ClawAutomationStore(db)
    for index, workspace in enumerate(names):
        _run(
            store.save_rule(
                replace(
                    make_rule(workspace_id=workspace, rule_id=f"r_{index}"),
                    schedule=HOURLY,
                )
            )
        )
    authority = _FlakyMembershipAuthority(names, {"ws_01": 2})
    engine = ClawAutomationDueWorkspaceDiscovery(
        store=store,
        membership_authority=authority,
        trigger_boundary=ClawAutomationTriggerBoundary(
            ClawAutomationTickRuntime(store)
        ),
    )

    first = _run(engine.aadiscover_and_trigger(now=NOW, page_size=5, max_workspaces=3))

    assert first.truncated is True
    assert first.lookup_failed_workspaces == ("ws_01",)
    # The cursor is anchored before the failed workspace, but the Worker does not
    # carry a continuation between passes, so it does not rescue this instant.
    assert first.next_cursor is not None
    assert first.next_cursor.after_workspace_id == "ws_00"
    assert [row.scheduled_time for row in _run(store.list_runs("ws_01"))] == []

    following = _run(
        engine.aadiscover_and_trigger(now=NEXT_HOUR, page_size=5, max_workspaces=3)
    )

    assert following.lookup_failed_workspaces == ()
    rows = _run(store.list_runs("ws_01"))
    assert [row.scheduled_time for row in rows] == [NEXT_HOUR]
    # Same conclusion as the untruncated pass: NOW's execution is gone.
    assert NOW not in {row.scheduled_time for row in rows}
