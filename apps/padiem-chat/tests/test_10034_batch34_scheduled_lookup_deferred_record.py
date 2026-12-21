"""#10034 batch 34 C — 조회가 두 번 실패해 미룬 workspace 를 Worker 가 기록한다.

``run_scheduled_automation_source`` 는 receipt 를 그대로 버렸기 때문에, 두 번 실패한
workspace 는 그 회차 어디에도 흔적을 남기지 않았다. 이제 같은 실패 기록 도구
(``log_swallowed_failure``)로 **개수와 이유만** 한 줄 남긴다 — workspace id, 규칙 id,
주체는 남기지 않는다. 미룬 것이 없으면 아무것도 남기지 않는다(성공 그대로).
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_HERE = Path(__file__).resolve()
_CHAT = _HERE.parent.parent
_REPO = _CHAT.parent.parent
_KAGENT_SRC = _REPO / "apps" / "korean-ai-code-agent" / "src"
import sys  # noqa: E402

if (_KAGENT_SRC / "kagent" / "__init__.py").exists():
    sys.path.insert(0, str(_KAGENT_SRC))

from app.claw_automation_store import D1ClawAutomationStore  # noqa: E402
from app.worker_config import (  # noqa: E402
    D1_BINDING_NAME,
    IDENTITY_AUTHORITY_SERVICE_BINDING_NAME,
)

from _support.claw_automation import (  # noqa: E402
    NOW,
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

OTHER_WORKSPACE = "tenant_fedcba9876543210fedcba9876543210"
WORKER_LOGGER = "padiem_chat.worker"
STAGE = "scheduled_automation_lookup_deferred"


class _BrokenIdentityBinding:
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


def _entries(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == WORKER_LOGGER
    ]


def _tick(monkeypatch: pytest.MonkeyPatch, binding: Any, workspaces: list[str]):
    db = _route_db()
    store = D1ClawAutomationStore(db)
    for index, workspace in enumerate(workspaces):
        asyncio.run(
            store.save_rule(make_rule(workspace_id=workspace, rule_id=f"rule_{index}"))
        )
    module = _load_worker(monkeypatch)
    return asyncio.run(
        module.run_scheduled_automation_source(
            _env(db, binding), now=NOW, execution_ports=_ports()
        )
    )


def test_a_deferred_workspace_leaves_one_count_and_reason_line(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger=WORKER_LOGGER):
        receipt = _tick(monkeypatch, _BrokenIdentityBinding(), [WORKSPACE])

    assert receipt.discovery.lookup_failed_workspaces == (WORKSPACE,)
    entries = _entries(caplog)
    assert len(entries) == 1
    entry = entries[0]
    assert set(entry) == {"event", "stage", "exception", "at", "count"}
    assert entry["event"] == "chat_worker"
    assert entry["stage"] == STAGE
    assert entry["exception"] == "_ScheduledLookupDeferred"
    assert entry["count"] == 1
    assert entry["at"].endswith(":_log_scheduled_lookup_deferrals")
    messages = [record.getMessage() for record in caplog.records]
    assert all(WORKSPACE not in message for message in messages)


def test_two_deferred_workspaces_are_one_line_with_count_two(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger=WORKER_LOGGER):
        receipt = _tick(
            monkeypatch, _BrokenIdentityBinding(), [WORKSPACE, OTHER_WORKSPACE]
        )

    assert set(receipt.discovery.lookup_failed_workspaces) == {
        WORKSPACE,
        OTHER_WORKSPACE,
    }
    entries = _entries(caplog)
    assert len(entries) == 1
    assert entries[0]["count"] == 2
    messages = [record.getMessage() for record in caplog.records]
    for workspace in (WORKSPACE, OTHER_WORKSPACE):
        assert all(workspace not in message for message in messages)


def test_a_pass_that_defers_nothing_stays_silent(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger=WORKER_LOGGER):
        receipt = _tick(monkeypatch, _HealthyIdentityBinding(), [WORKSPACE])

    assert receipt.discovery.lookup_failed_workspaces == ()
    assert _entries(caplog) == []


def test_a_receipt_without_a_discovery_is_left_alone(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The existing tick contract allows a receipt shape with no discovery."""

    module = _load_worker(monkeypatch)

    async def composed(**parts):
        return object()

    monkeypatch.setattr(module, "compose_scheduled_automation_execution", composed)
    with caplog.at_level(logging.WARNING, logger=WORKER_LOGGER):
        assert asyncio.run(
            module.run_scheduled_automation_source(
                _env(_route_db(), _HealthyIdentityBinding()),
                now=NOW,
                execution_ports=_ports(),
            )
        ) is not None
    assert _entries(caplog) == []
