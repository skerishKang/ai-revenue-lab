"""Network-free tests for durable explicitly user-approved Claw memory (#2331)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.testclient import TestClient

from app.app_factory import create_app
from app.approved_memory import (
    MAX_APPROVED_MEMORIES,
    ApprovedMemoryError,
    D1ApprovedMemoryStore,
    canonicalize_proposal,
)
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

APPROVE_PATH = "/api/claw/memory/approve"
REJECT_PATH = "/api/claw/memory/reject"
LIST_PATH = "/api/claw/memory"

SIGNED_IN_USER_ID = "usr_" + "7" * 32
OTHER_USER_ID = "usr_" + "f" * 32


def _google_settings(**overrides) -> Settings:
    values = {
        "runtime_mode": "mock",
        "auth_mode": "google",
        "public_base_url": "https://chat.example.test",
        "google_client_id": "claw-memory-client.apps.googleusercontent.com",
        "google_client_secret": "claw-memory-google-secret",
        "session_secret": "claw-memory-session-secret-not-a-real-cred-00",
        "session_max_age_seconds": 3600,
    }
    values.update(overrides)
    return Settings.from_values(**values)


def _make_identity_shadow_store(**overrides) -> MagicMock:
    store = MagicMock()
    now = datetime.now(timezone.utc)
    values = {
        "product_user_id": SIGNED_IN_USER_ID,
        "canonical_subject_id": "subject_test",
        "auth_session_id": "session_test123",
        "session_revision": 1,
        "session_state": "active",
        "session_expires_at": now + timedelta(hours=1),
        "observed_at": now,
    }
    values.update(overrides)
    record = IdentityShadowRecord(**values)
    store.load_projection = AsyncMock(return_value=record)
    return store


def _make_auth_session_snapshot(**overrides) -> AuthSessionSnapshot:
    now = datetime.now(timezone.utc)
    values = {
        "session_id": "session_test123",
        "product_id": PADIEM_CHAT_PRODUCT_ID,
        "subject": CanonicalSubjectRef(SubjectType.USER, "subject_test"),
        "issued_at": now - timedelta(hours=1),
        "expires_at": now + timedelta(hours=1),
        "state": AuthSessionState.ACTIVE,
        "revision": 1,
        "tenant_id": "tenant_test",
    }
    values.update(overrides)
    return AuthSessionSnapshot(**values)


def _make_authority(snapshot=None) -> MagicMock:
    authority = MagicMock()
    authority.resolve_auth_session = AsyncMock(
        return_value=snapshot if snapshot is not None else _make_auth_session_snapshot()
    )
    return authority


class _InMemoryApprovedStore:
    """Route-level fake: owner/workspace-scoped, hard-bounded, no real D1."""

    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}
        self.approve_calls = 0

    async def approve_memory(self, *, user_id, workspace_id, proposal) -> dict:
        from datetime import datetime as _dt, timezone as _tz

        self.approve_calls += 1
        now = _dt.now(_tz.utc).isoformat()
        memory_id = "mem_" + f"{len(self.rows):032x}"[-32:].replace(" ", "0")
        # Ensure unique hex suffix even for many rows.
        memory_id = "mem_" + ("%032x" % (len(self.rows) + 1))
        row = {
            "memory_id": memory_id,
            "workspace_id": workspace_id,
            "memory_type": proposal.memory_type,
            "name": proposal.name,
            "note": proposal.note,
            "source_channel": proposal.source_channel,
            "status": "approved",
            "created_at": now,
            "updated_at": now,
            "_user_id": user_id,
            "_workspace_id": workspace_id,
        }
        self.rows[memory_id] = row
        return {k: v for k, v in row.items() if not k.startswith("_")}

    async def list_approved_memories(self, *, user_id, workspace_id, limit=MAX_APPROVED_MEMORIES):
        bounded = max(1, min(int(limit), MAX_APPROVED_MEMORIES))
        matched = [
            {k: v for k, v in row.items() if not k.startswith("_")}
            for row in self.rows.values()
            if row["_user_id"] == user_id and row["_workspace_id"] == workspace_id
            and not row.get("deleted_at")
        ]
        return matched[:bounded]

    async def get_approved_memory(self, *, user_id, workspace_id, memory_id):
        row = self.rows.get(memory_id)
        if (row is None or row["_user_id"] != user_id
                or row["_workspace_id"] != workspace_id or row.get("deleted_at")):
            return None
        return {k: v for k, v in row.items() if not k.startswith("_")}
    async def update_approved_memory(self, *, user_id, workspace_id, memory_id, edit):
        row = self.rows.get(memory_id)
        if (row is None or row["_user_id"] != user_id
                or row["_workspace_id"] != workspace_id or row.get("deleted_at")):
            return None
        row.update(name=edit.name, note=edit.note, updated_at=datetime.now(timezone.utc).isoformat())
        return {k: v for k, v in row.items() if not k.startswith("_")}

    async def trash_approved_memory(self, *, user_id, workspace_id, memory_id):
        row = self.rows.get(memory_id)
        if row is None or row["_user_id"] != user_id or row["_workspace_id"] != workspace_id:
            return False
        if not row.get("deleted_at"):
            row["deleted_at"] = datetime.now(timezone.utc).isoformat()
        # Same contract as D1ApprovedMemoryStore: trashing an already trashed row is success.
        return True

    async def delete_approved_memory(self, *, user_id, workspace_id, memory_id):
        row = self.rows.get(memory_id)
        if row is None or row["_user_id"] != user_id or row["_workspace_id"] != workspace_id:
            return False
        del self.rows[memory_id]
        return True


def _memory_client(store, *, user_id: str = SIGNED_IN_USER_ID) -> TestClient:
    settings = _google_settings()
    app = create_app(settings=settings, history_store=MagicMock(), approved_memory_store=store)
    app.state.identity_shadow_store = _make_identity_shadow_store(product_user_id=user_id)
    app.state.control_plane_identity_authority = _make_authority()
    client = TestClient(app, base_url="https://chat.example.test")
    client.cookies.set(
        SESSION_COOKIE,

        create_session_token(settings, user_id, canonical_session_id="session_test_a"),

        domain="chat.example.test",
        path="/",
    )
    return client


def _anonymous_client(store) -> TestClient:
    settings = _google_settings()
    app = create_app(settings=settings, history_store=MagicMock(), approved_memory_store=store)
    app.state.identity_shadow_store = _make_identity_shadow_store()
    app.state.control_plane_identity_authority = _make_authority()
    return TestClient(app, base_url="https://chat.example.test")


_VALID_PROPOSAL = {"type": "customer_contact_candidate", "name": "A업체", "note": "채널 kakao 잠재 고객", "source_channel": "kakao"}


def test_routes_are_registered() -> None:
    app = create_app(Settings.from_values(runtime_mode="mock", live_enabled="false", auth_mode="off"))
    paths = {getattr(route, "path", None) for route in app.routes}
    assert "/api/claw/memory/approve" in paths
    assert "/api/claw/memory/reject" in paths
    assert "/api/claw/memory" in paths
    assert "/api/claw/memory/{memory_id}" in paths


def test_explicit_approval_persists_and_lists_for_same_owner() -> None:
    store = _InMemoryApprovedStore()
    client = _memory_client(store)
    resp = client.post(APPROVE_PATH, json={"proposal": dict(_VALID_PROPOSAL), "approved": True})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["memory"]["name"] == "A업체"
    assert body["memory"]["status"] == "approved"
    assert body["memory"]["memory_id"].startswith("mem_")

    listed = client.get(LIST_PATH)
    assert listed.status_code == 200
    memories = listed.json()["memories"]
    assert len(memories) == 1
    assert memories[0]["memory_id"] == body["memory"]["memory_id"]

    detail = client.get(f"/api/claw/memory/{body['memory']['memory_id']}")
    assert detail.status_code == 200
    assert detail.json()["memory"]["name"] == "A업체"


def test_same_proposal_without_explicit_approval_creates_no_row() -> None:
    store = _InMemoryApprovedStore()
    client = _memory_client(store)
    # Missing approval flag.
    resp = client.post(APPROVE_PATH, json={"proposal": dict(_VALID_PROPOSAL)})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "explicit_approval_required"
    # Explicit False is also rejected.
    resp2 = client.post(APPROVE_PATH, json={"proposal": dict(_VALID_PROPOSAL), "approved": False})
    assert resp2.status_code == 400
    assert store.approve_calls == 0
    assert client.get(LIST_PATH).json()["memories"] == []


def test_preview_does_not_create_approved_memory_row() -> None:
    store = _InMemoryApprovedStore()
    client = _memory_client(store)
    preview = client.post(
        "/api/util/quote/preview",
        json={"content": "견적 요청 테스트.", "channel": "kakao", "action": "quote", "sender_hint": "A업체"},
    )
    assert preview.status_code == 200
    assert store.approve_calls == 0
    assert client.get(LIST_PATH).json()["memories"] == []


def test_rejection_creates_no_durable_row() -> None:
    store = _InMemoryApprovedStore()
    client = _memory_client(store)
    resp = client.post(REJECT_PATH, json={"proposal": dict(_VALID_PROPOSAL)})
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "persisted": False}
    assert store.approve_calls == 0
    assert client.get(LIST_PATH).json()["memories"] == []


def test_anonymous_cannot_approve_list_or_read() -> None:
    store = _InMemoryApprovedStore()
    client = _anonymous_client(store)
    assert client.post(APPROVE_PATH, json={"proposal": dict(_VALID_PROPOSAL), "approved": True}).status_code == 401
    assert client.post(REJECT_PATH, json={"proposal": dict(_VALID_PROPOSAL)}).status_code == 401
    assert client.get(LIST_PATH).status_code == 401
    assert client.get("/api/claw/memory/mem_" + "0" * 32).status_code == 401
    assert store.approve_calls == 0


def test_owner_isolation_and_nondisclosing_detail() -> None:
    store = _InMemoryApprovedStore()
    owner_a = _memory_client(store, user_id=SIGNED_IN_USER_ID)
    owner_b = _memory_client(store, user_id=OTHER_USER_ID)
    created = owner_a.post(APPROVE_PATH, json={"proposal": dict(_VALID_PROPOSAL), "approved": True}).json()["memory"]
    memory_id = created["memory_id"]

    # Owner B lists nothing and cannot observe owner A memory.
    assert owner_b.get(LIST_PATH).json()["memories"] == []
    foreign = owner_b.get(f"/api/claw/memory/{memory_id}")
    missing = owner_b.get("/api/claw/memory/mem_" + "1" * 32)
    assert foreign.status_code == 404
    assert missing.status_code == 404
    assert foreign.json() == missing.json()
    assert foreign.json() == {"ok": False, "error": {"code": "approved_memory_not_found", "message": "메모리를 찾을 수 없습니다."}}
    assert OTHER_USER_ID not in owner_a.get(LIST_PATH).text
    assert SIGNED_IN_USER_ID not in owner_b.get(LIST_PATH).text


def test_hard_list_bound() -> None:
    store = _InMemoryApprovedStore()
    client = _memory_client(store)
    for i in range(5):
        proposal = {"type": "organization_candidate", "name": f"업체{i}", "source_channel": "email"}
        assert client.post(APPROVE_PATH, json={"proposal": proposal, "approved": True}).status_code == 200
    resp = client.get(f"{LIST_PATH}?limit=9999")
    assert resp.status_code == 200
    assert len(resp.json()["memories"]) <= MAX_APPROVED_MEMORIES
    assert client.get(f"{LIST_PATH}?limit=abc").status_code == 400
    assert client.get(f"{LIST_PATH}?limit=0").status_code == 400


def test_malformed_and_oversized_proposal_fails_closed() -> None:
    store = _InMemoryApprovedStore()
    client = _memory_client(store)
    assert client.post(APPROVE_PATH, json={"proposal": {"type": "bad type!", "name": "A"}, "approved": True}).status_code == 400
    assert client.post(APPROVE_PATH, json={"proposal": {"type": "t", "name": "   "}, "approved": True}).status_code == 400
    assert client.post(APPROVE_PATH, json={"proposal": {"type": "t", "name": "A" * 500}, "approved": True}).status_code == 400
    assert client.post(APPROVE_PATH, json={"proposal": {"type": "t", "name": "A", "note": "n" * 5000}, "approved": True}).status_code == 400
    assert client.post(APPROVE_PATH, json={"proposal": {"type": "t", "name": "A", "source_channel": "evil"}, "approved": True}).status_code == 400
    assert client.post(APPROVE_PATH, json={"proposal": "not-a-dict", "approved": True}).status_code == 400
    assert store.approve_calls == 0


def test_caller_supplied_owner_fields_forbidden() -> None:
    store = _InMemoryApprovedStore()
    client = _memory_client(store)
    smuggled = dict(_VALID_PROPOSAL, user_id=OTHER_USER_ID)
    assert client.post(APPROVE_PATH, json={"proposal": smuggled, "approved": True}).status_code == 400
    assert client.post(APPROVE_PATH, json={"proposal": dict(_VALID_PROPOSAL), "approved": True, "user_id": OTHER_USER_ID}).status_code == 400
    assert client.post(APPROVE_PATH, json={"proposal": dict(_VALID_PROPOSAL), "approved": True, "tenant_id": "tenant_evil"}).status_code == 400
    assert store.approve_calls == 0


def test_storage_failure_fails_closed_without_claiming_persistence() -> None:
    class _FailingStore(_InMemoryApprovedStore):
        async def approve_memory(self, **kwargs):
            raise RuntimeError("d1 write down")

        async def list_approved_memories(self, **kwargs):
            raise RuntimeError("d1 read down")

    client = _memory_client(_FailingStore())
    resp = client.post(APPROVE_PATH, json={"proposal": dict(_VALID_PROPOSAL), "approved": True})
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "approved_memory_write_failed"
    assert "memory_id" not in resp.text
    assert client.get(LIST_PATH).status_code == 503


def test_missing_store_fails_closed() -> None:
    settings = _google_settings()
    app = create_app(settings=settings, history_store=MagicMock(), approved_memory_store=None)
    # Explicitly unbind: no D1-derived store in this unit composition.
    app.state.approved_memory_store = None
    app.state.identity_shadow_store = _make_identity_shadow_store()
    app.state.control_plane_identity_authority = _make_authority()
    client = TestClient(app, base_url="https://chat.example.test")

    client.cookies.set(SESSION_COOKIE, create_session_token(settings, SIGNED_IN_USER_ID, canonical_session_id="session_test_a"), domain="chat.example.test", path="/")

    assert client.post(APPROVE_PATH, json={"proposal": dict(_VALID_PROPOSAL), "approved": True}).status_code == 503
    assert client.get(LIST_PATH).status_code == 503


def test_no_sensitive_material_in_projection() -> None:
    store = _InMemoryApprovedStore()
    client = _memory_client(store)
    hostile = dict(
        _VALID_PROPOSAL,
        raw_content="Pasted secret raw text",
        prompt="prompt bytes",
        reasoning="hidden reasoning",
        secret="provider-secret-value",
        session_cookie="session-cookie-value",
        oauth_token="oauth-token-value",
        object_key="workspaces/tenant/object",
        artifact_bytes="bytes",
    )
    resp = client.post(APPROVE_PATH, json={"proposal": hostile, "approved": True})
    assert resp.status_code == 200
    text = resp.text + client.get(LIST_PATH).text
    for marker in ("Pasted secret raw text", "hidden reasoning", "provider-secret-value", "session-cookie-value", "oauth-token-value", "workspaces/tenant"):
        assert marker not in text
    memory = resp.json()["memory"]
    assert set(memory) == {"memory_id", "workspace_id", "memory_type", "name", "note", "source_channel", "status", "created_at", "updated_at"}


def test_model_output_alone_cannot_self_approve() -> None:
    # No signed-in session: even a well-formed approved payload is rejected.
    store = _InMemoryApprovedStore()
    client = _anonymous_client(store)
    resp = client.post(APPROVE_PATH, json={"proposal": dict(_VALID_PROPOSAL), "approved": True})
    assert resp.status_code == 401
    assert store.approve_calls == 0


def test_invalid_memory_id_and_unavailable_store_shapes() -> None:
    store = _InMemoryApprovedStore()
    client = _memory_client(store)
    assert client.get("/api/claw/memory/not-a-memory-id").status_code == 400


def test_anonymous_phase_a_reply_and_summary_unchanged() -> None:
    # #9663 stage 4: previews require sign-in now (Util route). Anonymous
    # callers are refused; signed-in reply/summary previews are unchanged.
    settings = Settings.from_values(runtime_mode="mock", live_enabled="false", auth_mode="off")
    app = create_app(settings=settings)
    client = TestClient(app)
    for action in ("reply", "summary"):
        resp = client.post(
            "/api/util/quote/preview",
            json={"content": "Phase A 내용.", "channel": "sms", "action": action},
        )
        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "unauthorized"
    signed = _memory_client(_InMemoryApprovedStore())
    for action in ("reply", "summary"):
        resp = signed.post(
            "/api/util/quote/preview",
            json={"content": "Phase A 내용.", "channel": "sms", "action": action},
        )
        assert resp.status_code == 200
        assert resp.json()["ok"] is True


# ── Direct D1 store tests (prepared binds only, no DDL at runtime) ───────────


class _MemoryStatement:
    def __init__(self, db, sql):
        self.db = db
        self.sql = sql
        self.values: tuple = ()

    def bind(self, *values):
        self.values = values
        return self

    async def first(self):
        if self.sql.startswith("SELECT id, workspace_id, memory_type"):
            memory_id, user_id, workspace_id = self.values
            for row in self.db.rows:
                if row["id"] == memory_id and row["user_id"] == user_id and row["workspace_id"] == workspace_id:
                    return {k: v for k, v in row.items() if k != "user_id"}
            return None
        return None

    async def run(self):
        self.db.bound.append((self.sql, self.values))
        if self.sql.startswith("INSERT INTO claw_approved_memory"):
            cols = ("id", "user_id", "workspace_id", "memory_type", "name", "note", "source_channel", "status", "created_at", "updated_at")
            # status is a literal in SQL text; values exclude it.
            (memory_id, user_id, workspace_id, memory_type, name, note, source_channel, created_at, updated_at) = self.values
            self.db.rows.append({
                "id": memory_id, "user_id": user_id, "workspace_id": workspace_id,
                "memory_type": memory_type, "name": name, "note": note,
                "source_channel": source_channel, "status": "approved",
                "created_at": created_at, "updated_at": updated_at,
            })
            return {"results": []}
        if self.sql.startswith("SELECT id, workspace_id, memory_type"):
            user_id, workspace_id, limit = self.values
            rows = [r for r in self.db.rows if r["user_id"] == user_id and r["workspace_id"] == workspace_id]
            rows.sort(key=lambda r: r["created_at"], reverse=True)
            return {"results": [{k: v for k, v in r.items() if k != "user_id"} for r in rows[:limit]]}
        if self.sql.startswith("UPDATE claw_approved_memory"):
            name, note, updated_at, memory_id, user_id, workspace_id = self.values
            for row in self.db.rows:
                if row["id"] == memory_id and row["user_id"] == user_id and row["workspace_id"] == workspace_id:
                    row.update({"name": name, "note": note, "updated_at": updated_at})
            return {"results": []}
        if self.sql.startswith("DELETE FROM claw_approved_memory"):
            memory_id, user_id, workspace_id = self.values
            self.db.rows = [
                r for r in self.db.rows
                if not (r["id"] == memory_id and r["user_id"] == user_id and r["workspace_id"] == workspace_id)
            ]
            return {"results": []}
        return {"results": []}


class _MemoryD1:
    def __init__(self):
        self.rows: list[dict] = []
        self.bound: list[tuple] = []
        self.prepared: list[str] = []

    def prepare(self, sql):
        self.prepared.append(sql)
        return _MemoryStatement(self, sql)


@pytest.mark.asyncio
async def test_d1_approve_lists_owner_workspace_scoped_and_bounded() -> None:
    store = D1ApprovedMemoryStore(_MemoryD1())
    proposal = canonicalize_proposal(dict(_VALID_PROPOSAL))
    created = await store.approve_memory(user_id="usr_owner", workspace_id="ws_1", proposal=proposal)
    assert created["memory_id"].startswith("mem_")
    assert created["workspace_id"] == "ws_1"
    other = canonicalize_proposal({"type": "organization_candidate", "name": "B", "source_channel": "email"})
    await store.approve_memory(user_id="usr_other", workspace_id="ws_1", proposal=other)
    await store.approve_memory(user_id="usr_owner", workspace_id="ws_2", proposal=other)
    own = await store.list_approved_memories(user_id="usr_owner", workspace_id="ws_1", limit=999)
    assert len(own) == 1
    assert len(await store.list_approved_memories(user_id="usr_owner", workspace_id="ws_1", limit=999)) <= MAX_APPROVED_MEMORIES
    assert all("user_id" not in row for row in own)
    assert all("usr_owner" not in sql and "ws_1" not in sql for sql in store.db.prepared)


@pytest.mark.asyncio
async def test_d1_detail_is_nondisclosing_for_foreign_record() -> None:
    store = D1ApprovedMemoryStore(_MemoryD1())
    created = await store.approve_memory(
        user_id="usr_owner", workspace_id="ws_1", proposal=canonicalize_proposal(dict(_VALID_PROPOSAL))
    )
    assert await store.get_approved_memory(user_id="usr_owner", workspace_id="ws_1", memory_id=created["memory_id"]) is not None
    assert await store.get_approved_memory(user_id="usr_other", workspace_id="ws_1", memory_id=created["memory_id"]) is None
    assert await store.get_approved_memory(user_id="usr_owner", workspace_id="ws_2", memory_id=created["memory_id"]) is None


def test_migration_011_is_additive_and_public_safe() -> None:
    migration = (Path(__file__).resolve().parents[1] / "migrations" / "011_claw_approved_memory.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS claw_approved_memory" in migration
    assert "user_id TEXT NOT NULL" in migration
    assert "workspace_id TEXT NOT NULL" in migration
    for forbidden in ("raw_content", "prompt", "secret", "token", "cookie", "object_key"):
        assert forbidden not in migration.lower()


def test_no_runtime_ddl_or_retrieval_machinery_in_new_modules() -> None:
    for filename in ("approved_memory.py", "claw_memory_routes.py"):
        source = (Path(__file__).resolve().parents[1] / "app" / filename).read_text(encoding="utf-8")
        assert "CREATE TABLE" not in source
        for forbidden in ("embedding", "vector_db", "rag_", "cosine", "top_k", "top-k"):
            assert forbidden not in source.lower()
    migration_names = sorted(p.name for p in (Path(__file__).resolve().parents[1] / "migrations").glob("*.sql"))
    assert "011_claw_approved_memory.sql" in migration_names
    # 010_claw_task_alert.sql is a separately reserved migration (#2328) and is
    # intentionally not asserted absent here; #2331 owns only migration 011.


def _memory_client_with_identity_state(store, *, shadow_store, authority) -> TestClient:
    settings = _google_settings()
    app = create_app(settings=settings, history_store=MagicMock(), approved_memory_store=store)
    app.state.identity_shadow_store = shadow_store
    app.state.control_plane_identity_authority = authority
    client = TestClient(app, base_url="https://chat.example.test")
    client.cookies.set(
        SESSION_COOKIE,

        create_session_token(settings, SIGNED_IN_USER_ID, canonical_session_id="session_test_a"),

        domain="chat.example.test",
        path="/",
    )
    return client


class _CountingMemoryStore(_InMemoryApprovedStore):
    def __init__(self) -> None:
        super().__init__()
        self.list_calls = 0
        self.get_calls = 0

    async def list_approved_memories(self, **kwargs):
        self.list_calls += 1
        return await super().list_approved_memories(**kwargs)

    async def get_approved_memory(self, **kwargs):
        self.get_calls += 1
        return await super().get_approved_memory(**kwargs)


def test_configured_canonical_workspace_failure_stops_all_memory_io() -> None:
    store = _CountingMemoryStore()
    shadow_store = _make_identity_shadow_store()
    shadow_store.load_projection = AsyncMock(
        side_effect=RuntimeError("canonical workspace authority down"))
    client = _memory_client_with_identity_state(
        store,
        shadow_store=shadow_store,
        authority=_make_authority(),
    )

    approved = client.post(
        APPROVE_PATH,
        json={"proposal": dict(_VALID_PROPOSAL), "approved": True},
    )
    listed = client.get(LIST_PATH)
    detail = client.get("/api/claw/memory/mem_" + "0" * 32)

    for response in (approved, listed, detail):
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "approved_memory_authority_unavailable"
    assert store.approve_calls == 0
    assert store.list_calls == 0
    assert store.get_calls == 0


def test_configured_canonical_session_without_tenant_fails_closed() -> None:
    store = _CountingMemoryStore()
    client = _memory_client_with_identity_state(
        store,
        shadow_store=_make_identity_shadow_store(),
        authority=_make_authority(_make_auth_session_snapshot(tenant_id=None)),
    )
    response = client.post(
        APPROVE_PATH,
        json={"proposal": dict(_VALID_PROPOSAL), "approved": True},
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "approved_memory_authority_unavailable"
    assert store.approve_calls == 0


@pytest.mark.parametrize(
    ("shadow_store", "authority"),
    [
        (_make_identity_shadow_store(), None),
        (None, _make_authority()),
    ],
)
def test_partial_canonical_workspace_configuration_fails_closed(shadow_store, authority) -> None:
    store = _CountingMemoryStore()
    client = _memory_client_with_identity_state(
        store,
        shadow_store=shadow_store,
        authority=authority,
    )
    response = client.post(
        APPROVE_PATH,
        json={"proposal": dict(_VALID_PROPOSAL), "approved": True},
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "approved_memory_authority_unavailable"
    assert store.approve_calls == 0


def test_legacy_deployment_with_no_canonical_components_keeps_owner_fallback() -> None:
    store = _CountingMemoryStore()
    client = _memory_client_with_identity_state(
        store,
        shadow_store=None,
        authority=None,
    )
    response = client.post(
        APPROVE_PATH,
        json={"proposal": dict(_VALID_PROPOSAL), "approved": True},
    )
    assert response.status_code == 200
    assert response.json()["memory"]["workspace_id"] == f"owner:{SIGNED_IN_USER_ID}"
    assert store.approve_calls == 1


# ---------------------------------------------------------------------------
# #8981 first PR: the owner can edit (name/note) and delete an approved memory.
# ---------------------------------------------------------------------------

MEMORY_ITEM_PREFIX = "/api/claw/memory/"
_NOT_FOUND_BODY = {"ok": False, "error": {"code": "approved_memory_not_found", "message": "메모리를 찾을 수 없습니다."}}


def _approve_one(client, name: str = "A업체") -> str:
    proposal = dict(_VALID_PROPOSAL)
    proposal["name"] = name
    response = client.post(APPROVE_PATH, json={"approved": True, "proposal": proposal})
    assert response.status_code == 200, response.text
    return response.json()["memory"]["memory_id"]


def test_edit_and_delete_routes_are_registered_on_the_item_path() -> None:
    app = create_app(Settings.from_values(runtime_mode="mock", live_enabled="false", auth_mode="off"))
    endpoints: dict[str, str] = {}
    for route in app.routes:
        if getattr(route, "path", None) == "/api/claw/memory/{memory_id}":
            for method in route.methods or ():
                endpoints.setdefault(method, route.endpoint.__name__)
    assert endpoints.get("GET") == "claw_memory_detail"
    assert endpoints.get("PATCH") == "claw_memory_update"
    assert endpoints.get("DELETE") == "claw_memory_delete"


def test_edit_changes_only_name_and_note_and_shows_everywhere() -> None:
    store = _InMemoryApprovedStore()
    client = _memory_client(store)
    memory_id = _approve_one(client)
    original_type = store.rows[memory_id]["memory_type"]
    response = client.patch(MEMORY_ITEM_PREFIX + memory_id, json={"name": "  B업체  ", "note": "새 메모"})
    assert response.status_code == 200, response.text
    memory = response.json()["memory"]
    assert memory["name"] == "B업체"
    assert memory["note"] == "새 메모"
    assert memory["memory_type"] == original_type
    assert memory["source_channel"] == "kakao"
    assert "user_id" not in memory
    assert client.get(MEMORY_ITEM_PREFIX + memory_id).json()["memory"]["name"] == "B업체"
    assert [row["name"] for row in client.get(LIST_PATH).json()["memories"]] == ["B업체"]


def test_empty_note_clears_note_and_blank_name_is_refused() -> None:
    store = _InMemoryApprovedStore()
    client = _memory_client(store)
    memory_id = _approve_one(client)
    cleared = client.patch(MEMORY_ITEM_PREFIX + memory_id, json={"name": "A업체", "note": ""})
    assert cleared.status_code == 200
    assert cleared.json()["memory"]["note"] is None
    refused = client.patch(MEMORY_ITEM_PREFIX + memory_id, json={"name": "   ", "note": "x"})
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "invalid_edit"
    assert client.get(MEMORY_ITEM_PREFIX + memory_id).json()["memory"]["name"] == "A업체"


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "A" * 121},
        {"name": "A\x01B"},
        {"name": "A업체", "note": "가" * 501},
        {"name": "A업체", "type": "organization_candidate"},
        {"name": "A업체", "source_channel": "email"},
        {"name": "A업체", "status": "rejected"},
        {"name": "A업체", "user_id": OTHER_USER_ID},
        {"user_id": OTHER_USER_ID, "name": "A업체"},
        {"note": "name is missing"},
        ["not", "an", "object"],
    ],
)
def test_edit_refuses_bounds_control_chars_unknown_and_owner_fields(payload) -> None:
    store = _InMemoryApprovedStore()
    client = _memory_client(store)
    memory_id = _approve_one(client)
    before = dict(store.rows[memory_id])
    response = client.patch(MEMORY_ITEM_PREFIX + memory_id, json=payload)
    assert response.status_code == 400
    assert response.json()["ok"] is False
    assert store.rows[memory_id]["name"] == before["name"]
    assert store.rows[memory_id]["note"] == before["note"]
    assert store.rows[memory_id]["memory_type"] == before["memory_type"]


def test_patch_and_delete_on_foreign_or_missing_record_return_identical_404() -> None:
    store = _InMemoryApprovedStore()
    owner = _memory_client(store, user_id=SIGNED_IN_USER_ID)
    other = _memory_client(store, user_id=OTHER_USER_ID)
    memory_id = _approve_one(owner)
    missing_id = "mem_" + "0" * 32
    responses = [
        other.patch(MEMORY_ITEM_PREFIX + memory_id, json={"name": "X"}),
        other.patch(MEMORY_ITEM_PREFIX + missing_id, json={"name": "X"}),
        other.delete(MEMORY_ITEM_PREFIX + memory_id),
        other.delete(MEMORY_ITEM_PREFIX + missing_id),
    ]
    for response in responses:
        assert response.status_code == 404
        assert response.json() == _NOT_FOUND_BODY
    assert store.rows[memory_id]["name"] == "A업체"
    assert len(owner.get(LIST_PATH).json()["memories"]) == 1


def test_delete_removes_row_from_list_and_detail_and_second_delete_is_404() -> None:
    store = _InMemoryApprovedStore()
    client = _memory_client(store)
    memory_id = _approve_one(client)
    response = client.delete(MEMORY_ITEM_PREFIX + memory_id)
    assert response.status_code == 200
    # #9911: DELETE moves the row to the 30-day trash, so the reply now carries trashed.
    assert response.json() == {"ok": True, "deleted": True, "trashed": True, "memory_id": memory_id}
    assert client.get(LIST_PATH).json()["memories"] == []
    detail = client.get(MEMORY_ITEM_PREFIX + memory_id)
    assert detail.status_code == 404
    assert detail.json() == _NOT_FOUND_BODY
    # #9911 trash is idempotent (see D1ApprovedMemoryStore.trash_approved_memory), so a
    # second DELETE answers 200 again instead of the old hard delete's 404.
    again = client.delete(MEMORY_ITEM_PREFIX + memory_id)
    assert again.status_code == 200
    assert again.json() == response.json()
    # The trashed row stays for restore/purge instead of being erased on the spot.
    assert store.rows[memory_id].get("deleted_at")
    assert client.get(LIST_PATH + "?trashed=1").status_code == 503


def test_anonymous_cannot_edit_or_delete() -> None:
    store = _InMemoryApprovedStore()
    memory_id = _approve_one(_memory_client(store))
    anonymous = _anonymous_client(store)
    assert anonymous.patch(MEMORY_ITEM_PREFIX + memory_id, json={"name": "X"}).status_code == 401
    assert anonymous.delete(MEMORY_ITEM_PREFIX + memory_id).status_code == 401
    assert store.rows[memory_id]["name"] == "A업체"


def test_bad_memory_id_shape_is_400_for_edit_and_delete() -> None:
    client = _memory_client(_InMemoryApprovedStore())
    assert client.patch(MEMORY_ITEM_PREFIX + "bad-id", json={"name": "X"}).json()["error"]["code"] == "invalid_memory_id"
    assert client.delete(MEMORY_ITEM_PREFIX + "bad-id").json()["error"]["code"] == "invalid_memory_id"


def test_delete_storage_failure_fails_closed_and_keeps_row() -> None:
    store = _InMemoryApprovedStore()
    client = _memory_client(store)
    memory_id = _approve_one(client)
    store.trash_approved_memory = AsyncMock(side_effect=RuntimeError("storage down"))
    response = client.delete(MEMORY_ITEM_PREFIX + memory_id)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "approved_memory_write_failed"
    assert memory_id in store.rows
    assert not store.rows[memory_id].get("deleted_at")


def test_edit_and_delete_are_visible_to_another_app_instance_sharing_the_store() -> None:
    store = _InMemoryApprovedStore()
    worker_a = _memory_client(store)
    worker_b = _memory_client(store)
    memory_id = _approve_one(worker_a)
    assert worker_a.patch(MEMORY_ITEM_PREFIX + memory_id, json={"name": "C업체"}).status_code == 200
    assert worker_b.get(MEMORY_ITEM_PREFIX + memory_id).json()["memory"]["name"] == "C업체"
    assert worker_b.delete(MEMORY_ITEM_PREFIX + memory_id).status_code == 200
    assert worker_a.get(MEMORY_ITEM_PREFIX + memory_id).status_code == 404


def test_canonicalize_edit_shape_rules() -> None:
    from app.approved_memory import canonicalize_edit

    edit = canonicalize_edit({"name": "  A  ", "note": "  "})
    assert edit.name == "A"
    assert edit.note is None
    for bad in ({"name": "A", "type": "x"}, {"name": "A", "memory_id": "mem_" + "0" * 32}, {"note": "x"}, "text", None):
        with pytest.raises(ApprovedMemoryError):
            canonicalize_edit(bad)


@pytest.mark.asyncio
async def test_d1_update_and_delete_are_owner_scoped() -> None:
    from app.approved_memory import canonicalize_edit

    db = _MemoryD1()
    store = D1ApprovedMemoryStore(db)
    created = await store.approve_memory(
        user_id="usr_owner", workspace_id="ws_1", proposal=canonicalize_proposal(dict(_VALID_PROPOSAL)),
    )
    memory_id = created["memory_id"]
    edit = canonicalize_edit({"name": "B업체", "note": None})
    assert await store.update_approved_memory(user_id="usr_other", workspace_id="ws_1", memory_id=memory_id, edit=edit) is None
    assert await store.update_approved_memory(user_id="usr_owner", workspace_id="ws_2", memory_id=memory_id, edit=edit) is None
    updated = await store.update_approved_memory(user_id="usr_owner", workspace_id="ws_1", memory_id=memory_id, edit=edit)
    assert updated["name"] == "B업체"
    assert updated["note"] is None
    assert updated["memory_type"] == "customer_contact_candidate"
    assert await store.delete_approved_memory(user_id="usr_other", workspace_id="ws_1", memory_id=memory_id) is False
    assert await store.delete_approved_memory(user_id="usr_owner", workspace_id="ws_1", memory_id=memory_id) is True
    assert await store.get_approved_memory(user_id="usr_owner", workspace_id="ws_1", memory_id=memory_id) is None
    assert await store.delete_approved_memory(user_id="usr_owner", workspace_id="ws_1", memory_id=memory_id) is False
    update_sql = [sql for sql in db.prepared if sql.startswith("UPDATE claw_approved_memory")]
    delete_sql = [sql for sql in db.prepared if sql.startswith("DELETE FROM claw_approved_memory")]
    assert update_sql and delete_sql
    for sql in update_sql + delete_sql:
        assert "WHERE id=? AND user_id=? AND workspace_id=?" in sql
        assert "usr_" not in sql and "ws_" not in sql
