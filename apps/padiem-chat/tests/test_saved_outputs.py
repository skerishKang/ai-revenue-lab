from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from _support.saved_outputs import (
    a11y_js,
    index_html,
    outputs_js,
    saved_outputs_migration,
    worker_py,
)
import httpx
import pytest


@pytest.fixture(autouse=True)
def _signed_in_chat(monkeypatch):
    """These Chat behavior tests run as a signed-in member."""
    from app import chat_routes

    monkeypatch.setattr(chat_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_routes, "current_user_id", lambda request: "usr_" + "7" * 32)

from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.history import PRODUCT_SCOPE_CHAT
from app.main import create_app
from app.model_policy import DEFAULT_B14_MODEL_ID, EXECUTABLE_B14_MODEL_IDS
from app.saved_outputs import (
    D1SavedOutputStore,
    MAX_OUTPUT_ROW_BYTES,
    SavedOutputRecord,
    validate_output_content,
    validate_output_id,
    validate_output_title,
)

SESSION_SECRET = "phase12-session-secret-not-a-real-credential-000000"
OWNER_ID = "usr_" + "a" * 32
OTHER_ID = "usr_" + "b" * 32
PROJECT_ID = "proj_" + "c" * 32
OTHER_PROJECT_ID = "proj_" + "d" * 32
CONVERSATION_ID = "chat_" + "e" * 32


def google_settings(**overrides):
    values = dict(
        runtime_mode="mock",
        auth_mode="google",
        public_base_url="https://chat.example.test",
        google_client_id="phase12-client.apps.googleusercontent.com",
        google_client_secret="unit-test-google-secret",
        session_secret=SESSION_SECRET,
        session_max_age_seconds=3600,
    )
    values.update(overrides)
    return Settings.from_values(**values)


class MemoryHistory:
    def __init__(self):
        self.conversations = {}
        self.projects = {}

    async def get_conversation(self, user_id, conversation_id, *, product_scope):
        row = self.conversations.get(conversation_id)
        if not row or row["user_id"] != user_id or row.get("product_scope") != product_scope:
            return None
        return {
            "id": conversation_id,
            "project_id": row.get("project_id"),
            "messages": list(row.get("messages", [])),
        }

    async def get_project(self, user_id, project_id):
        row = self.projects.get(project_id)
        if not row or row["user_id"] != user_id:
            return None
        return row


class MemorySavedOutputStore:
    def __init__(self):
        self.rows = {}
        self.trashed = {}
        self.counter = 0
        self.create_calls = 0

    async def list_outputs(self, user_id, limit=100):
        rows = [row for row in self.rows.values() if row["user_id"] == user_id]
        rows.sort(key=lambda row: row["record"].updated_at, reverse=True)
        return [row["record"] for row in rows[:limit]]

    async def get_output(self, user_id, output_id):
        row = self.rows.get(output_id)
        return row["record"] if row and row["user_id"] == user_id else None

    async def create_output(self, user_id, title, content, conversation_id=None, project_id=None):
        self.create_calls += 1
        self.counter += 1
        oid = "out_" + f"{self.counter:032x}"
        stamp = f"2026-08-25T07:10:{self.counter:02d}Z"
        record = SavedOutputRecord(
            id=oid,
            title=validate_output_title(title),
            content_text=validate_output_content(content),
            conversation_id=conversation_id,
            project_id=project_id,
            created_at=stamp,
            updated_at=stamp,
        )
        self.rows[oid] = {"user_id": user_id, "record": record}
        return record

    async def update_output_title(self, user_id, output_id, title):
        current = await self.get_output(user_id, output_id)
        if current is None:
            return None
        updated = replace(current, title=validate_output_title(title), updated_at="2026-08-25T07:20:00Z")
        self.rows[output_id]["record"] = updated
        return updated

    async def delete_output(self, user_id, output_id):
        current = await self.get_output(user_id, output_id)
        if current is None:
            return False
        del self.rows[output_id]
        return True

    async def trash_output(self, user_id, output_id):
        current = await self.get_output(user_id, output_id)
        if current is None:
            return False
        self.trashed[output_id] = {
            "user_id": user_id,
            "record": replace(current, deleted_at="2026-08-25T07:30:00Z"),
        }
        del self.rows[output_id]
        return True

    async def get_trashed_output(self, user_id, output_id):
        row = self.trashed.get(output_id)
        return row["record"] if row and row["user_id"] == user_id else None

    async def list_trashed_outputs(self, user_id, limit=100):
        rows = [row["record"] for row in self.trashed.values() if row["user_id"] == user_id]
        return rows[:limit]

    async def restore_output(self, user_id, output_id):
        row = self.trashed.get(output_id)
        if not row or row["user_id"] != user_id:
            return False
        self.rows[output_id] = {"user_id": user_id, "record": replace(row["record"], deleted_at=None)}
        del self.trashed[output_id]
        return True

    async def mark_output_purging(self, user_id, output_id):
        row = self.trashed.get(output_id)
        if not row or row["user_id"] != user_id or row["record"].purging_at:
            return False
        row["record"] = replace(row["record"], purging_at="2026-08-25T07:40:00Z")
        return True

    async def unmark_output_purging(self, user_id, output_id):
        row = self.trashed.get(output_id)
        if not row or row["user_id"] != user_id:
            return False
        row["record"] = replace(row["record"], purging_at=None)
        return True

    async def purge_output(self, user_id, output_id):
        row = self.trashed.get(output_id)
        if not row or row["user_id"] != user_id:
            return False
        del self.trashed[output_id]
        return True


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("out_" + "a" * 32, True),
        ("out_" + "A" * 32, False),
        ("out_short", False),
        (123, False),
    ],
)
def test_output_id_is_strict_hex(value, ok):
    if ok:
        assert validate_output_id(value) == value
    else:
        with pytest.raises(ValueError):
            validate_output_id(value)


def test_output_title_is_bounded_and_content_is_kept_whole():
    assert validate_output_title("  제주   여행 일정  ") == "제주 여행 일정"
    assert validate_output_content("  답변 내용  ") == "답변 내용"
    with pytest.raises(ValueError):
        validate_output_title("")
    with pytest.raises(ValueError):
        validate_output_title("x" * 101)
    # #5895-C: a saved answer keeps its whole text; there is no character
    # ceiling, only the store's own row bound.
    assert validate_output_content("x" * 200_000) == "x" * 200_000
    with pytest.raises(ValueError) as row_bound:
        validate_output_content("x" * (MAX_OUTPUT_ROW_BYTES + 1))
    assert "파일로 내려받아" in str(row_bound.value)
    with pytest.raises(ValueError):
        validate_output_content("   ")
    with pytest.raises(ValueError):
        validate_output_content("bad\x00text")


@pytest.mark.asyncio
async def test_outputs_fail_closed_without_auth_or_store():
    app = create_app(Settings.from_values())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/outputs")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "saved_outputs_unavailable"

    history = MemoryHistory()
    configured = create_app(google_settings(), history_store=history)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=configured), base_url="https://chat.example.test") as client:
        client.cookies.set(SESSION_COOKIE, create_session_token(google_settings(), OWNER_ID, canonical_session_id="session_test_a"), domain="chat.example.test", path="/")
        unavailable = await client.get("/api/outputs")
    assert unavailable.status_code == 503


@pytest.mark.asyncio
async def test_saved_output_crud_is_owner_scoped_and_list_hides_content():
    history = MemoryHistory()
    history.projects[PROJECT_ID] = {"id": PROJECT_ID, "user_id": OWNER_ID}
    history.conversations[CONVERSATION_ID] = {
        "id": CONVERSATION_ID,
        "user_id": OWNER_ID,
        "project_id": PROJECT_ID,
        "product_scope": PRODUCT_SCOPE_CHAT,
        "messages": [],
    }
    store = MemorySavedOutputStore()
    settings = google_settings()
    app = create_app(settings, history_store=history, saved_output_store=store)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://chat.example.test") as client:
        client.cookies.set(SESSION_COOKIE, create_session_token(settings, OWNER_ID, canonical_session_id="session_test_a"), domain="chat.example.test", path="/")
        created = await client.post(
            "/api/outputs",
            json={
                "title": "제주 여행 일정",
                "content": "첫째 날은 제주시에 머뭅니다.",
                "conversation_id": CONVERSATION_ID,
            },
        )
        assert created.status_code == 201
        output_id = created.json()["output"]["id"]
        assert created.json()["output"]["project_id"] == PROJECT_ID

        listing = await client.get("/api/outputs")
        assert listing.status_code == 200
        assert listing.json()["outputs"][0]["id"] == output_id
        assert "content" not in listing.json()["outputs"][0]
        assert "첫째 날" not in json.dumps(listing.json(), ensure_ascii=False)

        detail = await client.get(f"/api/outputs/{output_id}")
        assert detail.status_code == 200
        assert detail.json()["output"]["content"] == "첫째 날은 제주시에 머뭅니다."

        renamed = await client.patch(f"/api/outputs/{output_id}", json={"title": "제주 가족여행"})
        assert renamed.status_code == 200
        assert renamed.json()["output"]["title"] == "제주 가족여행"

        client.cookies.set(SESSION_COOKIE, create_session_token(settings, OTHER_ID, canonical_session_id="session_test_a"), domain="chat.example.test", path="/")
        assert (await client.get(f"/api/outputs/{output_id}")).status_code == 404
        assert (await client.patch(f"/api/outputs/{output_id}", json={"title": "침범"})).status_code == 404
        assert (await client.delete(f"/api/outputs/{output_id}")).status_code == 404

        client.cookies.set(SESSION_COOKIE, create_session_token(settings, OWNER_ID, canonical_session_id="session_test_a"), domain="chat.example.test", path="/")
        deleted = await client.delete(f"/api/outputs/{output_id}")
        assert deleted.status_code == 200 and deleted.json()["deleted"] is True
        assert CONVERSATION_ID in history.conversations
        assert PROJECT_ID in history.projects


@pytest.mark.asyncio
async def test_provenance_ids_are_server_verified_before_save():
    history = MemoryHistory()
    history.projects[PROJECT_ID] = {"id": PROJECT_ID, "user_id": OWNER_ID}
    history.projects[OTHER_PROJECT_ID] = {"id": OTHER_PROJECT_ID, "user_id": OWNER_ID}
    history.conversations[CONVERSATION_ID] = {
        "id": CONVERSATION_ID,
        "user_id": OWNER_ID,
        "project_id": PROJECT_ID,
        "product_scope": PRODUCT_SCOPE_CHAT,
        "messages": [],
    }
    store = MemorySavedOutputStore()
    settings = google_settings()
    app = create_app(settings, history_store=history, saved_output_store=store)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://chat.example.test") as client:
        client.cookies.set(SESSION_COOKIE, create_session_token(settings, OWNER_ID, canonical_session_id="session_test_a"), domain="chat.example.test", path="/")
        mismatch = await client.post(
            "/api/outputs",
            json={
                "title": "잘못된 연결",
                "content": "내용",
                "conversation_id": CONVERSATION_ID,
                "project_id": OTHER_PROJECT_ID,
            },
        )
        missing = await client.post(
            "/api/outputs",
            json={
                "title": "없는 대화",
                "content": "내용",
                "conversation_id": "chat_" + "f" * 32,
            },
        )
    assert mismatch.status_code == 404
    assert missing.status_code == 404
    assert store.create_calls == 0


@pytest.mark.asyncio
async def test_saved_output_body_boundary_is_the_route_limit_one_byte_over_is_refused():
    """2026-11-02 한도 감사 1번 — 본문 입력이 행 한도(2MB)와 정렬됐다는 경계 계약.

    정확히 본문 상한 = 201 통과, +1바이트 = 96KB 시절과 같은 422/invalid_saved_output.
    """
    from app.saved_output_routes import MAX_OUTPUT_BODY_BYTES

    history = MemoryHistory()
    store = MemorySavedOutputStore()
    settings = google_settings()
    app = create_app(settings, history_store=history, saved_output_store=store)
    prefix = b'{"title":"t","content":"'
    suffix = b'"}'
    content_len = MAX_OUTPUT_BODY_BYTES - len(prefix) - len(suffix)
    body = prefix + b"a" * content_len + suffix
    assert len(body) == MAX_OUTPUT_BODY_BYTES
    assert content_len <= MAX_OUTPUT_ROW_BYTES  # 행 한도도 통과해야 201이 나온다
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://chat.example.test") as client:
        client.cookies.set(SESSION_COOKIE, create_session_token(settings, OWNER_ID, canonical_session_id="session_test_a"), domain="chat.example.test", path="/")
        ok = await client.post("/api/outputs", content=body, headers={"Content-Type": "application/json"})
        assert ok.status_code == 201, ok.text
        assert len(ok.json()["output"]["content"]) == content_len
        over = prefix + b"a" * (content_len + 1) + suffix
        assert len(over) == MAX_OUTPUT_BODY_BYTES + 1
        refused = await client.post("/api/outputs", content=over, headers={"Content-Type": "application/json"})
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "invalid_saved_output"


@pytest.mark.asyncio
async def test_saved_output_is_not_automatic_chat_context():
    secret = "SAVED-OUTPUT-SECRET-MUST-NOT-ENTER-MODEL-CONTEXT"
    store = MemorySavedOutputStore()
    await store.create_output(OWNER_ID, "private", secret)
    seen = {}

    async def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "새 답변"}}],
            "business14": {
                "request_id": "b14req_outputs",
                "route_mode": "auto",
                "selected_model": "openrouter/free",
                "selected_provider": "OpenRouter",
            },
        })

    app = create_app(
        Settings(runtime_mode="b14", b14_base_url="https://b14.example"),
        transport=httpx.MockTransport(handler),
        saved_output_store=store,
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/chat", json={"messages": [{"role": "user", "content": "새 질문"}]})
    if DEFAULT_B14_MODEL_ID in EXECUTABLE_B14_MODEL_IDS:
        assert response.status_code == 200
        assert secret not in json.dumps(seen["body"], ensure_ascii=False)
        assert seen["body"]["messages"][-1] == {"role": "user", "content": "새 질문"}
    else:
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "tier_unavailable"
        assert seen == {}
        assert secret not in response.text


@pytest.mark.asyncio
async def test_document_chat_does_not_create_saved_output_implicitly():
    store = MemorySavedOutputStore()
    app = create_app(Settings(runtime_mode="mock"), saved_output_store=store)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/chat",
            json={
                "messages": [{"role": "user", "content": "이 문서를 요약해줘"}],
                "attachments": [{
                    "type": "document",
                    "name": "private.txt",
                    "media_type": "text/plain",
                    "text": "ATTACHMENT-CONTENT-IS-NOT-A-SAVED-OUTPUT",
                }],
            },
        )
    assert response.status_code == 200
    assert store.rows == {}


class FakeStatement:
    def __init__(self, db, sql):
        self.db = db
        self.sql = sql
        self.values = ()

    def bind(self, *values):
        self.values = values
        self.db.binds.append((self.sql, values))
        return self

    async def first(self):
        if "COUNT(*) AS output_count" in self.sql:
            return {"output_count": 0}
        return None

    async def run(self):
        return {"results": []}


class FakeDB:
    def __init__(self):
        self.sql = []
        self.binds = []

    def prepare(self, sql):
        self.sql.append(sql)
        return FakeStatement(self, sql)


@pytest.mark.asyncio
async def test_d1_saved_output_content_is_bound_not_interpolated_into_sql():
    db = FakeDB()
    store = D1SavedOutputStore(db)
    secret = "PRIVATE SAVED ANSWER CONTENT"
    created = await store.create_output(OWNER_ID, "제목", secret, CONVERSATION_ID, PROJECT_ID)
    assert created.content_text == secret
    sql_text = "\n".join(db.sql)
    assert secret not in sql_text
    assert OWNER_ID not in sql_text
    assert any(secret in values for _, values in db.binds)
    assert any(CONVERSATION_ID in values and PROJECT_ID in values for _, values in db.binds)


def test_saved_outputs_ui_is_additive_and_truthful():
    root = Path(__file__).resolve().parents[1]
    repo = root.parents[1]
    html = index_html()
    js = outputs_js()
    a11y = a11y_js()
    worker = worker_py()

    assert '<link rel="stylesheet" href="./outputs.css" />' in html
    assert '<script src="./outputs.js"></script>' in html
    # #4462: the sidebar saved-answers button/section leave the visible IA.
    # 수아 11-24: the per-answer save entry is restored inside the existing
    # "기타(···)" menu, shown only when the saved-answers store is usable.
    # Saved data, the dialog, copy/download and the /api/outputs contract are
    # preserved untouched.
    assert 'id="outputsNavButton"' not in html
    assert 'id="outputsSection"' not in html
    assert 'id="savedOutputDialog"' in html
    assert 'fetch("/api/outputs"' in js
    assert 'moreMenu.appendChild(save)' in js
    assert '"answer-action answer-copy"' in js and '"answer-action answer-download"' in js
    assert "window.PadiemAnswerCopy || window.SharedAnswerCopy" in js
    assert "copyText(text)" in js
    assert "navigator.clipboard" not in js and "document.execCommand" not in js
    assert "new Blob([text]" in js and "URL.createObjectURL" in js and "URL.revokeObjectURL" in js
    assert 'save.hidden = !outputsReady' in js
    assert "window.confirm(" not in js
    assert "PadiemConfirmDialog.confirm" in js
    assert 'dialog.id = "confirmDialog"' in a11y
    assert "innerHTML" not in js
    assert "D1SavedOutputStore" in worker
    assert "worker_app = create_app(" in worker
    for required_arg in (
        "settings=settings",
        "history_store=history_store",
        "d1_binding=db_binding",
        "r2_binding=r2_binding",
        "web_transport=web_transport",
    ):
        assert required_arg in worker

    from style_contract import assert_phase1_styles_match
    assert_phase1_styles_match(
        root / "static/styles.css",
        repo / "reference/business-62-padiem-chat-v1/styles.css",
    )
    assert (root / "static/outputs.css").is_file()


def test_saved_outputs_are_reachable_from_library_tab_without_sidebar_entry():
    root = Path(__file__).resolve().parents[1]
    html = index_html()
    js = outputs_js()
    library = (root / "static/library.js").read_text(encoding="utf-8")

    # #4462 menu simplification stays: no sidebar saved-answers entry or section.
    sidebar = html.split('<aside class="sidebar"', 1)[1].split("</aside>", 1)[0]
    assert 'id="outputsNavButton"' not in sidebar
    assert 'id="outputsSection"' not in sidebar
    assert 'id="outputsList"' not in sidebar

    # The Library has a real '저장한 답변' tab and panel wired to the existing list.
    library_view = html.split('id="libraryView"', 1)[1].split('id="conversation"', 1)[0]
    assert 'id="libraryOutputsTab"' in library_view
    assert 'role="tab"' in library_view.split('id="libraryOutputsTab"', 1)[0].split("<button", 1)[-1]
    assert 'aria-controls="libraryOutputsPanel"' in library_view
    assert 'id="libraryOutputsPanel"' in library_view
    assert 'role="tabpanel"' in library_view.split('id="libraryOutputsPanel"', 1)[0].split("<div", 1)[-1]
    assert 'id="librarySavedSection"' in library_view
    assert 'id="librarySavedList"' in library_view
    assert 'id="librarySavedEmpty"' in library_view
    assert 'id="savedOutputDialog"' in html

    # outputs.js targets the Library tab DOM and reloads when the tab opens.
    assert 'getElementById("librarySavedList")' in js
    assert 'getElementById("librarySavedSection")' in js
    assert 'getElementById("librarySavedEmpty")' in js
    assert 'padiem:library-saved-open' in js
    # library.js selects the tab, shows its panel, and tells outputs.js to load.
    assert 'getElementById("libraryOutputsTab")' in library
    assert 'getElementById("libraryOutputsPanel")' in library
    assert 'padiem:library-saved-open' in library


def test_migration_is_plain_text_owner_scoped_storage_only():
    migration = saved_outputs_migration()
    assert "CREATE TABLE IF NOT EXISTS saved_outputs" in migration
    assert "content_text TEXT NOT NULL" in migration
    assert "REFERENCES users(id)" in migration
    assert "REFERENCES conversations(id) ON DELETE SET NULL" in migration
    assert "REFERENCES projects(id) ON DELETE SET NULL" in migration
    assert "BLOB" not in migration.upper()
    assert "base64" not in migration.lower()
