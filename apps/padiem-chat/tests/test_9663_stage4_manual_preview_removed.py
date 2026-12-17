"""#9663 stage 4 — the Claw manual preview route is gone; old records still open.

The manual form and POST /api/claw/manual-intake/preview are removed. This
file pins the two sides of that removal:

- the removed route ends cleanly (404/405, never 500) for signed-out and
  signed-in callers, while the shared preview handler still serves the Util
  quote route without reflecting caller input in its error messages;
- a run recorded through the kept execute lane still opens afterwards: the
  owner-scoped run history lists it with its document id, the document
  downloads, and the inline preview route answers for the same artifact.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

from starlette.testclient import TestClient

from app.app_factory import create_app
from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.control_plane_identity import PADIEM_CHAT_PRODUCT_ID
from app.control_plane_identity_shadow import IdentityShadowRecord
from padiem_control_plane import (
    AuthSessionSnapshot,
    AuthSessionState,
    CanonicalSubjectRef,
    SubjectType,
)

REMOVED_PREVIEW_PATH = "/api/claw/manual-intake/preview"
EXECUTE_PATH = "/api/claw/manual-intake/execute"
RUNS_PATH = "/api/claw/runs"
USER_ID = "usr_" + "7" * 32
SESSION_SECRET = "stage4-session-secret-not-a-real-credential-0000"


def _settings() -> Settings:
    return Settings.from_values(
        runtime_mode="mock",
        live_enabled="false",
        auth_mode="google",
        public_base_url="https://chat.example.test",
        google_client_id="test-client-id",
        google_client_secret="test-client-secret",
        session_secret=SESSION_SECRET,
        session_max_age_seconds=3600,
    )


def _identity_store() -> MagicMock:
    now = datetime.now(timezone.utc)
    record = IdentityShadowRecord(
        product_user_id=USER_ID,
        canonical_subject_id="subject_test",
        auth_session_id="session_test123",
        session_revision=1,
        session_state="active",
        session_expires_at=now + timedelta(hours=1),
        observed_at=now,
    )
    store = MagicMock()
    store.load_projection = AsyncMock(return_value=record)
    return store


def _authority() -> MagicMock:
    now = datetime.now(timezone.utc)
    snapshot = AuthSessionSnapshot(
        session_id="session_test123",
        product_id=PADIEM_CHAT_PRODUCT_ID,
        subject=CanonicalSubjectRef(SubjectType.USER, "subject_test"),
        issued_at=now - timedelta(hours=1),
        expires_at=now + timedelta(hours=1),
        state=AuthSessionState.ACTIVE,
        revision=1,
        tenant_id="tenant_test",
    )
    authority = MagicMock()
    authority.resolve_auth_session = AsyncMock(return_value=snapshot)
    return authority


class _RecordingHistoryStore:
    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}

    async def get_user(self, user_id: str):
        return None

    async def record_claw_run(self, *, user_id, run_id, channel, action, title, status,
                              result_summary=None, artifact_document_id=None,
                              artifact_filename=None, artifact_media_type=None,
                              conversation_id=None) -> None:
        self.rows[run_id] = {
            "user_id": user_id, "run_id": run_id, "channel": channel, "action": action,
            "title": title, "status": status, "result_summary": result_summary,
            "artifact_document_id": artifact_document_id,
            "conversation_id": conversation_id,
        }

    async def list_recent_claw_runs(self, user_id: str, limit: int) -> list[dict]:
        return [row for row in self.rows.values() if row["user_id"] == user_id][:limit]

    async def get_claw_run_for_artifact_document(self, user_id=None, document_id=None, **_kw):
        for row in self.rows.values():
            if row["user_id"] == user_id and row["artifact_document_id"] == document_id:
                return dict(row)
        return None


def _make_workspace_store() -> MagicMock:
    store = MagicMock()
    metadata = MagicMock()
    metadata.document_id = "doc_test1234567890abcdef1234567890ab"
    metadata.tenant_id = "tenant_test"
    metadata.filename = "견적서.docx"
    metadata.media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    metadata.byte_length = 1024
    metadata.public_projection.return_value = {
        "document_id": metadata.document_id,
        "filename": metadata.filename,
        "media_type": metadata.media_type,
        "byte_length": metadata.byte_length,
    }
    store.put_generated_docx = AsyncMock(return_value=metadata)
    store.get_for_tenant = AsyncMock(return_value=(metadata, b"fake docx content"))
    return store


def _make_adapter() -> MagicMock:
    status_mock = MagicMock()
    status_mock.value = "completed"
    projection = MagicMock()
    projection.status = status_mock
    projection.run_id = "run_test123"
    outcome = MagicMock()
    outcome.projection = projection
    outcome.answer = "test result"
    outcome.p01_run_id = "p01_run_test123"
    outcome.p01_event_count = 2
    outcome.continuation_ref = None
    outcome.pause_id = None
    outcome.pause_expires_at = None
    outcome.trusted_request = None
    adapter = MagicMock()
    adapter.execute = AsyncMock(return_value=outcome)
    return adapter


@contextmanager
def _injected_adapter(test_client: TestClient, adapter: object):
    previous = test_client.app.state.claw_p01_adapter
    test_client.app.state.claw_p01_adapter = adapter
    try:
        yield adapter
    finally:
        test_client.app.state.claw_p01_adapter = previous


def _signed_in_client(history_store=None):
    app = create_app(
        settings=_settings(),
        history_store=history_store or MagicMock(),
        d1_binding=MagicMock(),
        r2_binding=MagicMock(),
    )
    # The D1 here is a bare double that cannot answer the block-policy read. A failed
    # read refuses the turn (#10034), so this app states what it models: no policy ledger.
    app.state.central_model_policy_store = None
    app.state.identity_shadow_store = _identity_store()
    app.state.control_plane_identity_authority = _authority()
    # The route ledger is read through the same bare double. An unread route ledger closes
    # the grade (#10034), so this app states that too: no route ledger.
    app.state.central_model_route_store = None
    client = TestClient(app, base_url="https://chat.example.test")
    client.cookies.set(
        SESSION_COOKIE,
        create_session_token(_settings(), USER_ID, canonical_session_id="session_test_a"),
        domain="chat.example.test",
        path="/",
    )
    return client


def test_removed_preview_route_ends_cleanly_for_signed_in_caller() -> None:
    client = _signed_in_client()
    resp = client.post(REMOVED_PREVIEW_PATH, json={
        "content": "견적 요청", "channel": "kakao", "action": "quote",
    })
    assert resp.status_code in (404, 405)
    get_resp = client.get(REMOVED_PREVIEW_PATH)
    assert get_resp.status_code in (404, 405)


def test_removed_preview_route_ends_cleanly_for_signed_out_caller() -> None:
    app = create_app(settings=Settings.from_values(
        runtime_mode="mock", live_enabled="false", auth_mode="off",
    ))
    client = TestClient(app, base_url="https://chat.example.test")
    resp = client.post(REMOVED_PREVIEW_PATH, json={
        "content": "견적 요청", "channel": "kakao", "action": "quote",
    })
    assert resp.status_code in (404, 405)


def test_util_preview_errors_never_reflect_caller_input() -> None:
    client = _signed_in_client()
    for field, value, code in (
        ("channel", "<script>alert('x')</script>", "invalid_channel"),
        ("action", "<img src=x onerror=alert(1)>", "invalid_action"),
    ):
        payload = {"content": "테스트 본문", "channel": "kakao", "action": "quote"}
        payload[field] = value
        resp = client.post("/api/util/quote/preview", json=payload)
        assert resp.status_code == 400
        data = resp.json()
        assert data["ok"] is False
        assert data["error"]["code"] == code
        assert value not in data["error"]["message"]
        assert "<" not in data["error"]["message"]


def test_old_run_record_and_document_still_open() -> None:
    history = _RecordingHistoryStore()
    client = _signed_in_client(history_store=history)
    client.app.state.workspace_document_store = _make_workspace_store()

    with _injected_adapter(client, _make_adapter()):
        resp = client.post(EXECUTE_PATH, json={
            "content": "가상 테스트: A업체 견적서 요청.",
            "channel": "kakao",
            "action": "quote",
            "sender_hint": "A업체",
        })
    assert resp.status_code == 200
    document_id = resp.json()["result"]["artifact"]["document_id"]
    assert document_id

    runs_resp = client.get(RUNS_PATH)
    assert runs_resp.status_code == 200
    runs = runs_resp.json()["runs"]
    assert any(
        row.get("artifact_document_id") == document_id
        or (row.get("artifact") or {}).get("document_id") == document_id
        for row in runs
    )

    download_resp = client.get(f"/api/claw/manual-intake/artifact/{document_id}")
    assert download_resp.status_code == 200
    assert len(download_resp.content) > 0

    preview_resp = client.get(f"/api/claw/manual-intake/artifact/{document_id}/preview")
    assert preview_resp.status_code == 200
    assert preview_resp.json()["preview"]["download_available"] is True
