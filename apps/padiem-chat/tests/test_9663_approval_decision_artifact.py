"""#9663 3단계: approval-completed runs build their result document.

The decision is already consumed when the document is built, so the
contract under test is: approve-to-completed returns the same artifact
descriptor shape as the immediate execute lane and records the document
reference on the run-history row; deny, re-waiting, and non-document
actions carry neither artifact nor artifact_error; and a document
build/store failure keeps result_text, reports
``artifact_error="document_unavailable"``, and logs one bounded line
(run id + error kind, never the result body).

Harness: the fake Engine transport and handoff store are reused from
test_claw_approval_decision; only the run-history reader, the artifact
columns on the status update, and the document store are added here.
"""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import MagicMock

from starlette.testclient import TestClient

from app.app_factory import create_app
from app.auth import SESSION_COOKIE, create_session_token
from app.workspace_storage import ClawDocumentMetadata
from kagent.p01_approval_continuation import P01EngineApprovalContinuationClient
from padiem_ai_engine_client import PadiemAiEngineClientError
from test_claw_approval_decision import (
    FUTURE_EXPIRES_AT,
    NEXT_CONTINUATION_REF,
    NEXT_PAUSE_ID,
    OWNER,
    RESUMED_TO_COMPLETED,
    RESUMED_TO_PAUSE_AGAIN,
    RUN_ID,
    WORKSPACE,
    _FakeEngineTransport,
    _HandoffStore,
    _authority,
    _google_settings,
    _handoff_row,
    _identity_store,
    _pause,
    _post,
)

DOCUMENT_ID = "doc_" + "a" * 32
DOCX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
QUOTE_ROW = {
    "run_id": RUN_ID,
    "user_id": OWNER,
    "status": "waiting_approval",
    "action": "quote_draft",
    "channel": "kakao",
    "title": "[KAKAO] quote_draft: A상사 담당자",
}


class _ArtifactHandoffStore(_HandoffStore):
    """Handoff store plus the run reader and artifact-bearing update."""

    def __init__(self, *, run_row: dict[str, Any] | None) -> None:
        super().__init__(rows=[_handoff_row()])
        self.run_row = run_row
        self.run_reads: list[tuple[str, str]] = []
        self.history_rows[RUN_ID] = {
            "run_id": RUN_ID,
            "user_id": OWNER,
            "status": "waiting_approval",
        }

    async def get_claw_run(self, user_id: str, run_id: str) -> dict[str, Any] | None:
        self.run_reads.append((user_id, run_id))
        if user_id == OWNER and run_id == RUN_ID and self.run_row is not None:
            return dict(self.run_row)
        return None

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


class _FakeDocumentStore:
    def __init__(self, *, fail_with: Exception | None = None) -> None:
        self.puts: list[dict[str, Any]] = []
        self.fail_with = fail_with

    async def put_generated_docx(
        self, *, tenant_id: str, user_id: str, filename: str, body: bytes
    ) -> ClawDocumentMetadata:
        self.puts.append(
            {
                "tenant_id": tenant_id,
                "user_id": user_id,
                "filename": filename,
                "body": body,
            }
        )
        if self.fail_with is not None:
            raise self.fail_with
        return ClawDocumentMetadata(
            document_id=DOCUMENT_ID,
            tenant_id=tenant_id,
            object_key="runs/fake.docx",
            filename=filename,
            media_type=DOCX_MEDIA_TYPE,
            byte_length=len(body),
            created_at=FUTURE_EXPIRES_AT,
            expires_at=FUTURE_EXPIRES_AT,
            user_id=user_id,
        )


def _client_with(
    store: _ArtifactHandoffStore,
    transport: _FakeEngineTransport,
    docstore: _FakeDocumentStore,
) -> TestClient:
    settings = _google_settings()
    app = create_app(
        settings=settings,
        history_store=store,
        d1_binding=MagicMock(),
        r2_binding=MagicMock(),
        claw_p01_continuation_client=P01EngineApprovalContinuationClient(transport),
    )
    app.state.identity_shadow_store = _identity_store()
    app.state.control_plane_identity_authority = _authority()
    app.state.workspace_document_store = docstore
    client = TestClient(app, base_url="https://chat.example.test")
    client.cookies.set(
        SESSION_COOKIE,
        create_session_token(settings, OWNER, canonical_session_id="session_test_a"),
        domain="chat.example.test",
        path="/",
    )
    return client


def test_approve_completed_builds_document_and_records_history_reference() -> None:
    store = _ArtifactHandoffStore(run_row=dict(QUOTE_ROW))
    transport = _FakeEngineTransport(events=RESUMED_TO_COMPLETED, answer="견적 완료 본문")
    docstore = _FakeDocumentStore()
    response = _post(
        _client_with(store, transport, docstore),
        {"run_id": RUN_ID, "decision": "approve"},
    )
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["status"] == "completed"
    assert result["result_text"] == "견적 완료 본문"
    assert "artifact_error" not in result
    artifact = result["artifact"]
    assert artifact["document_id"] == DOCUMENT_ID
    assert artifact["filename"].endswith(".docx")
    assert artifact["media_type"] == DOCX_MEDIA_TYPE

    assert store.run_reads == [(OWNER, RUN_ID)]
    assert len(docstore.puts) == 1
    put = docstore.puts[0]
    assert put["user_id"] == OWNER
    assert put["tenant_id"] == WORKSPACE
    assert put["filename"] == artifact["filename"]
    assert len(put["body"]) > 0

    assert len(store.status_updates) == 1
    update = store.status_updates[0]
    assert update["status"] == "completed"
    assert update["artifact_document_id"] == DOCUMENT_ID
    assert update["artifact_filename"] == artifact["filename"]
    assert update["artifact_media_type"] == DOCX_MEDIA_TYPE


def test_deny_carries_no_artifact_even_with_document_run_row() -> None:
    store = _ArtifactHandoffStore(run_row=dict(QUOTE_ROW))
    transport = _FakeEngineTransport(
        events=RESUMED_TO_COMPLETED,
        error=PadiemAiEngineClientError("approval_denied", "denied"),
    )
    docstore = _FakeDocumentStore()
    response = _post(
        _client_with(store, transport, docstore),
        {"run_id": RUN_ID, "decision": "deny"},
    )
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["status"] == "cancelled"
    assert result["result_text"] == "승인이 거절되었습니다."
    assert "artifact" not in result
    assert "artifact_error" not in result
    assert docstore.puts == []
    assert store.status_updates[0]["artifact_document_id"] is None


def test_document_failure_keeps_result_text_and_reports_artifact_error(
    caplog: Any,
) -> None:
    store = _ArtifactHandoffStore(run_row=dict(QUOTE_ROW))
    transport = _FakeEngineTransport(events=RESUMED_TO_COMPLETED, answer="견적 완료 본문")
    docstore = _FakeDocumentStore(fail_with=RuntimeError("storage exploded"))
    with caplog.at_level(logging.WARNING, logger="app.claw_routes"):
        response = _post(
            _client_with(store, transport, docstore),
            {"run_id": RUN_ID, "decision": "approve"},
        )
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["status"] == "completed"
    assert result["result_text"] == "견적 완료 본문"
    assert "artifact" not in result
    assert result["artifact_error"] == "document_unavailable"
    assert store.status_updates[0]["artifact_document_id"] is None
    # One bounded log line: run id + error kind, never the result body.
    assert RUN_ID in caplog.text
    assert "RuntimeError" in caplog.text
    assert "견적 완료 본문" not in caplog.text
    assert "storage exploded" not in caplog.text


def test_rewaiting_approval_carries_no_artifact() -> None:
    store = _ArtifactHandoffStore(run_row=dict(QUOTE_ROW))
    transport = _FakeEngineTransport(
        events=RESUMED_TO_PAUSE_AGAIN,
        next_pause=_pause(NEXT_PAUSE_ID),
        continuation_ref=NEXT_CONTINUATION_REF,
    )
    docstore = _FakeDocumentStore()
    response = _post(
        _client_with(store, transport, docstore),
        {"run_id": RUN_ID, "decision": "approve"},
    )
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["status"] == "waiting_approval"
    assert result["approval_required"] is True
    assert "artifact" not in result
    assert "artifact_error" not in result
    assert docstore.puts == []


def test_non_document_action_completed_has_no_artifact() -> None:
    row = dict(QUOTE_ROW, action="reply_draft", title="[KAKAO] reply_draft: A상사 담당자")
    store = _ArtifactHandoffStore(run_row=row)
    transport = _FakeEngineTransport(events=RESUMED_TO_COMPLETED, answer="답장 완료")
    docstore = _FakeDocumentStore()
    response = _post(
        _client_with(store, transport, docstore),
        {"run_id": RUN_ID, "decision": "approve"},
    )
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["status"] == "completed"
    assert result["result_text"] == "답장 완료"
    assert "artifact" not in result
    assert "artifact_error" not in result
    assert docstore.puts == []
    assert store.status_updates[0]["artifact_document_id"] is None


def test_real_store_records_artifact_reference_and_preserves_without_kwargs() -> None:
    import asyncio
    import sqlite3

    from app.history import D1HistoryStore
    from test_261129_chat_pc_db_writes import _Counter, _CountingDB, _SCHEMA

    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.executescript(_SCHEMA)
    store = D1HistoryStore(_CountingDB(connection, _Counter()))

    async def scenario() -> None:
        await store.record_claw_run(
            user_id=OWNER,
            run_id=RUN_ID,
            channel="kakao",
            action="quote_draft",
            title="[KAKAO] quote_draft: A상사 담당자",
            status="waiting_approval",
            result_summary=None,
            artifact_document_id=None,
            artifact_filename=None,
            artifact_media_type=None,
            conversation_id=None,
        )
        row = await store.get_claw_run(OWNER, RUN_ID)
        assert row is not None
        assert row["channel"] == "kakao"
        assert row["title"] == "[KAKAO] quote_draft: A상사 담당자"
        assert row["action"] == "quote_draft"

        updated = await store.update_claw_run_status(
            OWNER,
            RUN_ID,
            "completed",
            "견적 완료 본문",
            artifact_document_id=DOCUMENT_ID,
            artifact_filename="견적서 초안.docx",
            artifact_media_type=DOCX_MEDIA_TYPE,
        )
        assert updated is True
        bound = await store.get_claw_run_for_artifact_document(OWNER, DOCUMENT_ID)
        assert bound is not None
        assert bound["run_id"] == RUN_ID

        # A status-only settle (no artifact kwargs) leaves columns untouched.
        await store.record_claw_run(
            user_id=OWNER,
            run_id="run_other9663",
            channel="kakao",
            action="quote_draft",
            title="[KAKAO] quote_draft: B상사",
            status="waiting_approval",
            result_summary=None,
            artifact_document_id=None,
            artifact_filename=None,
            artifact_media_type=None,
            conversation_id=None,
        )
        settled = await store.update_claw_run_status(
            OWNER, "run_other9663", "completed", "본문만 완료"
        )
        assert settled is True
        raw = connection.execute(
            "SELECT artifact_document_id, artifact_filename, artifact_media_type "
            "FROM claw_run_history WHERE run_id='run_other9663'"
        ).fetchone()
        assert raw["artifact_document_id"] is None
        assert raw["artifact_filename"] is None
        assert raw["artifact_media_type"] is None

    asyncio.run(scenario())
