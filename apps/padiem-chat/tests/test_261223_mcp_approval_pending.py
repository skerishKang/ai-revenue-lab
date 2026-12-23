"""#10306: the existing conversations read carries the pending-approval truth."""
from __future__ import annotations

import pytest

from app.history import D1HistoryStore
from app.mcp_gateway_account_routes import MCP_APPROVAL_PATH
from datetime import datetime, timezone

from _support.mcp_gateway_account import account_app, client_for, issued, session, setup


@pytest.mark.asyncio
async def test_first_chat_page_carries_pending_count_and_first_approval_id():
    db, owner, other, store = setup()
    db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY, user_id TEXT NOT NULL, project_id TEXT,
            title TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            pinned INTEGER, deleted_at TEXT, product_scope TEXT
        );
    """)
    app = account_app(db, owner, store)
    app.state.history_store = D1HistoryStore(db)
    _, identity = await issued(store, owner)
    pending = await store.create_approval(
        identity=identity, tool_name="pc_write",
        arguments={"path": "C:/a.txt", "content": "x"})
    async with client_for(app) as client:
        client.cookies.update(session(app, owner))
        reply = await client.get("/api/conversations?kind=chat&limit=20")
        assert reply.status_code == 200
        body = reply.json()
        assert body["pending_approvals"] == 1
        assert body["pending_approval_id"] == pending["id"]
        assert body["conversations"] == []
        # Opening the approval address must not decide it.
        detail = await client.get(MCP_APPROVAL_PATH.format(approval_id=pending["id"]))
        assert detail.status_code == 200
        assert (await store.get_approval(user_id=owner, approval_id=pending["id"]))["status"] == "pending"
        await store.decide_approval(
            user_id=owner, approval_id=pending["id"],
            request_digest=pending["request_digest"], decision="deny")
        after = (await client.get("/api/conversations?kind=chat&limit=20")).json()
        assert after["pending_approvals"] == 0
        assert after["pending_approval_id"] is None
        client.cookies.update(session(app, other))
        stranger = (await client.get("/api/conversations?kind=chat&limit=20")).json()
        assert stranger["pending_approvals"] == 0


@pytest.mark.asyncio
async def test_waiting_tool_record_links_to_its_pending_approval_without_new_prefix():
    from app.history_constants import CONNECTOR_REQUEST_PREFIX, CONNECTOR_RUN_TITLE_PREFIX
    from app.mcp_approval_pending import conversation_id_for_approval

    assert CONNECTOR_RUN_TITLE_PREFIX == "외부 AI PC 작업: "
    assert CONNECTOR_REQUEST_PREFIX == "외부 AI 도구 요청: "
    db, owner, _other, store = setup()
    db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY, user_id TEXT NOT NULL, project_id TEXT,
            title TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            pinned INTEGER, deleted_at TEXT, product_scope TEXT
        );
    """)
    app = account_app(db, owner, store)
    app.state.history_store = D1HistoryStore(db)
    _, identity = await issued(store, owner)
    pending = await store.create_approval(
        identity=identity, tool_name="pc_write", arguments={"path": "C:/a.txt", "content": "x"},
        now=datetime.now(timezone.utc))
    cid = conversation_id_for_approval(owner, pending)
    assert cid.startswith("chat_")
    db.conn.execute(
        "INSERT INTO conversations (id,user_id,project_id,title,created_at,updated_at,pinned,deleted_at,product_scope) "
        "VALUES (?,?,NULL,?,?,?,0,NULL,'b62-chat')",
        (cid, owner, CONNECTOR_RUN_TITLE_PREFIX + CONNECTOR_REQUEST_PREFIX + "pc_write",
         "2026-11-01T00:00:00Z", "2026-11-01T00:00:00Z"))
    db.conn.commit()
    async with client_for(app) as client:
        client.cookies.update(session(app, owner))
        tools = (await client.get("/api/conversations?kind=tool&limit=20")).json()
        assert tools["conversations"][0]["id"] == cid
        assert tools["conversations"][0]["pending_approval_id"] == pending["id"]
        await store.decide_approval(
            user_id=owner, approval_id=pending["id"],
            request_digest=pending["request_digest"], decision="deny")
        cleared = (await client.get("/api/conversations?kind=tool&limit=20")).json()
        assert "pending_approval_id" not in cleared["conversations"][0]
