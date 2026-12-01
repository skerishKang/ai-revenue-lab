"""#9099 follow-up: verified Chat search and run limits, B66 isolation and pagination."""
import asyncio
from dataclasses import replace
import json
from types import SimpleNamespace

import padiem_ai_core.pc_tool_limits as pc_tool_limits
import padiem_ai_core.tier_limits as tier_limits
from app import conversation_routes, member_grade_access
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT, PRODUCT_SCOPE_B66
from app.history_grade_binding import bind_history_grade
from _support.b66_conversation_isolation import D1Sqlite, OWNER, OTHER_OWNER, setup_database


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=10))


def _store(monkeypatch):
    db = setup_database()
    store = D1HistoryStore(D1Sqlite(db))
    async def is_admin(_request, user_id):
        return user_id == OWNER
    monkeypatch.setattr(member_grade_access, "is_model_admin", is_admin)
    monkeypatch.setattr(member_grade_access, "_PC_TOOL_LIMITS_CACHE", {})
    bind_history_grade(SimpleNamespace(state=SimpleNamespace(history_store=store)), store)
    return db, store


def _seed_runs(db):
    db.executescript("""
        CREATE TABLE claw_run_history (
            id TEXT PRIMARY KEY, user_id TEXT, run_id TEXT, channel TEXT,
            action TEXT, title TEXT, status TEXT, created_at TEXT,
            updated_at TEXT, result_summary TEXT, artifact_document_id TEXT,
            artifact_filename TEXT, artifact_media_type TEXT,
            conversation_id TEXT, workspace_id TEXT
        );
    """)
    rows = []
    for user_id in (OWNER, OTHER_OWNER):
        for i in range(36):
            rows.append((f"row_{user_id[-1]}_{i}", user_id, f"run_{user_id[-1]}_{i}",
                         "chat", "general", "title", "completed",
                         f"2026-11-30T00:{i:02d}:00Z", f"2026-11-30T00:{i:02d}:00Z",
                         None, None, None, None, None, None))
    db.executemany("INSERT INTO claw_run_history VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)


def test_search_result_count_member_admin_b66_and_owner_scope(monkeypatch):
    db, store = _store(monkeypatch)
    async def scenario():
        for owner, scope in ((OWNER, PRODUCT_SCOPE_CHAT), (OTHER_OWNER, PRODUCT_SCOPE_CHAT),
                             (OWNER, PRODUCT_SCOPE_B66)):
            for i in range(34):
                await store.append_exchange(owner, None, f"unique-findable {i}", "response",
                                            product_scope=scope)
        admin = await store.search_conversations(OWNER, "unique-findable", product_scope=PRODUCT_SCOPE_CHAT)
        member = await store.search_conversations(OTHER_OWNER, "unique-findable", product_scope=PRODUCT_SCOPE_CHAT)
        b66 = await store.search_conversations(OWNER, "unique-findable", product_scope=PRODUCT_SCOPE_B66)
        assert len(admin) == 34
        assert len(member) == len(b66) == 20
        assert not ({r["id"] for r in admin} & {r["id"] for r in member})
        assert len(await store.search_conversations(OWNER, "unique-findable", limit=2,
                                                     product_scope=PRODUCT_SCOPE_CHAT)) == 2
        assert len(await store.search_conversations(OTHER_OWNER, "unique-findable", limit=99,
                                                     product_scope=PRODUCT_SCOPE_CHAT)) == 20
    try:
        _run(scenario())
    finally:
        db.close()


def test_search_scan_older_than_2000_member_b66_admin(monkeypatch):
    db, store = _store(monkeypatch)
    async def scenario():
        for owner, scope in ((OWNER, PRODUCT_SCOPE_CHAT), (OTHER_OWNER, PRODUCT_SCOPE_CHAT),
                             (OWNER, PRODUCT_SCOPE_B66)):
            cid = await store.append_exchange(owner, None, "placeholder title", "response",
                                              product_scope=scope)
            rows = [(f"scan_{owner[-1]}_{scope}_{j}", cid, j,
                     "user", "special-target" if j == 3 else "irrelevant",
                     "2026-11-30T00:00:00Z") for j in range(3, 2005)]
            db.executemany("INSERT INTO messages VALUES (?,?,?,?,?,?)", rows)
        admin = await store.search_conversations(OWNER, "special-target", product_scope=PRODUCT_SCOPE_CHAT)
        member = await store.search_conversations(OTHER_OWNER, "special-target", product_scope=PRODUCT_SCOPE_CHAT)
        b66 = await store.search_conversations(OWNER, "special-target", product_scope=PRODUCT_SCOPE_B66)
        assert len(admin) == 1
        assert "special-target" in admin[0]["snippet"]
        assert member == [] and b66 == []
    try:
        _run(scenario())
    finally:
        db.close()


def test_recent_runs_admin_unbounded_member_limited_and_explicit_page(monkeypatch):
    db, store = _store(monkeypatch)
    try:
        _seed_runs(db)
        async def scenario():
            assert len(await store.list_recent_claw_runs(OWNER)) == 36
            assert len(await store.list_recent_claw_runs(OTHER_OWNER)) == 30
            assert len(await store.list_recent_claw_runs(OWNER, limit=100)) == 36
            assert len(await store.list_recent_claw_runs(OTHER_OWNER, limit=100)) == 30
            assert len(await store.list_recent_claw_runs(OWNER, limit=2)) == 2
            other_ids = {r["run_id"] for r in await store.list_recent_claw_runs(OTHER_OWNER)}
            assert not other_ids.intersection({r["run_id"] for r in await store.list_recent_claw_runs(OWNER)})
        _run(scenario())
    finally:
        db.close()


def test_search_query_and_snippet_limits_follow_verified_grade(monkeypatch):
    db, store = _store(monkeypatch)
    async def scenario():
        body = "prefix " + "X" * 300
        for owner, scope in ((OWNER, PRODUCT_SCOPE_CHAT), (OTHER_OWNER, PRODUCT_SCOPE_CHAT),
                             (OWNER, PRODUCT_SCOPE_B66)):
            await store.append_exchange(owner, None, "snippet", body, product_scope=scope)
        admin = await store.search_conversations(OWNER, "X", product_scope=PRODUCT_SCOPE_CHAT)
        member = await store.search_conversations(OTHER_OWNER, "X", product_scope=PRODUCT_SCOPE_CHAT)
        b66 = await store.search_conversations(OWNER, "X", product_scope=PRODUCT_SCOPE_B66)
        assert "X" * 300 in admin[0]["snippet"]
        assert len(member[0]["snippet"]) <= tier_limits.MEMBER_LIMITS.chat_search_snippet_chars + 2
        assert len(b66[0]["snippet"]) <= tier_limits.MEMBER_LIMITS.chat_search_snippet_chars + 2

        title = "A" * 80 + "C" * 20
        query = "A" * 80 + "B" * 20
        admin_cid = await store.append_exchange(OWNER, None, title, "response", product_scope=PRODUCT_SCOPE_CHAT)
        member_cid = await store.append_exchange(OTHER_OWNER, None, title, "response", product_scope=PRODUCT_SCOPE_CHAT)
        assert await store.search_conversations(OWNER, query, product_scope=PRODUCT_SCOPE_CHAT) == []
        assert [row["id"] for row in await store.search_conversations(
            OTHER_OWNER, query, product_scope=PRODUCT_SCOPE_CHAT)] == [member_cid]

        async def copied(_owner):
            return replace(pc_tool_limits.ADMIN_LIMITS)
        store._verified_pc_limits_for_owner = copied
        assert [row["id"] for row in await store.search_conversations(
            OWNER, query, product_scope=PRODUCT_SCOPE_CHAT)] == [admin_cid]
    try:
        _run(scenario())
    finally:
        db.close()


def test_search_route_uses_verified_grade_and_fails_closed(monkeypatch):
    class Store:
        async def search_conversations(self, _uid, _query, *, product_scope):
            return []

    async def scenario():
        request = SimpleNamespace(
            query_params={"q": "가" * 500},
            app=SimpleNamespace(state=SimpleNamespace(history_store=Store())),
        )
        monkeypatch.setattr(conversation_routes, "auth_ready", lambda _request: True)
        monkeypatch.setattr(conversation_routes, "current_user_id", lambda _request: OWNER)
        monkeypatch.setattr(member_grade_access, "_PC_TOOL_LIMITS_CACHE", {})

        async def admin(_request, _uid):
            return True
        monkeypatch.setattr(member_grade_access, "is_model_admin", admin)
        response = await conversation_routes.api_conversation_search(request)
        assert response.status_code == 200
        assert json.loads(response.body)["query"] == request.query_params["q"]

        member_grade_access._PC_TOOL_LIMITS_CACHE.clear()
        async def member(_request, _uid):
            return False
        monkeypatch.setattr(member_grade_access, "is_model_admin", member)
        response = await conversation_routes.api_conversation_search(request)
        assert response.status_code == 400

        request.query_params["q"] = "가" * 100
        response = await conversation_routes.api_conversation_search(request)
        assert response.status_code == 200
        assert json.loads(response.body)["query"] == "가" * 80

        request.query_params["q"] = "가" * 500
        member_grade_access._PC_TOOL_LIMITS_CACHE.clear()
        async def failed(_request, _uid):
            raise RuntimeError("authority unavailable")
        monkeypatch.setattr(member_grade_access, "is_model_admin", failed)
        response = await conversation_routes.api_conversation_search(request)
        assert response.status_code == 400
    _run(scenario())


def test_missing_or_copied_grade_preserves_member_rows():
    db = setup_database()
    store = D1HistoryStore(D1Sqlite(db))
    async def scenario():
        assert await store._history_tier_limits(OWNER) is tier_limits.MEMBER_LIMITS
        async def copied(_owner):
            return replace(pc_tool_limits.ADMIN_LIMITS)
        store._verified_pc_limits_for_owner = copied
        assert await store._history_tier_limits(OWNER) is tier_limits.MEMBER_LIMITS
        for key, member in (("chat_search_query_chars", 80),
                            ("chat_search_query_prescreen_chars", 320),
                            ("chat_search_snippet_chars", 120),
                            ("chat_search_results", 20),
                            ("chat_search_scan_rows", 2000),
                            ("chat_recent_runs", 30)):
            assert getattr(tier_limits.MEMBER_LIMITS, key) == member
            assert getattr(tier_limits.ADMIN_LIMITS, key) is None
    try:
        _run(scenario())
    finally:
        db.close()
