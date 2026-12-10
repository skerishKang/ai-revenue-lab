"""#9663 3단계: approval-completed runs build their result document.

The decision is already consumed when the document is built, so the
contract under test is: approve-to-completed returns the same artifact
descriptor shape as the immediate execute lane and records the document
reference on the run-history row; deny, re-waiting, and non-document
actions carry neither artifact nor artifact_error; and a document
build/store failure keeps result_text, reports
``artifact_error="document_unavailable"``, and logs one bounded line
(run id + error kind, never the result body).

Harness lives in _support.approval_decision_harness (test files do not
import other test files).
"""

from __future__ import annotations

import logging
from typing import Any

from app.workspace_storage import ClawDocumentMetadata
from padiem_ai_engine_client import PadiemAiEngineClientError
from _support.approval_decision_harness import (
    FUTURE_EXPIRES_AT,
    NEXT_CONTINUATION_REF,
    NEXT_PAUSE_ID,
    OWNER,
    RESUMED_TO_COMPLETED,
    RESUMED_TO_PAUSE_AGAIN,
    RUN_ID,
    WORKSPACE,
    ArtifactHandoffStore,
    FakeEngineTransport,
    make_client,
    pause,
    post_decision,
)

DOCUMENT_ID = "doc_" + "a" * 32
DOCX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
QUOTE_ROW = {
    "run_id": RUN_ID,
    "channel": "kakao",
    "action": "quote_draft",
    "title": "[KAKAO] quote_draft: A상사 담당자",
    "status": "waiting_approval",
    "created_at": "2026-12-10T00:00:00+00:00",
    "updated_at": "2026-12-10T00:00:00+00:00",
    "result_summary": None,
    "artifact": None,
    "session": None,
}


class FakeDocumentStore:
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


def _store_with_row(row: dict[str, Any]) -> ArtifactHandoffStore:
    return ArtifactHandoffStore(recent_rows=[dict(row)])


def test_approve_completed_builds_document_and_records_history_reference() -> None:
    store = _store_with_row(QUOTE_ROW)
    transport = FakeEngineTransport(events=RESUMED_TO_COMPLETED, answer="견적 완료 본문")
    docstore = FakeDocumentStore()
    response = post_decision(
        make_client(store, transport, docstore),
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

    assert store.recent_reads == [(OWNER, None)]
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
    store = _store_with_row(QUOTE_ROW)
    transport = FakeEngineTransport(
        events=RESUMED_TO_COMPLETED,
        error=PadiemAiEngineClientError("approval_denied", "denied"),
    )
    docstore = FakeDocumentStore()
    response = post_decision(
        make_client(store, transport, docstore),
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
    store = _store_with_row(QUOTE_ROW)
    transport = FakeEngineTransport(events=RESUMED_TO_COMPLETED, answer="견적 완료 본문")
    docstore = FakeDocumentStore(fail_with=RuntimeError("storage exploded"))
    with caplog.at_level(logging.WARNING, logger="app.claw_routes"):
        response = post_decision(
            make_client(store, transport, docstore),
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
    store = _store_with_row(QUOTE_ROW)
    transport = FakeEngineTransport(
        events=RESUMED_TO_PAUSE_AGAIN,
        next_pause=pause(NEXT_PAUSE_ID),
        continuation_ref=NEXT_CONTINUATION_REF,
    )
    docstore = FakeDocumentStore()
    response = post_decision(
        make_client(store, transport, docstore),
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
    store = _store_with_row(row)
    transport = FakeEngineTransport(events=RESUMED_TO_COMPLETED, answer="답장 완료")
    docstore = FakeDocumentStore()
    response = post_decision(
        make_client(store, transport, docstore),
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


class _SqliteStatement:
    def __init__(self, connection: Any, sql: str) -> None:
        self.connection = connection
        self.sql = sql
        self.values: tuple = ()

    def bind(self, *values: Any):
        self.values = values
        return self

    async def first(self):
        row = self.connection.execute(self.sql, self.values).fetchone()
        return dict(row) if row is not None else None

    async def run(self):
        from types import SimpleNamespace

        cursor = self.connection.execute(self.sql, self.values)
        self.connection.commit()
        return SimpleNamespace(
            results=[dict(row) for row in cursor.fetchall()],
            meta={"changes": cursor.rowcount},
        )

    async def all(self):
        return [
            dict(row)
            for row in self.connection.execute(self.sql, self.values).fetchall()
        ]


class _SqliteDb:
    def __init__(self, connection: Any) -> None:
        self.connection = connection

    def prepare(self, sql: str):
        return _SqliteStatement(self.connection, sql)


def test_real_store_records_artifact_reference_and_preserves_without_kwargs() -> None:
    import asyncio
    import sqlite3

    from app.history import D1HistoryStore

    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.executescript(
        "CREATE TABLE conversations (id TEXT PRIMARY KEY, user_id TEXT, project_id TEXT, "
        "title TEXT, created_at TEXT, updated_at TEXT, product_scope TEXT, deleted_at TEXT);"
        "CREATE TABLE messages (id TEXT PRIMARY KEY, conversation_id TEXT, role TEXT, content TEXT, "
        "created_at TEXT, sequence_number INTEGER, UNIQUE(conversation_id, sequence_number));"
        "CREATE TABLE claw_run_history (id TEXT PRIMARY KEY, user_id TEXT, run_id TEXT, "
        "channel TEXT, action TEXT, title TEXT, status TEXT, created_at TEXT, updated_at TEXT, "
        "result_summary TEXT, artifact_document_id TEXT, artifact_filename TEXT, "
        "artifact_media_type TEXT, conversation_id TEXT, workspace_id TEXT);"
    )
    store = D1HistoryStore(_SqliteDb(connection))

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
