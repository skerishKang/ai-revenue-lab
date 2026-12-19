"""#9663 harness for approval-decision artifact tests.

Copied shapes from test_claw_approval_decision (kept in _support so test
files do not import other test files): one fake Engine transport stands
in for the Service Binding, and the handoff store keeps the real
claim/finalize consumption semantics. The store additionally serves the
owner's recent-runs list (public row shape) and accepts the artifact
reference columns on its status update.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from starlette.testclient import TestClient

from app.app_factory import create_app
from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.control_plane_identity import PADIEM_CHAT_PRODUCT_ID
from app.control_plane_identity_shadow import IdentityShadowRecord
from app.model_policy import DEFAULT_B14_MODEL_ID
from kagent.p01_approval_continuation import P01EngineApprovalContinuationClient
from padiem_ai_core import ApprovalPause, ApprovalRequirement, ExecutionContext, OrchestrationResult
from padiem_ai_core.b14_execution import B14RouteMetadata
from padiem_ai_core.contracts import RunMetadata, RunStatus
from padiem_ai_core.execution_runtime import ExecutionResult
from padiem_ai_core.orchestration_events import (
    OrchestrationEventKind,
    public_orchestration_event,
)
from padiem_control_plane import (
    AuthSessionSnapshot,
    AuthSessionState,
    CanonicalSubjectRef,
    SubjectType,
)

DECISION_PATH = "/api/claw/approvals/decision"
OWNER = "usr_" + "7" * 32
WORKSPACE = "tenant_test"
RUN_ID = "run_test123"
P01_RUN_ID = "orch_resume_test123"
TRACE_ID = "claw_trace_test"
CONTINUATION_REF = "cont_EngineOpaqueRef_01"
NEXT_CONTINUATION_REF = "cont_EngineOpaqueRef_02"
PAUSE_ID = "pause_fake001"
NEXT_PAUSE_ID = "pause_fake002"
NOW = datetime(2026, 9, 23, 12, 0, tzinfo=timezone.utc)
FUTURE_EXPIRES_AT = datetime(2099, 1, 1, tzinfo=timezone.utc)
FUTURE_EXPIRES = FUTURE_EXPIRES_AT.isoformat()
AGENT_ID = "b54-padiem-claw"
APP_ID = "b54-padiem-claw"
MODEL_ID = DEFAULT_B14_MODEL_ID


def trusted_request(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "app_id": APP_ID,
        "agent": {
            "id": AGENT_ID,
            "title": "Padiem Claw",
            "description": "B54 repository task execution consumer",
            "system_instruction": None,
            "task_type": "coding",
            "optimize_for": "balanced",
            "max_tokens": None,
            "allowed_tools": [],
            "required_capabilities": [],
            "context_policy": {},
            "model_policy": {"model": MODEL_ID},
            "max_steps": 1,
            "output_contract": {},
        },
        "messages": [{"role": "user", "content": "테스트 견적 요청."}],
        "session_id": RUN_ID,
        "additional_system_context": None,
        "trace_id": TRACE_ID,
        "execution_context": {
            "trace_id": TRACE_ID,
            "idempotency_key": None,
            "timeout_seconds": 20.0,
        },
    }
    payload.update(overrides)
    return payload


def handoff_row(**overrides: Any) -> dict[str, Any]:
    row = {
        "user_id": OWNER,
        "run_id": RUN_ID,
        "workspace_id": WORKSPACE,
        "conversation_id": None,
        "continuation_ref": CONTINUATION_REF,
        "pause_id": PAUSE_ID,
        "pause_expires_at": FUTURE_EXPIRES,
        "trusted_request": trusted_request(),
        "p01_run_id": P01_RUN_ID,
        "consumed_at": None,
    }
    row.update(overrides)
    return row


def now_stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class ArtifactHandoffStore:
    """Owner+workspace handoff rows with real consumption semantics."""

    def __init__(self, *, recent_rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = [handoff_row()]
        self.recorded: list[dict[str, Any]] = []
        self.status_updates: list[dict[str, Any]] = []
        self.history_rows: dict[str, dict[str, Any]] = {
            RUN_ID: {"run_id": RUN_ID, "user_id": OWNER, "status": "waiting_approval"}
        }
        self.recent_rows = list(recent_rows or [])
        self.recent_reads: list[tuple[str, int | None]] = []

    async def get_user(self, user_id: str):
        return None

    async def record_claw_run(self, **kwargs: Any) -> None:
        self.history_rows[kwargs["run_id"]] = dict(kwargs)

    async def list_recent_claw_runs(
        self, user_id: str, limit: int | None = None, **_narrowed: Any
    ) -> list[dict[str, Any]]:
        self.recent_reads.append((user_id, limit))
        if user_id != OWNER:
            return []
        return [dict(row) for row in self.recent_rows]

    async def record_claw_approval_handoff(self, **kwargs: Any) -> None:
        self.recorded.append(dict(kwargs))
        self.rows = [
            row
            for row in self.rows
            if not (row["user_id"] == kwargs["user_id"] and row["run_id"] == kwargs["run_id"])
        ]
        self.rows.append(
            {
                **kwargs,
                "trusted_request": dict(kwargs["trusted_request"]),
                "consumed_at": None,
            }
        )

    async def load_claw_approval_handoff(
        self, *, user_id: str, run_id: str, workspace_id: str | None = None
    ) -> dict[str, Any] | None:
        for row in self.rows:
            if row["user_id"] != user_id or row["run_id"] != run_id:
                continue
            if row.get("consumed_at") is not None:
                continue
            if workspace_id is not None and row.get("workspace_id") != workspace_id:
                continue
            if str(row["pause_expires_at"]) <= now_stamp():
                continue
            from app.history import _handoff_trusted_request_json

            return {
                **{key: value for key, value in row.items() if key != "consumed_at"},
                "trusted_request_fingerprint": _handoff_trusted_request_json(
                    row["trusted_request"]
                )[1],
            }
        return None

    async def claim_claw_approval_handoff(
        self,
        *,
        user_id: str,
        run_id: str,
        workspace_id: str | None,
        continuation_ref: str,
        pause_id: str,
        trusted_request_fingerprint: str,
    ) -> str | None:
        from app.history import _handoff_trusted_request_json

        for row in self.rows:
            if (
                row["user_id"] != user_id
                or row["run_id"] != run_id
                or row.get("workspace_id") != workspace_id
                or row.get("continuation_ref") != continuation_ref
                or row.get("pause_id") != pause_id
                or row.get("consumed_at") is not None
            ):
                continue
            if _handoff_trusted_request_json(row["trusted_request"])[1] != trusted_request_fingerprint:
                continue
            token = "decision_claim:fake_one_winner"
            row["consumed_at"] = token
            return token
        return None

    async def release_claw_approval_claim(
        self, *, user_id: str, run_id: str, workspace_id: str | None, claim_token: str
    ) -> bool:
        for row in self.rows:
            if (
                row["user_id"] == user_id
                and row["run_id"] == run_id
                and row.get("workspace_id") == workspace_id
                and row.get("consumed_at") == claim_token
            ):
                row["consumed_at"] = None
                return True
        return False

    async def finalize_claw_approval_claim(
        self, *, user_id: str, run_id: str, workspace_id: str | None, claim_token: str
    ) -> bool:
        for row in self.rows:
            if (
                row["user_id"] == user_id
                and row["run_id"] == run_id
                and row.get("workspace_id") == workspace_id
                and row.get("consumed_at") == claim_token
            ):
                row["consumed_at"] = now_stamp()
                return True
        return False

    async def update_claw_run_status(
        self,
        *,
        user_id: str,
        run_id: str,
        status: str,
        result_summary: str | None = None,
        artifact_document_id: str | None = None,
        artifact_filename: str | None = None,
        artifact_media_type: str | None = None,
    ) -> bool:
        if run_id not in self.history_rows:
            return False
        self.status_updates.append(
            {
                "user_id": user_id,
                "run_id": run_id,
                "status": status,
                "result_summary": result_summary,
                "artifact_document_id": artifact_document_id,
                "artifact_filename": artifact_filename,
                "artifact_media_type": artifact_media_type,
            }
        )
        return True


class FakeEngineTransport:
    """Records the canonical resume payloads and replays a prepared response."""

    app_id = APP_ID

    def __init__(
        self,
        *,
        events: list[OrchestrationEventKind] | None = None,
        next_pause: ApprovalPause | None = None,
        continuation_ref: str | None = None,
        answer: str | None = "재개 완료",
        error: Exception | None = None,
    ) -> None:
        self.payloads: list[dict[str, Any]] = []
        self._events = events
        self._next_pause = next_pause
        self._continuation_ref = continuation_ref
        self._answer = answer
        self._error = error

    async def resume_orchestration(self, request: Any) -> dict[str, Any]:
        self.payloads.append(dict(request))
        if self._error is not None:
            raise self._error
        assert self._events is not None
        status = RunStatus.PAUSED if self._next_pause is not None else RunStatus.COMPLETED
        result = OrchestrationResult(
            execution_result=ExecutionResult(
                answer=self._answer,
                route=B14RouteMetadata(),
                metadata=RunMetadata(
                    trace_id=TRACE_ID,
                    app_id=APP_ID,
                    agent_id=AGENT_ID,
                    session_id=RUN_ID,
                    status=status,
                ),
            ),
            context=ExecutionContext(trace_id=TRACE_ID, timeout_seconds=20.0),
            app_id=APP_ID,
            subject_id=None,
            plan=None,
            activated_skill=None,
            resolved_tool_ids=(),
            evidence_graph=None,
            claim_assessments=(),
            grounded_citations=(),
            events=tuple(
                public_orchestration_event(
                    event_id=f"evt_{index}",
                    run_id=P01_RUN_ID,
                    trace_id=TRACE_ID,
                    app_id=APP_ID,
                    kind=kind,
                    sequence=index,
                    message=None,
                    timestamp_iso="2026-09-23T12:10:00+00:00",
                )
                for index, kind in enumerate(self._events, start=1)
            ),
            approval_pause=self._next_pause,
        )
        payload = result.to_public_dict()
        if self._continuation_ref is not None:
            payload["continuation_ref"] = self._continuation_ref
        return payload


def pause(pause_id: str) -> ApprovalPause:
    return ApprovalPause(
        pause_id=pause_id,
        run_id=P01_RUN_ID,
        agent_runtime_id=AGENT_ID,
        tool_id="tool_write_file",
        invocation_sha256="a" * 64,
        requirement=ApprovalRequirement.USER_CONFIRMATION,
        step_index=1,
        created_at=NOW,
        expires_at=NOW + timedelta(hours=1),
        trace_id=TRACE_ID,
        plan_id="plan_test123",
        approval_scope=("workspace_write",),
    )


RESUMED_TO_COMPLETED = [
    OrchestrationEventKind.RUN_STARTED,
    OrchestrationEventKind.RUN_RESUMED,
    OrchestrationEventKind.RUN_COMPLETED,
]
RESUMED_TO_PAUSE_AGAIN = [
    OrchestrationEventKind.RUN_STARTED,
    OrchestrationEventKind.RUN_RESUMED,
    OrchestrationEventKind.APPROVAL_PAUSED,
]


def google_settings(**overrides: Any) -> Settings:
    values = {
        "runtime_mode": "mock",
        "auth_mode": "google",
        "public_base_url": "https://chat.example.test",
        "google_client_id": "claw-gate-client.apps.googleusercontent.com",
        "google_client_secret": "claw-gate-google-secret",
        "session_secret": "claw-gate-session-secret-not-a-real-credential-0",
        "session_max_age_seconds": 3600,
    }
    values.update(overrides)
    return Settings.from_values(**values)


def identity_store() -> MagicMock:
    record = IdentityShadowRecord(
        product_user_id=OWNER,
        canonical_subject_id="subject_test",
        auth_session_id="session_test123",
        session_revision=1,
        session_state="active",
        session_expires_at=FUTURE_EXPIRES_AT,
        observed_at=NOW,
    )
    store = MagicMock()
    store.load_projection = AsyncMock(return_value=record)
    return store


def authority() -> MagicMock:
    snapshot = AuthSessionSnapshot(
        session_id="session_test123",
        product_id=PADIEM_CHAT_PRODUCT_ID,
        subject=CanonicalSubjectRef(SubjectType.USER, "subject_test"),
        issued_at=NOW - timedelta(hours=1),
        expires_at=FUTURE_EXPIRES_AT,
        state=AuthSessionState.ACTIVE,
        revision=1,
        tenant_id=WORKSPACE,
    )
    authority_obj = MagicMock()
    authority_obj.resolve_auth_session = AsyncMock(return_value=snapshot)
    return authority_obj


def make_client(
    store: ArtifactHandoffStore,
    transport: FakeEngineTransport,
    docstore: Any,
) -> TestClient:
    settings = google_settings()
    app = create_app(
        settings=settings,
        history_store=store,
        d1_binding=MagicMock(),
        r2_binding=MagicMock(),
        claw_p01_continuation_client=P01EngineApprovalContinuationClient(transport),
    )
    app.state.identity_shadow_store = identity_store()
    app.state.control_plane_identity_authority = authority()
    app.state.workspace_document_store = docstore
    client = TestClient(app, base_url="https://chat.example.test")
    client.cookies.set(
        SESSION_COOKIE,
        create_session_token(settings, OWNER, canonical_session_id="session_test_a"),
        domain="chat.example.test",
        path="/",
    )
    return client


def post_decision(client: TestClient, payload: dict[str, Any]):
    return client.post(DECISION_PATH, json=payload)
